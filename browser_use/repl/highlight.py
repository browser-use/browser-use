"""Browser Use's orange box around the element a click, focus or text input reached. Agent(highlight_actions=False) turns
it off.

Nothing is written into the page: the box is Chrome's DevTools overlay (CDP Overlay.highlightRect around the element's
DOM.getContentQuads), which Chrome paints over the page outside its DOM, so no page script, MutationObserver or
accessibility tree sees it. A rectangle, not Overlay.highlightNode: that one outlines only an element's own CSS border,
so a borderless link got a faint tint and no outline. The focused element of a text input is read in an isolated world,
not the page's own. The overlay shows in the live view and screencasts; it is drawn on a background thread, so no action
waits for it, and hidden after HIGHLIGHT_S. One box at a time: a draw hides the previous one, also in another frame or
tab. A screenshot hides it first and holds back later draws until it is captured: the model, and the judge
(Repl.screenshot), never see a box. Every failure (detached node, navigation, an unsupported target) is swallowed.
"""

import contextlib
import threading
from collections.abc import Callable, Iterator
from typing import Any

TIMEOUT_S = 5.0
HIGHLIGHT_S = 1.3  # as long as 0.x highlight_interaction_element's brackets were on screen

ORANGE = {'r': 255, 'g': 127, 'b': 39}
BOX = {'color': {**ORANGE, 'a': 0.15}, 'outlineColor': {**ORANGE, 'a': 1}}  # Overlay.highlightRect's fill and outline


class Highlighter:
	"""after(method, session_id, params): call after each successful CDP call; draws for mouseReleased, DOM.focus and
	Input.insertText. hidden(): wrap a screenshot capture."""

	def __init__(self, cdp: Callable[..., Any], session: Callable[[], str | None], dialog: Callable[[], Any]):
		self.cdp = cdp  # raw cdp(method, session_id, **params): not counted, no dialog probe
		# the attached tab's session: the box is hidden through its own tab's session, also after switch_tab()
		self.session = session
		self.dialog = dialog  # a JS dialog is open: the page answers no Runtime call until it is handled
		self.lock = threading.Lock()  # one draw or one capture at a time
		self.generation_lock = threading.Lock()  # an action never waits for the overlay's CDP calls
		self.generation = 0  # a newer action supersedes a draw still resolving its node
		self.shown: tuple[str | None, int] | None = None  # (session, generation) of the one box on screen

	def after(self, method: str, session_id: str | None, params: dict) -> None:
		if not (
			(method == 'Input.dispatchMouseEvent' and params.get('type') == 'mouseReleased')
			or method in ('DOM.focus', 'Input.insertText')
		):
			return
		with self.generation_lock:
			self.generation += 1
			generation = self.generation
		threading.Thread(target=self._draw, args=(generation, method, session_id, params), daemon=True).start()

	def _current(self, generation: int) -> bool:
		with self.generation_lock:
			return generation == self.generation

	def _call(self, method: str, session_id: str | None, **params: Any) -> dict:
		return self.cdp(method, session_id, _response_timeout=TIMEOUT_S, **params)

	def _draw(self, generation: int, method: str, session_id: str | None, params: dict) -> None:
		group = f'browser-use-highlight-{generation}'
		try:
			session_id = session_id or self.session()
			if method == 'Input.dispatchMouseEvent':
				hit = self._call('DOM.getNodeForLocation', session_id, x=round(params['x']), y=round(params['y']))
				node = {'backendNodeId': hit['backendNodeId']}
			elif method == 'DOM.focus':
				node = next({k: params[k]} for k in ('backendNodeId', 'nodeId', 'objectId') if k in params)
			else:  # the focused element, read in an isolated world: page getters never run and see nothing
				frame = self._call('Page.getFrameTree', session_id)['frameTree']['frame']['id']
				ctx = self._call('Page.createIsolatedWorld', session_id, frameId=frame, worldName='browser-use-highlight')
				r = self._call(
					'Runtime.evaluate',
					session_id,
					expression='document.activeElement',
					contextId=ctx['executionContextId'],
					objectGroup=group,
				)
				node = {'objectId': r['result']['objectId']}
			rect = self._rect(session_id, node)
			if not self._current(generation):
				return
			with self.lock:
				if not self._current(generation):
					return
				# DOM is enabled on every tab the daemon attaches; Overlay is per session and idempotent
				self._call('Overlay.enable', session_id)
				if not self._current(generation):  # a newer action arrived while enabling the overlay
					return
				self._call('Overlay.highlightRect', session_id, **rect, **BOX)
				if self.shown and self.shown[0] != session_id:  # a box in another tab or frame session
					self._hide(self.shown[0])
				self.shown = (session_id, generation)
			timer = threading.Timer(HIGHLIGHT_S, self._expire, args=(session_id, generation))
			timer.daemon = True
			timer.start()
		except Exception:  # detached nodes, navigation, an unsupported target: the action is not affected
			pass
		finally:
			if method == 'Input.insertText':
				with contextlib.suppress(Exception):
					self._call('Runtime.releaseObjectGroup', session_id, objectGroup=group)

	def _rect(self, session_id: str | None, node: dict) -> dict:
		"""The element's box in its frame's viewport: the union of its content quads (an inline link spans lines)."""
		quads = self._call('DOM.getContentQuads', session_id, **node)['quads']
		xs, ys = [v for q in quads for v in q[0::2]], [v for q in quads for v in q[1::2]]
		x, y = round(min(xs)), round(min(ys))
		return {'x': x, 'y': y, 'width': round(max(xs)) - x, 'height': round(max(ys)) - y}

	def _expire(self, session_id: str | None, generation: int) -> None:
		with self.lock:
			if self.shown == (session_id, generation):
				self._hide(session_id)
				self.shown = None

	def _hide(self, session_id: str | None) -> None:
		with contextlib.suppress(Exception):
			self._call('Overlay.hideHighlight', session_id)

	@contextlib.contextmanager
	def hidden(self) -> Iterator[None]:
		"""For a screenshot: hide the box still on screen; draws that finish meanwhile wait until after the capture."""
		with self.lock:
			# under a dialog the capture fails too; the box is hidden before the next one
			if self.shown and not self.dialog():
				self._hide(self.shown[0])
				self.shown = None
			yield
