"""update_check: version ordering for the CLI upgrade hint and the upgrade command chosen for each install source."""

import importlib.util
import sys

from browser_use.update_check import _key, upgrade_command


def test_key_orders_prereleases_before_a_release_and_versions_numerically():
	a1, b1, rc1, release, later = (_key(v) for v in ('1.0.3a1', '1.0.3b1', '1.0.3rc1', '1.0.3', '1.0.10'))
	assert a1 is not None and b1 is not None and rc1 is not None and release is not None and later is not None
	assert a1 < b1 < rc1 < release < later


def test_key_is_none_for_a_version_it_cannot_parse():
	assert _key('unknown') is None


def _prefix(tmp_path, monkeypatch, name):
	"""A fake sys.prefix for one install layout, with a known installed version."""
	prefix = tmp_path / name
	prefix.mkdir()
	monkeypatch.setattr(sys, 'prefix', str(prefix))
	monkeypatch.setattr(sys, 'executable', '/usr/bin/python3')
	monkeypatch.setattr('browser_use.utils.get_browser_use_version', lambda: '1.0.3')
	return prefix


def test_upgrade_command_for_a_uvx_cached_env(tmp_path, monkeypatch):
	_prefix(tmp_path, monkeypatch, 'archive-v0')
	assert upgrade_command() == 'uvx browser-use@latest (in an MCP config: browser-use@latest, not browser-use==1.0.3)'


def test_upgrade_command_for_a_uv_tool_env(tmp_path, monkeypatch):
	prefix = _prefix(tmp_path, monkeypatch, 'tool')
	(prefix / 'uv-receipt.toml').write_text('', encoding='utf-8')
	assert upgrade_command() == 'uv tool install browser-use@latest'


def test_upgrade_command_for_a_pipx_env(tmp_path, monkeypatch):
	prefix = _prefix(tmp_path, monkeypatch, 'pipx')
	(prefix / 'pipx_metadata.json').write_text('{}', encoding='utf-8')
	assert upgrade_command() == 'pipx upgrade browser-use'


def test_upgrade_command_for_a_uv_venv_without_pip(tmp_path, monkeypatch):
	prefix = _prefix(tmp_path, monkeypatch, 'venv')
	(prefix / 'pyvenv.cfg').write_text('uv = 0.9.0\n', encoding='utf-8')
	monkeypatch.setattr(importlib.util, 'find_spec', lambda *args, **kwargs: None)
	assert upgrade_command() == 'uv pip install --python /usr/bin/python3 -U browser-use'


def test_upgrade_command_quotes_a_python_path_with_spaces(tmp_path, monkeypatch):
	prefix = _prefix(tmp_path, monkeypatch, 'venv spaces')
	(prefix / 'pyvenv.cfg').write_text('uv = 0.9.0\n', encoding='utf-8')
	monkeypatch.setattr(importlib.util, 'find_spec', lambda *args, **kwargs: None)
	monkeypatch.setattr(sys, 'executable', '/opt/my env/bin/python')
	assert upgrade_command() == 'uv pip install --python "/opt/my env/bin/python" -U browser-use'


def test_upgrade_command_for_a_pip_install(tmp_path, monkeypatch):
	_prefix(tmp_path, monkeypatch, 'pip')
	assert upgrade_command() == '/usr/bin/python3 -m pip install -U browser-use'
