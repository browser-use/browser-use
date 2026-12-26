"""Action highlights (a DevTools overlay, nothing in the page) on a real headless Chrome; no provider calls."""

import pytest
from conftest import script
from PIL import Image

from browser_use import Agent, Browser
from browser_use.repl.highlight import BOX, Highlighter

PAGE = (
	"data:text/html,<body style='margin:0;background:white'>"
	"<button style='position:absolute;left:100px;top:100px;width:200px;height:80px'>Go</button>"
)
# The box on screen: a raw capture (not screenshot(), which hides it) has its orange; the page's DOM never has it.
ON = """
import base64, io, time
from browser_harness import helpers as _h
from PIL import Image
def on():
    d = _h._send({'method': 'Page.captureScreenshot', 'params': {'format': 'png'}, 'session_id': None})['result']['data']
    rgb = Image.open(io.BytesIO(base64.b64decode(d))).convert('RGB').tobytes()
    return sum(r > 200 and 80 < g < 170 and b < 100 for r, g, b in zip(rgb[::3], rgb[1::3], rgb[2::3])) > 100
def wait_on():
    t = time.time()
    while not on() and time.time() - t < 3:
        time.sleep(0.05)
    return on()
in_dom = lambda: js("document.querySelectorAll('[data-browser-use-interaction-highlight]').length")
"""
# Click the button, then wait (at most 3 s) for the box to be on screen.
CLICK = (
	ON
	+ f"""
new_tab({PAGE!r}); wait_for_load()
click_at_xy(200, 140)
shown = wait_on()
"""
)


def test_a_new_action_does_not_wait_for_the_previous_overlay():
	"""A slow, best-effort overlay must not block the next successful action."""
	import threading

	entered, release, returned, drawn = (threading.Event() for _ in range(4))
	painted = []

	def cdp(method, session_id=None, **params):
		if method == 'DOM.getContentQuads':
			return {'quads': [[0, 0, 10, 0, 10, 10, 0, 10]]}
		if method == 'Overlay.enable' and session_id == 'first':
			entered.set()
			release.wait(5)
		if method == 'Overlay.highlightRect':
			painted.append(session_id)
			if session_id == 'second':
				drawn.set()
		return {}

	highlighter = Highlighter(cdp, lambda: None, lambda: None)
	highlighter.after('DOM.focus', 'first', {'nodeId': 1})
	assert entered.wait(5)

	def next_action():
		highlighter.after('DOM.focus', 'second', {'nodeId': 2})
		returned.set()

	thread = threading.Thread(target=next_action, daemon=True)
	thread.start()
	try:
		assert returned.wait(1), 'the action waited for the previous overlay CDP command'
	finally:
		release.set()
		thread.join(5)
	assert drawn.wait(5)
	with highlighter.hidden():
		assert painted == ['second']  # the draw superseded while enabling never paints
		assert highlighter.shown is None


def test_a_screenshot_holds_new_draws_without_blocking_actions():
	"""The screenshot's overlay lock must not delay scheduling the next action or admit a new draw."""
	import threading

	first_drawn, second_resolved, second_drawn, returned = (threading.Event() for _ in range(4))
	calls = []

	def cdp(method, session_id=None, **params):
		calls.append((method, session_id))
		if method == 'DOM.getContentQuads':
			if session_id == 'second':
				second_resolved.set()
			return {'quads': [[0, 0, 10, 0, 10, 10, 0, 10]]}
		if method == 'Overlay.highlightRect':
			(first_drawn if session_id == 'first' else second_drawn).set()
		return {}

	highlighter = Highlighter(cdp, lambda: None, lambda: None)
	highlighter.after('DOM.focus', 'first', {'nodeId': 1})
	assert first_drawn.wait(5)

	def next_action():
		highlighter.after('DOM.focus', 'second', {'nodeId': 2})
		returned.set()

	thread = threading.Thread(target=next_action, daemon=True)
	try:
		with highlighter.hidden():
			assert ('Overlay.hideHighlight', 'first') in calls and highlighter.shown is None
			thread.start()
			assert returned.wait(1), 'the action waited for the screenshot to complete'
			assert second_resolved.wait(5)
			assert not second_drawn.is_set()  # no overlay painted during capture
	finally:
		if thread.ident is not None:
			thread.join(5)
	assert second_drawn.wait(5)
	with highlighter.hidden():
		assert ('Overlay.hideHighlight', 'second') in calls and highlighter.shown is None


