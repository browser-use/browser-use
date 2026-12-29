"""Version comparisons in the CLI upgrade hint, without contacting PyPI."""

import pytest

from browser_use import update_check, utils


@pytest.mark.parametrize(
	'installed,latest,show_hint',
	[
		('1.0.9', '1.0.10', True),
		('1.0.10', '1.0.9', False),
		('1.0.12rc1', '1.0.12', True),
		('1.0.12.dev3', '1.0.12', True),
		('1.0.12', '1.0.12.post1', True),
		('1.0.12.post1', '1.0.12', False),
		('1.0.12', '1.0.12.dev3', False),
		('1.0.12', '1.0.12.invalid', False),
		('1.0.12', '1.0.13junk', False),
		('1.0.12.1', '1.0.12', False),
		('1.0.12', '1.0.12.1', True),
		('1.0.12', '1.0.12', False),
		('1.0.12+local', '1.0.12', False),
		('1.0.12', '1!1.0', True),
		('1.0.12', 'v1.0.13', True),
		('1.0.12a1', '1.0.12b1', True),
		('1.0.12', '1.0.12.0', False),
		('unknown', '1.0.12', False),
		('1.0.12', None, False),
	],
)
def test_upgrade_hint_orders_package_versions(monkeypatch, installed, latest, show_hint):
	monkeypatch.delenv('CI', raising=False)
	monkeypatch.delenv('BROWSER_USE_NO_UPDATE_CHECK', raising=False)
	monkeypatch.setattr(utils, 'get_install_source', lambda: 'pip')
	monkeypatch.setattr(utils, 'get_browser_use_version', lambda: installed)
	monkeypatch.setattr(update_check, '_latest', lambda: latest)
	monkeypatch.setattr(update_check, 'upgrade_command', lambda: 'upgrade here')
	hint = update_check.upgrade_hint(RuntimeError('browser failed'))
	assert bool(hint) is show_hint
	if show_hint:
		assert latest in hint and 'upgrade here' in hint
