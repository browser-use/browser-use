"""Browser(allowed_domains=..., prohibited_domains=..., block_ip_addresses=...): where the browser may navigate.

Patterns follow 0.x (browser_use/browser/watchdogs/security_watchdog.py, _is_url_allowed / _is_url_match):
  'example.com'           example.com and www.example.com (www only for a one-dot domain), http and https, any port;
                          in prohibited_domains also every subdomain (new in 1.0: 0.x let en.example.com through)
  'mail.example.com'      exactly that host (no www added)
  '*.example.com'         example.com and every subdomain, http and https
  'https://example.com'   that scheme and host on its default port (a path in the pattern is a path prefix); in
                          prohibited_domains on every port
  'https://*.example.com', 'http*://example.com/*', 'brave://*'   globs on scheme, host and path
  'example.com/docs'      a path prefix or glob also works without a scheme
  'localhost:8080'        a host with a port (new in 1.0; 0.x never matched it)
about:blank, the new tab page, data: and blob: are always allowed. A URL without a host (javascript:) or any file: URL
(file://localhost/... included) is not.
When allowed_domains is set, prohibited_domains is ignored, as in 0.x. block_ip_addresses blocks IP-literal hosts first.

Enforcement (MIGRATING.md "Domain restrictions"): the REPL helpers refuse a disallowed URL (worker.py), Guard fails
main-frame document requests to disallowed hosts on its own CDP connection, and sweep() resets tabs that still show a
disallowed page after each cell. A guard for an aligned model, not a sandbox: subresources (fetch, images, iframes) are
not filtered, and the REPL's own Python networking is not the browser.
"""

from __future__ import annotations

import contextlib
import ipaddress
import json
import logging
import re
import socket
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from fnmatch import fnmatchcase
from typing import TYPE_CHECKING, Any, NamedTuple
from urllib.parse import unquote, urlsplit

import idna

if TYPE_CHECKING:
	from browser_use.web_bot_auth import WebBotAuth

logger = logging.getLogger(__name__)

ALWAYS_ALLOWED = ('about:blank', 'chrome://new-tab-page/', 'chrome://new-tab-page', 'chrome://newtab/')  # 0.x list
NO_HOST_ALLOWED = ('data', 'blob')
WEB = ('http', 'https')
DEFAULT_PORT = {'http': '80', 'https': '443', 'ws': '80', 'wss': '443'}
GUARD_START_S = 15.0  # connect + Target.setDiscoverTargets + Fetch.enable
NOTICES_PER_CELL = 5


class Url(NamedTuple):
	scheme: str
	host: str
	port: str  # explicit port, '' when the URL has none
	path: str  # path + '?query'


def canonical_host(host: str) -> str:
	"""As the browser sends it: UTS46-mapped (lowercase, full-width dots and digits -> ASCII), punycode (IDNA2008, as
	Chrome: faß.de -> xn--fa-hia.de), no trailing dot, IPv4 in dotted decimal (0x7f.1 -> 127.0.0.1)."""
	h = unquote(host).strip().strip('[]').lower()
	if not h.isascii():
		with contextlib.suppress(idna.IDNAError, UnicodeError):
			h = idna.uts46_remap(h, std3_rules=False, transitional=False)
	h = h.removesuffix('.')
	with contextlib.suppress(ValueError):
		return str(ipaddress.ip_address(h))
	labels = h.split('.')
	if re.fullmatch(r'\d+|0x[0-9a-f]*', labels[-1]):  # WHATWG: a host ending in a number is an IPv4 address
		with contextlib.suppress(OSError):
			return socket.inet_ntoa(socket.inet_aton(h))
	if not h.isascii():
		with contextlib.suppress(idna.IDNAError, UnicodeError):
			return idna.encode(h, uts46=True, transitional=False).decode('ascii')
	return h


C0_AND_SPACE = ''.join(map(chr, range(0x21)))  # '\x01https://evil\\@ok/' kept its backslash: urlsplit read the host 'ok'


