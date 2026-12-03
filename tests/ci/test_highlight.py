"""Action highlights (a DevTools overlay, nothing in the page) on a real headless Chrome; no provider calls."""

import pytest
from conftest import script
from PIL import Image

from browser_use import Agent, Browser
from browser_use.repl.highlight import CONFIG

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


def orange(path) -> int:
	"""Pixels of the brackets' rgb(255,127,39), with JPEG tolerance."""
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
	draw = f'cdp("Overlay.enable"); cdp("Overlay.highlightNode", highlightConfig={CONFIG!r}, backendNodeId=cdp("DOM.getNodeForLocation", x=200, y=140)["backendNodeId"])'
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