def orange(path) -> int:
	"""Pixels of the box's rgb(255,127,39) outline, with JPEG tolerance."""
	rgb = Image.open(path).convert('RGB').tobytes()
	return sum(r > 200 and 80 < g < 170 and b < 100 for r, g, b in zip(rgb[::3], rgb[1::3], rgb[2::3], strict=True))


async def run(chrome, workspace, code: str, expression: str, **options) -> str:
	model, _ = script(('python', {'code': code}), ('finish_from_repl', {'success': True, 'expression': expression}))
	r = await Agent('t', model, browser=Browser(cdp_url=chrome['http']), workspace=workspace, **options).run()
	return str(r.final_result())


@pytest.mark.parametrize('options', [{}, {'highlight_actions': False}])
async def test_a_click_draws_the_box_unless_highlight_actions_is_false(chrome, tmp_path, options):
	assert await run(chrome, tmp_path, CLICK + 'n = in_dom()', 'f"{shown} {n}"', **options) == f'{options == {}} 0'


async def test_screenshots_never_show_the_brackets(chrome, tmp_path):
	"""The model must see the page, not our overlay: a screenshot taken while the box is on screen has none."""
	code = CLICK + 'time.sleep(0.2); path = screenshot(); after = on()'
	shown, after, path = (await run(chrome, tmp_path / 'a', code, 'f"{shown} {after} {path}"')).split(' ', 2)
	assert (shown, after) == ('True', 'False')  # on screen until the capture, which hid it
	assert orange(tmp_path / 'a' / path) == 0
	# the same check finds a box drawn by hand (highlights off, so nothing hides it)
	draw = f'cdp("Overlay.enable"); cdp("Overlay.highlightRect", x=100, y=100, width=200, height=80, **{BOX!r})'
	code = f'import time; new_tab({PAGE!r}); wait_for_load(); {draw}; time.sleep(0.2); path = screenshot()'
	path = await run(chrome, tmp_path / 'b', code, 'path', highlight_actions=False)
	assert orange(tmp_path / 'b' / path) > 100


IFRAME = (
	"data:text/html,<body style='margin:0;background:white'><iframe style='position:absolute;left:50px;top:50px;"
	"width:400px;height:200px;border:0' srcdoc='<input style=position:absolute;left:50px;top:50px;width:200px;height:40px>'>"
)
# A box drawn, then a second action, the screenshot taken while one may be up; `drawn`: the first was on screen.
TWO = {
	# a click into an input in an iframe draws there; typing draws around the iframe element in the top document
	'iframe': ON + f'new_tab({IFRAME!r}); wait_for_load(); click_at_xy(200, 120); drawn = wait_on(); type_text("hi")',
	# a box on tab a; tab b opened and left again (switch_tab attaches a new session)
	'tab': CLICK + "drawn = shown; a = current_tab(); new_tab('data:text/html,b'); wait_for_load(); switch_tab(a)",
}


@pytest.mark.parametrize('case', TWO)
async def test_screenshots_never_show_an_earlier_overlay_in_another_document(chrome, tmp_path, case):
	drawn, path = (await run(chrome, tmp_path, TWO[case] + '; time.sleep(0.3); path = screenshot()', 'f"{drawn} {path}"')).split(
		' ', 1
	)
	assert drawn == 'True'  # else no overlay was up and the check below passes for nothing
	assert orange(tmp_path / path) == 0