def parse_url(url: str) -> Url | None:
	"""None for a URL without a host. Read as the browser does (WHATWG): leading and trailing C0 controls and spaces
	stripped, tabs and newlines removed, backslashes as slashes in http(s) URLs."""
	url = re.sub(r'[\t\n\r]', '', url.strip(C0_AND_SPACE))
	if url.split(':', 1)[0].lower() in WEB:
		url = url.replace('\\', '/')
	try:
		u = urlsplit(url)
		port = '' if u.port is None else str(u.port)
	except ValueError:
		return None
	if not u.hostname:
		return None
	return Url(
		u.scheme.lower(), canonical_host(u.hostname), port, _dot_segments(u.path or '/') + (f'?{u.query}' if u.query else '')
	)


DOUBLE_DOT = ('..', '.%2e', '%2e.', '%2e%2e')


def _dot_segments(path: str) -> str:
	"""The path as the browser requests it (WHATWG): '.' and '..' segments, also as %2e, resolved. A path prefix pattern
	'https://host/docs' matched https://host/docs/../admin, which the browser loads as /admin."""
	if not path.startswith('/'):
		return path
	segments, out = path[1:].split('/'), []
	for i, segment in enumerate(segments):
		last, low = i == len(segments) - 1, segment.lower()
		if low in DOUBLE_DOT:
			if out:
				out.pop()
			if last:
				out.append('')
		elif low in ('.', '%2e'):
			if last:
				out.append('')
		else:
			out.append(segment)
	return '/' + '/'.join(out)


def _split_port(host: str) -> tuple[str, str]:
	if host.count(':') > 1 and not host.startswith('['):  # a bare IPv6 address ('::1'): no port
		return host, ''
	if ':' in host and not host.endswith(']'):
		host, _, port = host.rpartition(':')
		return host, port
	return host, ''


def _host_matches(host: str, pattern: str, *, bare: bool = False) -> bool:
	"""Only a whole-host '*' or an explicit '*.domain' can span multiple labels."""
	if pattern == '*':
		return True
	if '*' not in pattern:
		return host == canonical_host(pattern)
	if pattern.startswith('*.') and '*' not in pattern[2:]:
		base = canonical_host(pattern[2:])
		return (bare and host == base) or host.endswith(f'.{base}')
	labels = host.split('.')
	parts = pattern.split('.')
	return len(labels) == len(parts) and all(
		fnmatchcase(label, part.lower()) if '*' in part else label == canonical_host(part)
		for label, part in zip(labels, parts, strict=True)
	)


def pattern_matches(pattern: str, u: Url, subdomains: bool = False) -> bool:
	"""0.x _is_url_match, with the parsed URL instead of string prefixes: 'https://example.com' no longer matches
	https://example.com.evil.com or https://example.com@evil.com. subdomains (prohibited_domains): a bare host pattern
	also matches every subdomain, as '*.example.com' does."""
	p = pattern.strip()
	p_scheme, sep, rest = p.partition('://')
	has_scheme = bool(sep and '/' not in p_scheme)  # '://' can also occur in the path
	authority, slash, path = (rest if has_scheme else p).partition('/')
	p_host, p_port = _split_port(authority)
	if slash:
		prefix = '/' + path
		if not (fnmatchcase(u.path, prefix) if '*' in path else u.path.startswith(prefix)):
			return False
	if has_scheme:
		if not fnmatchcase(u.scheme, p_scheme.lower()) or not _host_matches(u.host, p_host):
			return False
		port = u.port or DEFAULT_PORT.get(u.scheme, '')
		if p_port:
			if not fnmatchcase(port, p_port):
				return False
		# 0.x: 'https://site' was a prefix of 'https://site/...'. A prohibited pattern without a port blocks every port:
		# 'http://evil' let http://evil:8080 through.
		elif not subdomains and u.port and u.port != DEFAULT_PORT.get(u.scheme):
			return False
		return True
	if u.scheme not in WEB:  # 0.x: a pattern without a scheme never matches chrome://, file:, ...
		return False
	if p_port and (u.port or DEFAULT_PORT[u.scheme]) != p_port:
		return False
	if '*' in p_host:
		return _host_matches(u.host, p_host, bare=True)
	h = canonical_host(p_host)
	if subdomains:
		return u.host == h or u.host.endswith(f'.{h}')
	return u.host == h or (p_host.count('.') == 1 and u.host == f'www.{h}')  # 0.x _is_root_domain: www for a.b only


def is_ip(host: str) -> bool:
	try:
		ipaddress.ip_address(host)
		return True
	except ValueError:
		return False


