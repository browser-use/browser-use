"""Initial selection on an explicitly configured MCP connection."""

import json
from unittest.mock import Mock

import pytest
from browser_harness import admin, helpers

from browser_use.mcp import cli_mcp


@pytest.mark.parametrize('own', [True, False])
def test_active_requires_external_endpoint(monkeypatch, own):
	monkeypatch.setenv('BROWSER_USE_INITIAL_TAB', 'active')
	monkeypatch.delenv('BU_CDP_WS', raising=False)
	monkeypatch.delenv('BU_CDP_URL', raising=False)
	if own:
		monkeypatch.setenv('BU_CDP_URL', 'http://localhost:9222')
	server = cli_mcp.CLIMCPServer(own_browser=own)
	monkeypatch.setattr(cli_mcp, '_no_chrome_here', lambda: pytest.fail('tried fallback'))
	with pytest.raises(RuntimeError, match='BROWSER_USE_INITIAL_TAB'):
		server._attach()


def _active_server(chrome, daemon, monkeypatch, endpoint):
	monkeypatch.setattr(admin, 'NAME', daemon['BU_NAME'])
	monkeypatch.setattr(helpers, 'NAME', daemon['BU_NAME'])
	monkeypatch.setenv('BU_NAME', daemon['BU_NAME'])
	monkeypatch.delenv('BU_CDP_WS', raising=False)
	monkeypatch.delenv('BU_CDP_URL', raising=False)
	monkeypatch.setenv('BU_CDP_WS' if endpoint == 'ws' else 'BU_CDP_URL', chrome[endpoint])
	monkeypatch.setenv('BROWSER_USE_INITIAL_TAB', 'active')
	return cli_mcp.CLIMCPServer()


@pytest.mark.chrome
@pytest.mark.parametrize('endpoint', ['ws', 'http'])
async def test_initial_active_tab(chrome, daemon, monkeypatch, endpoint):
	from mcp import types
	from websockets.sync.client import connect

	server = _active_server(chrome, daemon, monkeypatch, endpoint)
	handler = server.server._request_handlers['tools/call'].handler

	async def run(code):
		r = await handler(Mock(), types.CallToolRequestParams(name='browser_exec', arguments={'code': code}))
		assert isinstance(r, types.CallToolResult)
		assert not r.is_error, r.content
		assert isinstance(r.content[0], types.TextContent)
		return r.content[0].text.strip()

	with connect(chrome['ws']) as ws:

		def call(method, **params):
			ws.send(json.dumps({'id': 1, 'method': method, 'params': params}))
			return json.loads(ws.recv(timeout=5))['result']

		created = []
		try:
			for _ in range(2):
				created.append(call('Target.createTarget', url='about:blank')['targetId'])
			a, b = created
			before = {t['targetId'] for t in call('Target.getTargets')['targetInfos']}
			call('Target.activateTarget', targetId=a)
			current = 'print(current_tab()["targetId"])'
			assert await run(current) == a
			call('Target.activateTarget', targetId=b)
			assert await run(current) == a
			assert await run(f'switch_tab("{b}"); {current}') == b
			assert {t['targetId'] for t in call('Target.getTargets')['targetInfos']} == before
		finally:
			for target in created:
				call('Target.closeTarget', targetId=target)


@pytest.mark.chrome
def test_active_tab_reselected_after_daemon_restart(chrome, daemon, monkeypatch):
	from browser_use.mcp import initial_tab

	server = _active_server(chrome, daemon, monkeypatch, 'ws')
	select = Mock(wraps=initial_tab.select_active_tab)
	monkeypatch.setattr(initial_tab, 'select_active_tab', select)
	server._attach()
	server._attach()
	select.assert_called_once_with(chrome['ws'])

	admin.restart_daemon(daemon['BU_NAME'], require_clean=True)
	server._attach()
	assert select.call_count == 2


def test_active_tab_retries_if_daemon_changes_during_selection(monkeypatch):
	from browser_use.mcp import initial_tab

	server = _active_server({'ws': 'ws://localhost'}, {'BU_NAME': 'test'}, monkeypatch, 'ws')
	monkeypatch.setattr(cli_mcp.harness_cloud, 'ensure_daemon', Mock())
	monkeypatch.setattr(cli_mcp.ipc, 'identify', Mock(side_effect=[None, 1, 2, 2, 2, 2]))
	select = Mock()
	monkeypatch.setattr(initial_tab, 'select_active_tab', select)
	with pytest.raises(RuntimeError, match='Cannot identify'):
		server._attach()
	select.assert_not_called()
	with pytest.raises(RuntimeError, match='changed during tab selection'):
		server._attach()
	server._attach()
	server._attach()
	assert select.call_count == 2


@pytest.mark.chrome
def test_active_tab_rejects_rerouted_endpoint(chrome, daemon, chrome_binary, monkeypatch):
	"""The same /json/version URL can return another browser while the daemon stays connected."""
	from browser_use.browser.local import LocalBrowser
	from browser_use.mcp import initial_tab

	server = _active_server(chrome, daemon, monkeypatch, 'http')
	switch = Mock(wraps=helpers.switch_tab)
	monkeypatch.setattr(helpers, 'switch_tab', switch)
	other = LocalBrowser()
	try:
		ws = other.start(headless=True, executable_path=chrome_binary)
		monkeypatch.setattr(initial_tab, '_ws_url', Mock(side_effect=[ws, chrome['ws']]))
		with pytest.raises(RuntimeError, match='CDP endpoint.*BU_NAME'):
			server._attach()
		switch.assert_not_called()
		server._attach()
		switch.assert_called_once()
	finally:
		other.stop()


@pytest.mark.parametrize(
	'states', [[], [(True, False)], [(False, True), (False, True)], [(True, True), (True, True)], TimeoutError('secret')]
)
def test_failed_selection_retries_without_switching(monkeypatch, states):
	from browser_use.mcp import initial_tab

	monkeypatch.setenv('BROWSER_USE_INITIAL_TAB', 'active')
	monkeypatch.setenv('BU_CDP_URL', 'http://localhost:9222')
	monkeypatch.setattr(cli_mcp.harness_cloud, 'ensure_daemon', Mock())
	monkeypatch.setattr(cli_mcp.ipc, 'identify', lambda name: 123)
	server = cli_mcp.CLIMCPServer()
	tabs = [{'targetId': str(i), 'owner': None} for i in range(2)]
	count = len(states) if isinstance(states, list) else 2
	monkeypatch.setattr(helpers, 'list_tabs', Mock(side_effect=[tabs[:count], tabs]))
	switch = Mock()
	monkeypatch.setattr(helpers, 'switch_tab', switch)
	probe = Mock(side_effect=[states, [(True, False), (False, True)]])
	monkeypatch.setattr(initial_tab, '_probe', probe)
	with pytest.raises(RuntimeError, match='Cannot determine') as exc:
		server._attach()
	assert 'secret' not in str(exc.value)
	switch.assert_not_called()
	server._attach()
	server._attach()
	switch.assert_called_once_with(tabs[1])
	assert probe.call_count == 2


def test_taken_tab_is_never_probed(monkeypatch):
	from browser_use.mcp import initial_tab

	monkeypatch.setattr(helpers, 'list_tabs', lambda: [{'owner': 'taken'}])
	monkeypatch.setattr(initial_tab, '_probe', lambda *_: pytest.fail('probed another agent’s tab'))
	with pytest.raises(RuntimeError, match='another agent'):
		initial_tab.select_active_tab('ws://localhost')
