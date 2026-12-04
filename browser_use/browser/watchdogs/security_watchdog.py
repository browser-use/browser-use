"""Security watchdog for enforcing URL access policies."""

import ipaddress
import re
import socket
import unicodedata
from fnmatch import fnmatchcase
from typing import TYPE_CHECKING, ClassVar, NamedTuple
from urllib.parse import unquote, urlsplit

import idna
from bubus import BaseEvent

from browser_use.browser.events import (
	BrowserErrorEvent,
	NavigateToUrlEvent,
	NavigationCompleteEvent,
	TabCreatedEvent,
)
from browser_use.browser.watchdog_base import BaseWatchdog

if TYPE_CHECKING:
	pass

# Track if we've shown the glob warning
_GLOB_WARNING_SHOWN = False

ALWAYS_ALLOWED = ('about:blank', 'chrome://new-tab-page/', 'chrome://new-tab-page', 'chrome://newtab/')
WEB = ('http', 'https')
SPECIAL_SCHEMES = ('http', 'https', 'ws', 'wss', 'ftp', 'file')  # WHATWG: '\\' is a path separator in these
DEFAULT_PORT = {'http': '80', 'https': '443', 'ws': '80', 'wss': '443'}
C0_AND_SPACE = ''.join(map(chr, range(0x21)))


class ParsedUrl(NamedTuple):
	scheme: str
	host: str  # canonical, as the browser connects to it
	port: str  # explicit port, '' when the URL has none
	path: str


def canonical_host(host: str) -> str:
	"""The host as the browser connects to it: UTS46-mapped (lowercase, full-width dots and digits -> ASCII), punycode
	(IDNA2008 non-transitional, as Chrome: bücher.de -> xn--bcher-kva.de, faß.de -> xn--fa-hia.de), no trailing dot,
	IPv4 in dotted decimal (0x7f.1 -> 127.0.0.1), IPv4-mapped IPv6 as IPv4 ([::ffff:127.0.0.1] -> 127.0.0.1)."""
	h = unquote(host).strip().strip('[]').lower()
	if not h.isascii():
		try:
			h = idna.uts46_remap(h, std3_rules=False, transitional=False)
		except (idna.IDNAError, UnicodeError, ValueError):
			h = unicodedata.normalize('NFKC', h).replace('\u3002', '.').replace('\uff61', '.')
	h = h.removesuffix('.')
	try:
		ip = ipaddress.ip_address(h)
		return str(getattr(ip, 'ipv4_mapped', None) or ip)
	except ValueError:
		pass
	if re.fullmatch(r'\d+|0x[0-9a-f]*', h.split('.')[-1]):  # WHATWG: a host ending in a number is an IPv4 address
		try:
			return socket.inet_ntoa(socket.inet_aton(h))
		except OSError:
			pass
	if not h.isascii():
		try:
			return idna.encode(h, uts46=True, transitional=False).decode('ascii')
		except (idna.IDNAError, UnicodeError, ValueError):
			pass
	return h


def unicode_host(host: str) -> str | None:
	"""bücher.de for xn--bcher-kva.de (to match unicode entries of a domain set), None when there is no punycode label."""
	if 'xn--' not in host:
		return None
	try:
		return idna.decode(host)
	except (idna.IDNAError, UnicodeError, ValueError):
		return None


def parse_url(url: str) -> ParsedUrl | None:
	"""Read the URL as the browser does (WHATWG), not as urlparse does: C0 controls and spaces stripped, tabs and
	newlines removed, backslashes as slashes ('http://127.0.0.1\\@example.com/' goes to 127.0.0.1), the host after
	any userinfo. None when there is no host."""
	url = re.sub(r'[\t\n\r]', '', url.strip(C0_AND_SPACE))
	if url.split(':', 1)[0].lower() in SPECIAL_SCHEMES:
		url = url.replace('\\', '/')
	try:
		u = urlsplit(url)
		port = '' if u.port is None else str(u.port)
	except ValueError:
		return None
	if not u.hostname:
		return None
	return ParsedUrl(u.scheme.lower(), canonical_host(u.hostname), port, u.path or '/')


def _split_port(host: str) -> tuple[str, str]:
	if host.count(':') > 1 and not host.startswith('['):  # a bare IPv6 address: no port
		return host, ''
	if ':' in host and not host.endswith(']'):
		host, _, port = host.rpartition(':')
		return host, port
	return host, ''


def _glob(pattern: str) -> str:
	"""A host glob with every label that has no '*' canonical ('*.bücher.de' -> '*.xn--bcher-kva.de')."""
	return '.'.join(label.lower() if '*' in label else canonical_host(label) for label in pattern.split('.'))


def _host_matches(host: str, pattern: str) -> bool:
	return fnmatchcase(host, _glob(pattern)) if '*' in pattern else host == canonical_host(pattern)