def _patterns(value: Any, option: str) -> tuple[str, ...]:
	if value is None:
		return ()
	if isinstance(value, str) or not isinstance(value, Iterable):
		raise TypeError(f"Browser({option}=...) takes a list of domain patterns, e.g. ['example.com', '*.example.org']")
	patterns = tuple(value)
	if not all(isinstance(p, str) and p.strip() for p in patterns):
		raise TypeError(f'Browser({option}=...): every pattern must be a non-empty string')
	return patterns


@dataclass(frozen=True)
class DomainRules:
	allowed: tuple[str, ...] = ()
	prohibited: tuple[str, ...] = ()
	block_ips: bool = False

	@classmethod
	def of(cls, allowed: Any = None, prohibited: Any = None, block_ips: bool = False) -> DomainRules:
		"""Validated rules from the Browser() options. [] is no restriction, as in 0.x."""
		rules = cls(_patterns(allowed, 'allowed_domains'), _patterns(prohibited, 'prohibited_domains'), bool(block_ips))
		if rules.allowed and rules.prohibited:
			logger.warning('Browser(): prohibited_domains is ignored because allowed_domains is set (as in 0.x)')
		return rules

	def __bool__(self) -> bool:
		return bool(self.allowed or self.prohibited or self.block_ips)

	def _bare_hosts(self) -> frozenset[str] | None:
		"""Every host the list in force matches (allowed: plus www. for a one-dot pattern), canonical, when each pattern is
		a bare host: pattern_matches then only compares hosts, and a set lookup decides as the scan does. None (scan) for
		a scheme, a path, a port, a '*', a pattern canonical_host rejects, or a list that is not a tuple of str. Built on first
		use and kept for these exact list objects: a list replaced later is indexed again."""
		cached = self.__dict__.get('_index_cache')
		if cached is None or cached[0] is not self.allowed or cached[1] is not self.prohibited:
			patterns = self.allowed or self.prohibited
			hosts: frozenset[str] | None = None
			if type(patterns) is tuple:  # a list could change after it was indexed
				try:
					hosts = self._index(patterns, www=bool(self.allowed))
				except Exception:  # the scan raises or short-circuits as before
					hosts = None
			cached = (self.allowed, self.prohibited, hosts)
			object.__setattr__(self, '_index_cache', cached)  # frozen dataclass: a cache, not a field
		return cached[2]

	@staticmethod
	def _index(patterns: tuple[str, ...], www: bool) -> frozenset[str] | None:
		hosts: set[str] = set()
		for pattern in patterns:
			if type(pattern) is not str:
				return None
			p = pattern.strip()
			p_host, p_port = _split_port(p)
			if '/' in p or '*' in p or p_port:  # schemes, paths, globs and ports need the full parser
				return None
			h = canonical_host(p_host)
			hosts.add(h)
			if www and p_host.count('.') == 1:
				hosts.add(f'www.{h}')
		return frozenset(hosts)

	def _matches(self, u: Url) -> bool:
		"""any(pattern_matches(...)) over the list in force: allowed, else prohibited (with subdomains)."""
		patterns, subdomains = self.allowed or self.prohibited, not self.allowed
		hosts = self._bare_hosts() if len(u.host) <= 253 else None  # 253 (DNS): bounds the suffix walk below
		if hosts is None:
			return any(pattern_matches(p, u, subdomains) for p in patterns)
		if u.scheme not in WEB:  # pattern_matches: a bare host never matches chrome://, ftp:, ...
			return False
		if not subdomains:
			return u.host in hosts
		# pattern_matches: u.host == h or u.host.endswith(f'.{h}'), i.e. the host or a suffix after one of its dots
		labels = u.host.split('.')
		return any('.'.join(labels[i:]) in hosts for i in range(len(labels)))

	def blocked(self, url: str) -> str | None:
		"""None when the browser may open url, else the one-line reason the model sees."""
		url = str(url)
		if not self or url in ALWAYS_ALLOWED or url.startswith('about:blank#'):
			return None
		if url.split(':', 1)[0].strip().lower() in NO_HOST_ALLOWED:
			return None
		u = parse_url(url)
		if u is None or u.scheme == 'file':  # Chrome opens file://localhost/etc/passwd (any host) from the local disk
			return f'blocked: {url[:100]!r} is a file: URL or has no host, and the browser is limited to {self._scope()}'
		if self.block_ips and is_ip(u.host):
			return f'blocked: {u.host} is an IP address (block_ip_addresses=True)'
		if self.allowed:
			return None if self._matches(u) else f'blocked: {u.host} is not in allowed_domains ({self._list(self.allowed)})'
		if self.prohibited and self._matches(u):
			return f'blocked: {u.host} is in prohibited_domains ({self._list(self.prohibited)})'
		return None

	@staticmethod
	def _list(patterns: tuple[str, ...]) -> str:
		return ', '.join(patterns[:10]) + (f', ... ({len(patterns)} patterns)' if len(patterns) > 10 else '')

	def _scope(self) -> str:
		if self.allowed:
			return f'allowed_domains ({self._list(self.allowed)})'
		if self.prohibited:
			return f'sites outside prohibited_domains ({self._list(self.prohibited)})'
		return 'hosts that are not IP addresses'

	def prompt(self, browser_blocks: bool = True) -> str:
		"""One system-prompt line; '' without restrictions. browser_blocks=False (Browser('chrome'), no Guard): the line
		must not claim the browser blocks what only the after-cell reset catches."""
		if not self:
			return ''
		parts = []
		if self.allowed:
			parts.append(f'The browser may only open these domains: {self._list(self.allowed)}.')
		elif self.prohibited:
			parts.append(f'The browser must not open these domains: {self._list(self.prohibited)}.')
		if self.block_ips:
			parts.append('IP-address URLs are blocked.')
		if not self.allowed:  # only the listed domains (or IP URLs) are off limits: 'Other navigation is blocked' said all were
			rest = (
				'A tab that opens one is reset to about:blank after each step'
				if not browser_blocks
				else 'The browser blocks them'
			)
		else:
			rest = (
				'Other pages are reset to about:blank after each step'
				if not browser_blocks
				else 'Other navigation is blocked by the browser'
			)
		return ' '.join(parts) + f' {rest}; do not try to get around it.'

	def to_json(self) -> str:
		return json.dumps({'allowed': self.allowed, 'prohibited': self.prohibited, 'block_ips': self.block_ips})

	@classmethod
	def from_json(cls, text: str | None) -> DomainRules:
		if not text:
			return cls()
		d = json.loads(text)
		return cls(tuple(d.get('allowed') or ()), tuple(d.get('prohibited') or ()), bool(d.get('block_ips')))


