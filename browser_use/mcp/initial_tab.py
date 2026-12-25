"""Read focus without taking ownership of every tab in browser-harness."""

import json
import time

from browser_harness import helpers
from websockets.sync.client import connect

from browser_use.browser.browser import _ws_url
from browser_use.utils import tls_context


def _probe(url: str, tabs: list[dict]) -> list[tuple[bool, bool]] | None:
	# helpers.js(target_id=...) claims the tab. Use a short-lived CDP connection instead.
	ws = _ws_url(url)
	with connect(ws, open_timeout=5, close_timeout=1, ssl=tls_context() if ws.startswith('wss:') else None) as client:
		deadline = time.monotonic() + 10
		seq = 0

		def call(method: str, session: str | None = None, **params) -> dict:
			nonlocal seq
			seq += 1
			msg = {'id': seq, 'method': method, 'params': params}
			if session:
				msg['sessionId'] = session
			client.send(json.dumps(msg))
			while time.monotonic() < deadline:
				reply = json.loads(client.recv(timeout=max(0, deadline - time.monotonic())))
				if reply.get('id') == seq:
					return reply['result']
			raise TimeoutError

		# The same CDP URL can now route to a different browser than the daemon's open connection.
		targets = {t['targetId'] for t in call('Target.getTargets')['targetInfos']}
		if any(tab['targetId'] not in targets for tab in tabs):
			return None

		states = []
		for tab in tabs:
			sid = call('Target.attachToTarget', targetId=tab['targetId'], flatten=True)['sessionId']
			# Page scripts can override document.hasFocus(). Read the native properties in an isolated world.
			frame = call('Page.getFrameTree', sid)['frameTree']['frame']['id']
			context = call('Page.createIsolatedWorld', sid, frameId=frame)['executionContextId']
			value = call(
				'Runtime.evaluate',
				sid,
				contextId=context,
				returnByValue=True,
				expression='[document.hasFocus(), document.visibilityState === "visible"]',
			)['result']['value']
			if not isinstance(value, list) or len(value) != 2 or not all(isinstance(v, bool) for v in value):
				raise ValueError
			states.append((value[0], value[1]))
		return states


def select_active_tab(url: str) -> None:
	"""Switch only after all candidates have been inspected. Never activate a Chrome window."""
	tabs = helpers.list_tabs()
	if any(tab['owner'] == 'taken' for tab in tabs):
		raise RuntimeError('Cannot determine the active tab: another agent owns a tab. Use a dedicated browser.')
	try:
		states = _probe(url, tabs)
	except Exception:
		raise RuntimeError(
			'Cannot determine the active tab: a page could not be inspected. Retry or unset BROWSER_USE_INITIAL_TAB.'
		) from None
	if states is None:
		raise RuntimeError(
			'Cannot determine the active tab: the CDP endpoint is missing tabs listed by the daemon. '
			'Retry if tabs changed. If the browser changed, restart MCP with a new BU_NAME'
		)
	visible = [tab for tab, (_, shown) in zip(tabs, states, strict=True) if shown]
	focused = [tab for tab, state in zip(tabs, states, strict=True) if state == (True, True)]
	candidates = focused or visible
	if len(candidates) != 1:
		raise RuntimeError(
			f'Cannot determine a unique active tab ({len(focused)} focused, {len(visible)} visible). Focus one tab and retry.'
		)
	helpers.switch_tab(candidates[0])
