"""update_check: a PyPI post-release is newer than the final release it follows, so the upgrade hint names it."""

from browser_use.update_check import _key, upgrade_hint


def test_key_orders_post_releases_after_their_final_release():
	release, post1, post2 = (_key(v) for v in ('1.0.3', '1.0.3.post1', '1.0.3.post2'))
	assert release is not None and post1 is not None and post2 is not None
	assert release < post1 < post2


def test_key_keeps_prerelease_numeric_and_unknown_ordering():
	rc1, release, later = (_key(v) for v in ('1.0.3rc1', '1.0.3', '1.0.10'))
	assert rc1 is not None and release is not None and later is not None
	assert rc1 < release < later
	assert _key('unknown') is None


def test_upgrade_hint_names_a_post_release(monkeypatch):
	monkeypatch.setattr('browser_use.update_check._latest', lambda: '1.0.3.post1')
	monkeypatch.setattr('browser_use.utils.get_browser_use_version', lambda: '1.0.3')
	monkeypatch.setattr('browser_use.utils.get_install_source', lambda: 'pip')
	monkeypatch.delenv('BROWSER_USE_NO_UPDATE_CHECK', raising=False)
	monkeypatch.delenv('CI', raising=False)
	hint = upgrade_hint(RuntimeError('cannot reach a browser'))
	assert 'browser-use 1.0.3.post1 is out (you have 1.0.3)' in hint