class Guard:
	"""Fails main-frame document requests to disallowed hosts, for every tab: browser-level Fetch.enable (Document
	requests, Request stage) on a CDP connection of its own. Catches link clicks, redirects, target=_blank,
	window.open, meta refresh, JS location changes and Target.createTarget(url=...): the request never leaves the
	browser (net::ERR_BLOCKED_BY_CLIENT). Pages that commit without a request it sees (a speculation-rules prefetch or
	prerender, which Chrome fetches in a context Fetch does not intercept; the back/forward cache) are caught when the
	tab's URL changes to a disallowed one: the guard navigates that tab to about:blank right away, as it does with the
	error page its own block leaves. Its own connection: the agent's cdp('Fetch.disable') through the daemon does not
	turn it off. Iframes and subresources pass. When the connection drops, Chrome stops intercepting until it
	reconnects (sweep() still runs after each cell).
	signer (Browser(web_bot_auth=...)): requests it lets through are sent on with Web Bot Auth headers
	(web_bot_auth.py); with signer.subresources it pauses every request, and still blocks only main-frame documents.
	One connection does both, so each request is paused once."""

	def __init__(self, ws_url: str, rules: DomainRules, signer: WebBotAuth | None = None):
		self.ws_url, self.rules, self.signer = ws_url, rules, signer
		self.pages: dict[str, str] = {}  # page target id (= its main frame id) -> the URL it last showed
		self.blocks = 0
		self._notices: list[str] = []
		self._failed: dict[tuple[str, str], None] = {}  # (tab, url) this guard failed: its error page resets silently
		self._replies: dict[int, Callable[[dict], object]] = {}
		self._discovered = False
		self._lock = threading.Lock()
		self._ws: Any = None
		self._id = 0
		self._closed = threading.Event()
		self._ready = threading.Event()
		self._error: str | None = None
		self._thread = threading.Thread(target=self._run, daemon=True, name='browser-use-domains')

	def start(self) -> None:
		self._thread.start()
		if not self._ready.wait(GUARD_START_S) or self._error:
			self.close()
			why = self._error or f'no answer within {GUARD_START_S:g}s'
			what = ' and '.join(n for n, on in (('Domain restrictions', self.rules), ('Web Bot Auth signing', self.signer)) if on)
			raise RuntimeError(f'{what} could not start on this browser ({why}); nothing was left running.')

	def close(self) -> None:
		self._closed.set()
		ws, self._ws = self._ws, None
		if ws is not None:
			with contextlib.suppress(Exception):
				ws.close()

	def take(self) -> tuple[list[str], int]:
		"""Notices for the model since the last call, and how many navigations were blocked or reset."""
		with self._lock:
			notices, self._notices = self._notices, []
			blocks, self.blocks = self.blocks, 0
		unique = list(dict.fromkeys(notices))
		if len(unique) > NOTICES_PER_CELL:
			unique = [*unique[:NOTICES_PER_CELL], f'[... {len(unique) - NOTICES_PER_CELL} more blocked navigations]']
		return unique, blocks

	def _send(
		self, method: str, session_id: str | None = None, reply: Callable[[dict], object] | None = None, **params: Any
	) -> int:
		self._id += 1
		msg: dict[str, Any] = {'id': self._id, 'method': method, 'params': params}
		if session_id:
			msg['sessionId'] = session_id
		if reply is not None:
			self._replies[self._id] = reply
		self._ws.send(json.dumps(msg))
		return self._id

	def _connect(self) -> None:
		from websockets.sync.client import connect

		from browser_use.utils import tls_context

		tls = tls_context() if self.ws_url.startswith('wss:') else None  # a ws:// URL refuses an ssl argument
		self._ws = connect(self.ws_url, max_size=None, open_timeout=GUARD_START_S, close_timeout=1, ssl=tls)
		self.pages.clear()
		self._replies.clear()
		self._discovered = False  # until setDiscoverTargets answered: the targets it reports were already open
		pending = {
			self._send('Target.setDiscoverTargets', discover=True),
			self._send('Fetch.enable', patterns=[self._pattern()]),
		}
		deadline = time.monotonic() + GUARD_START_S
		while pending:
			msg = json.loads(self._ws.recv(timeout=max(0.1, deadline - time.monotonic())))
			if msg.get('id') in pending:
				if 'error' in msg:
					raise RuntimeError(f'{msg["error"].get("message", msg["error"])}')
				pending.discard(msg['id'])
			else:
				self._handle(msg)
		self._discovered = True

	def _pattern(self) -> dict[str, str]:
		if self.signer is not None and self.signer.subresources:
			return {'urlPattern': '*', 'requestStage': 'Request'}
		return {'urlPattern': '*', 'resourceType': 'Document', 'requestStage': 'Request'}

	def _run(self) -> None:
		backoff = 0.5
		while not self._closed.is_set():
			try:
				self._connect()
				self._ready.set()
				backoff = 0.5
				for raw in self._ws:
					self._handle(json.loads(raw))
			except Exception as e:  # - start() reports the first failure; later ones reconnect
				with contextlib.suppress(Exception):  # an open socket would keep its Fetch.enable with nobody answering
					self._ws.close()
				if not self._ready.is_set():
					self._error = str(e) or type(e).__name__
					self._ready.set()
					return
				if not self._closed.is_set():
					logger.debug('domain guard connection lost (%s); reconnecting', e)
			if self._closed.wait(backoff):
				return
			backoff = min(backoff * 2, 5.0)

	def _handle(self, msg: dict) -> None:
		if 'id' in msg:  # a reply to one of the guard's own commands
			reply = self._replies.pop(msg['id'], None)
			if reply is not None and 'result' in msg:
				reply(msg['result'])
			return
		method, params = msg.get('method'), msg.get('params') or {}
		if method in ('Target.targetCreated', 'Target.targetInfoChanged'):
			info = params.get('targetInfo') or {}
			if info.get('type') == 'page':
				target, url = str(info['targetId']), str(info.get('url') or 'about:blank')  # '': before its first commit
				before = self.pages.get(target)
				self.pages[target] = url
				# a new tab, or a URL change; a tab already open when the guard connected (yours, or at a reconnect) is
				# sweep()'s to judge
				changed = url != before if before is not None else self._discovered
				if changed and (why := self.rules.blocked(url)):
					# a tab created on that URL has loaded nothing yet: its request, if any, is blocked and reported
					self._reset(target, url, why, silent=before is None)
		elif method == 'Target.targetDestroyed':
			self.pages.pop(str(params.get('targetId')), None)
		elif method == 'Fetch.requestPaused':
			request = params.get('request') or {}
			url = str(request.get('url', ''))
			frame = str(params.get('frameId'))
			document = params.get('resourceType') == 'Document'  # subresources are paused only to be signed
			why = self.rules.blocked(url) if document and frame in self.pages else None  # iframes pass
			if why:
				with self._lock:
					self.blocks += 1
					self._notices.append(f'[{why}. The browser did not load {url[:120]}]')
					self._failed[(frame, url)] = None
					while len(self._failed) > 100:
						del self._failed[next(iter(self._failed))]
				self._send('Fetch.failRequest', requestId=params['requestId'], errorReason='BlockedByClient')
			else:
				headers = None
				if self.signer is not None:
					try:
						headers = self.signer.headers(request)
					except Exception as e:  # - fail-open: the request goes out unsigned, never stuck
						logger.debug('web bot auth: could not sign %s (%s)', url[:120], type(e).__name__)
				if headers is None:
					self._send('Fetch.continueRequest', requestId=params['requestId'])
				else:
					self._send('Fetch.continueRequest', requestId=params['requestId'], headers=headers)

	def _reset(self, target: str, url: str, why: str, silent: bool = False) -> None:
		"""Navigate a tab that shows a disallowed URL to about:blank, from the guard's own connection."""
		with self._lock:
			failed = self._failed.pop((target, url), 'loaded') != 'loaded'  # the error page of a request this guard failed
			if not (silent or failed):
				self.blocks += 1
				self._notices.append(f'[{why}. Tab {target[:8]} loaded {url[:120]}; browser-use navigated it to about:blank]')

		def attached(result: dict) -> None:
			sid = result['sessionId']
			self._send('Page.navigate', sid, lambda _: self._send('Target.detachFromTarget', sessionId=sid), url='about:blank')

		self._send('Target.attachToTarget', reply=attached, targetId=target, flatten=True)