class SecurityWatchdog(BaseWatchdog):
	"""Monitors and enforces security policies for URL access."""

	# Event contracts
	LISTENS_TO: ClassVar[list[type[BaseEvent]]] = [
		NavigateToUrlEvent,
		NavigationCompleteEvent,
		TabCreatedEvent,
	]
	EMITS: ClassVar[list[type[BaseEvent]]] = [
		BrowserErrorEvent,
	]

	async def on_NavigateToUrlEvent(self, event: NavigateToUrlEvent) -> None:
		"""Check if navigation URL is allowed before navigation starts."""
		# Security check BEFORE navigation
		if not self._is_url_allowed(event.url):
			self.logger.warning(f'⛔️ Blocking navigation to disallowed URL: {event.url}')
			self.event_bus.dispatch(
				BrowserErrorEvent(
					error_type='NavigationBlocked',
					message=f'Navigation blocked to disallowed URL: {event.url}',
					details={'url': event.url, 'reason': 'not_in_allowed_domains'},
				)
			)
			# Stop event propagation by raising exception
			raise ValueError(f'Navigation to {event.url} blocked by security policy')

	async def on_NavigationCompleteEvent(self, event: NavigationCompleteEvent) -> None:
		"""Check if navigated URL is allowed (catches redirects to blocked domains)."""
		# Check if the navigated URL is allowed (in case of redirects)
		if not self._is_url_allowed(event.url):
			self.logger.warning(f'⛔️ Navigation to non-allowed URL detected: {event.url}')

			# Dispatch browser error
			self.event_bus.dispatch(
				BrowserErrorEvent(
					error_type='NavigationBlocked',
					message=f'Navigation blocked to non-allowed URL: {event.url} - redirecting to about:blank',
					details={'url': event.url, 'target_id': event.target_id},
				)
			)
			# Navigate to about:blank to keep session alive
			# Agent will see the error and can continue with other tasks
			try:
				session = await self.browser_session.get_or_create_cdp_session(target_id=event.target_id)
				await session.cdp_client.send.Page.navigate(params={'url': 'about:blank'}, session_id=session.session_id)
				self.logger.info(f'⛔️ Navigated to about:blank after blocked URL: {event.url}')
			except Exception as e:
				self.logger.error(f'⛔️ Failed to navigate to about:blank: {type(e).__name__} {e}')

	async def on_TabCreatedEvent(self, event: TabCreatedEvent) -> None:
		"""Check if new tab URL is allowed."""
		if not self._is_url_allowed(event.url):
			self.logger.warning(f'⛔️ New tab created with disallowed URL: {event.url}')

			# Dispatch error and try to close the tab
			self.event_bus.dispatch(
				BrowserErrorEvent(
					error_type='TabCreationBlocked',
					message=f'Tab created with non-allowed URL: {event.url}',
					details={'url': event.url, 'target_id': event.target_id},
				)
			)

			# Try to close the offending tab
			try:
				await self.browser_session._cdp_close_page(event.target_id)
				self.logger.info(f'⛔️ Closed new tab with non-allowed URL: {event.url}')
			except Exception as e:
				self.logger.error(f'⛔️ Failed to close new tab with non-allowed URL: {type(e).__name__} {e}')

	def _is_root_domain(self, domain: str) -> bool:
		"""Check if a domain is a root domain (no subdomain present).

		Simple heuristic: only add www for domains with exactly 1 dot (domain.tld).
		For complex cases like country TLDs or subdomains, users should configure explicitly.

		Args:
			domain: The domain to check

		Returns:
			True if it's a simple root domain, False otherwise
		"""
		# Skip if it contains wildcards or protocol
		if '*' in domain or '://' in domain:
			return False

		return domain.count('.') == 1

	def _log_glob_warning(self) -> None:
		"""Log a warning about glob patterns in allowed_domains."""
		global _GLOB_WARNING_SHOWN
		if not _GLOB_WARNING_SHOWN:
			_GLOB_WARNING_SHOWN = True
			self.logger.warning(
				'⚠️ Using glob patterns in allowed_domains. '
				'Note: Patterns like "*.example.com" will match both subdomains AND the main domain.'
			)

	def _get_domain_variants(self, host: str) -> tuple[str, str]:
		"""Get both variants of a domain (with and without www prefix).

		Args:
			host: The hostname to process

		Returns:
			Tuple of (original_host, variant_host)
			- If host starts with www., variant is without www.
			- Otherwise, variant is with www. prefix
		"""
		if host.startswith('www.'):
			return (host, host[4:])  # ('www.example.com', 'example.com')
		else:
			return (host, f'www.{host}')  # ('example.com', 'www.example.com')

	def _in_domain_set(self, host: str, domains: set[str]) -> bool:
		"""host or its www variant is in the set, as punycode or (for an IDN entry like 'bücher.de') as unicode."""
		hosts = [host] + ([u] if (u := unicode_host(host)) else [])
		return any(v in domains for h in hosts for v in self._get_domain_variants(h))

	def _is_ip_address(self, host: str) -> bool:
		"""True iff `host` matches an IPv4 or IPv6 the browser would resolve.

		Mirrors WHATWG host canonicalization so non-standard IPv4 encodings
		(decimal, hex, octal, short-form, percent-encoded, Unicode digits)
		can't bypass `block_ip_addresses`. Never raises — unrecognizable
		hosts return False and fall through to domain-allowlist handling.
		"""
		import ipaddress
		import socket
		import unicodedata
		from urllib.parse import unquote

		bare = host.strip('[]')
		try:
			bare = unquote(bare)
		except Exception:
			pass
		try:
			bare = unicodedata.normalize('NFKC', bare)
		except Exception:
			pass
		# IDNA label separators NFKC misses (U+3002, U+FF61 → U+3002).
		bare = bare.replace('。', '.').replace('｡', '.')

		try:
			ipaddress.ip_address(bare)
			return True
		except Exception:
			pass
		# Non-standard IPv4 (decimal, hex, octal, short-form) — `inet_aton`
		# accepts the same liberal forms the kernel resolver does.
		try:
			socket.inet_aton(bare)
			return True
		except Exception:
			return False

	def _is_url_allowed(self, url: str) -> bool:
		"""Check if a URL is allowed based on the allowed_domains configuration.

		Args:
			url: The URL to check

		Returns:
			True if the URL is allowed, False otherwise
		"""

		# Always allow internal browser targets (before any other checks)
		if url in ALWAYS_ALLOWED:
			return True

		profile = self.browser_session.browser_profile

		# data: and blob: URLs have no host of their own. Under an allowlist a data: page is a page from no allowed
		# domain (it can script a redirect anywhere), and a blob: URL is judged by the origin it carries.
		scheme = url.strip(C0_AND_SPACE).split(':', 1)[0].lower()
		if scheme in ('data', 'blob'):
			if not profile.allowed_domains:
				return True
			return scheme == 'blob' and self._is_url_allowed(url.strip(C0_AND_SPACE)[5:])

		# Parse the URL the way the browser does (see parse_url)
		parsed = parse_url(url)
		if parsed is None:
			return False
		host = parsed.host

		# Check if IP addresses should be blocked (before domain checks)
		if profile.block_ip_addresses:
			if self._is_ip_address(host):
				return False

		# If no allowed_domains specified, allow all URLs
		if not profile.allowed_domains and not profile.prohibited_domains:
			return True

		# Check allowed domains (fast path for sets, slow path for lists with patterns)
		if profile.allowed_domains:
			allowed_domains = profile.allowed_domains

			if isinstance(allowed_domains, set):
				# Fast path: O(1) exact hostname match - check both www and non-www variants
				return self._in_domain_set(host, allowed_domains)
			else:
				# Slow path: O(n) pattern matching for lists
				return any(self._is_url_match(parsed, pattern) for pattern in allowed_domains)

		# Check prohibited domains (fast path for sets, slow path for lists with patterns)
		if profile.prohibited_domains:
			prohibited_domains = profile.prohibited_domains

			if isinstance(prohibited_domains, set):
				# Fast path: O(1) exact hostname match - check both www and non-www variants
				return not self._in_domain_set(host, prohibited_domains)
			else:
				# Slow path: O(n) pattern matching for lists
				return not any(self._is_url_match(parsed, pattern, prohibited=True) for pattern in prohibited_domains)

		return True

	def _is_url_match(self, u: ParsedUrl, pattern: str, prohibited: bool = False) -> bool:
		"""Check if a parsed URL matches a pattern.

		A pattern with a scheme is compared on the parsed scheme, host, port and path (browser-use 1.0
		domains.pattern_matches), never as a string prefix: 'http://example.com' does not match
		http://example.com.evil.com or http://example.com@evil.com. Without a port it means the default port,
		except in prohibited_domains, where it covers every port.
		"""
		p = pattern.strip()
		if '://' in p:
			if '*' in p:
				self._log_glob_warning()
			p_scheme, rest = p.split('://', 1)
			p_host, slash, p_path = rest.partition('/')
			p_host, p_port = _split_port(p_host)
			if not fnmatchcase(u.scheme, p_scheme.lower()) or not (p_host == '*' or _host_matches(u.host, p_host)):
				return False
			if p_port:
				if not fnmatchcase(u.port or DEFAULT_PORT.get(u.scheme, ''), p_port):
					return False
			elif not prohibited and u.port and u.port != DEFAULT_PORT.get(u.scheme):
				return False
			if not slash:
				return True
			return fnmatchcase(u.path, f'/{p_path}') if '*' in p_path else u.path.startswith(f'/{p_path}')

		# Domain-only patterns match http/https only
		if u.scheme not in WEB:
			return False
		if '*' in p:
			self._log_glob_warning()
			if p.startswith('*.'):
				# Pattern like *.example.com should match subdomains and main domain
				base = canonical_host(p[2:])
				return u.host == base or u.host.endswith('.' + base)
			return fnmatchcase(u.host, _glob(p))
		# Domain-only pattern; if pattern is a root domain, also allow its www subdomain
		h = canonical_host(p)
		return u.host == h or (self._is_root_domain(p) and u.host == f'www.{h}')
