"""bu.state() serialization of an accessibility tree, without a browser."""

import threading
from concurrent.futures import ThreadPoolExecutor

from browser_use import ax


def state_of(*nodes: dict) -> str:
	"""state() of a canned Accessibility.getFullAXTree answer, as Chrome gives it for a settled page."""
	h = ax.AxHelpers.__new__(ax.AxHelpers)  # no Chrome and no event pump: state() only reads the tree here
	h.last, h.acted, h.acted_at = {}, False, 0.0
	h.dialogs, h._lock = [], threading.Lock()
	h.log = lambda text: None
	h.cdp = lambda *args, **kwargs: {}
	h.settle = lambda **kwargs: {
		'why': 'quiet',
		'pending': 0,
		'ms': 1,
		'probe': {'ready': 'complete', 'idle': 1000, 'url': 'https://example.com/', 'title': 'Demo', 'files': False},
	}
	h._capture = lambda: [{'url': '', 'nodes': list(nodes)}]
	h._visible_text = lambda: ''
	h._file_inputs = lambda: []
	h._pool = ThreadPoolExecutor(1)
	try:
		return h.state()
	finally:
		h._pool.shutdown(wait=False)


def test_state_does_not_call_a_mixed_checkbox_checked():
	"""A tri-state "Select all" checkbox that Chrome reports as checked='mixed' is partly, not fully, selected."""
	root = {
		'nodeId': '1',
		'role': {'value': 'RootWebArea'},
		'name': {'value': 'Demo'},
		'childIds': ['2'],
		'backendDOMNodeId': 1,
	}
	select_all = {
		'nodeId': '2',
		'role': {'value': 'checkbox'},
		'name': {'value': 'Select all'},
		'backendDOMNodeId': 2,
		'properties': [
			{'name': 'focusable', 'value': {'value': True}},
			{'name': 'checked', 'value': {'value': 'mixed'}},
		],
	}
	out = state_of(root, select_all)
	assert out.endswith('[2] checkbox "Select all" mixed\n[/state]'), out