def disallowed_tabs(cdp: Callable[..., dict], rules: DomainRules, only: set[str] | None = None) -> dict[str, tuple[str, str]]:
	"""Page tabs that show a disallowed URL -> (url, why). cdp(method, session_id=None, **params) sends one browser
	command. only: just these tabs and the popups they opened (added to only, transitively)."""
	pages = [t for t in cdp('Target.getTargets').get('targetInfos', []) if t.get('type') == 'page']
	while only is not None and (popups := {str(t['targetId']) for t in pages if t.get('openerId') in only} - only):
		only |= popups
	out = {}
	for t in pages:
		url = t.get('url') or 'about:blank'  # '': a tab before its first navigation commits
		if (only is None or t['targetId'] in only) and (why := rules.blocked(url)):
			out[str(t['targetId'])] = (url, why)
	return out


def sweep(cdp: Callable[..., dict], rules: DomainRules, keep: dict[str, str], only: set[str] | None = None) -> list[str]:
	"""After a cell: every page tab that shows a disallowed URL is navigated to about:blank (0.x did the same after a
	navigation). keep: tab -> the disallowed URL it showed when the browser first started (yours, in Browser('chrome')):
	left alone only while it still shows exactly that URL. only (Browser('chrome')): the agent's tabs; a tab you
	opened yourself is never touched."""
	notes = []
	for target, (url, why) in disallowed_tabs(cdp, rules, only).items():
		if keep.get(target) == url:
			continue
		try:
			sid = cdp('Target.attachToTarget', targetId=target, flatten=True)['sessionId']
			try:
				cdp('Page.navigate', session_id=sid, url='about:blank')
			finally:
				with contextlib.suppress(Exception):
					cdp('Target.detachFromTarget', sessionId=sid)
			notes.append(f'[{why}. Tab {target[:8]} showed it; browser-use navigated that tab to about:blank]')
		except Exception as e:
			notes.append(f'[{why}. Tab {target} shows it and could not be reset ({str(e)[:100]}); close it]')
	return notes
