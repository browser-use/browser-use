import json

import pytest

from browser_use import attach_status, harness_cloud


def test_caller_uses_operator_label_and_reason(monkeypatch):
	monkeypatch.setenv('BU_ATTACH_LABEL', 'screenshot task')
	monkeypatch.setenv('BU_ATTACH_REASON', 'attach a screenshot\nto the issue')
	who = attach_status.caller()
	assert who['label'] == 'screenshot task'
	assert who['reason'] == 'attach a screenshot to the issue'
	assert who['verified'] is True


def test_caller_without_label_or_session_is_unverified(monkeypatch):
	monkeypatch.delenv('BU_ATTACH_LABEL', raising=False)
	monkeypatch.delenv('BU_ATTACH_REASON', raising=False)
	monkeypatch.setenv('BH_OWNER', 'default')
	who = attach_status.caller()
	assert who['label'] is None
	assert who['session'] is None
	assert who['verified'] is False


def test_announce_prints_who_and_records_pending(tmp_path, monkeypatch, capsys):
	monkeypatch.setattr(attach_status, 'status_path', lambda: tmp_path / 'attach-status.log')
	who = {
		'label': 'screenshot task',
		'reason': 'issue screenshot',
		'host': None,
		'session': 'abc123',
		'program': 'browser-use',
		'pid': 42,
		'verified': True,
	}
	attach_status.announce(target='personal Chrome', daemon='default', reused=False, who=who)
	attach_status.finish('connected', target='personal Chrome', daemon='default', reused=False, who=who)
	err = capsys.readouterr().err
	assert 'screenshot task' in err
	assert 'requesting access to your personal Chrome' in err
	assert 'Reason: issue screenshot.' in err
	entries = [json.loads(line) for line in (tmp_path / 'attach-status.log').read_text().splitlines()]
	assert [e['status'] for e in entries] == ['pending', 'connected']
	assert entries[0]['caller']['label'] == 'screenshot task'
	assert entries[0]['reused_daemon'] is False


def test_announce_says_when_the_shared_daemon_is_reused(tmp_path, monkeypatch, capsys):
	monkeypatch.setattr(attach_status, 'status_path', lambda: tmp_path / 'attach-status.log')
	who = {'label': None, 'reason': None, 'host': None, 'session': None, 'program': None, 'pid': 7, 'verified': False}
	attach_status.announce(target='personal Chrome', daemon='default', reused=True, who=who)
	err = capsys.readouterr().err
	assert 'unverified caller' in err
	assert 'reusing the shared daemon' in err
	assert 'No reason supplied.' in err


@pytest.mark.parametrize(
	('error', 'expected'),
	[
		(None, 'connected'),
		(RuntimeError('permission-blocked: no answer'), 'timed_out'),
		(RuntimeError('user declined'), 'declined'),
		(RuntimeError('socket closed'), 'disconnected'),
	],
)
def test_outcome_mapping(error, expected):
	assert attach_status.outcome(error) == expected


def test_local_chrome_attach_is_announced_and_recorded(tmp_path, monkeypatch, capsys):
	from browser_harness import admin

	monkeypatch.setattr(attach_status, 'status_path', lambda: tmp_path / 'attach-status.log')
	monkeypatch.setenv('BU_ATTACH_LABEL', 'cli task')
	monkeypatch.setattr(harness_cloud, '_check_socket_path', lambda name: None)
	monkeypatch.setattr(harness_cloud, 'was_cloud', lambda name: False)
	monkeypatch.setattr(admin, '_is_local_chrome_mode', lambda env=None: True)
	monkeypatch.setattr(admin, 'daemon_alive', lambda name=None: True)
	monkeypatch.setattr(admin, 'ensure_daemon', lambda wait=None, name=None, env=None: None)
	monkeypatch.setattr('browser_use.browser.local.require_debug_port_unless_attached', lambda name=None: None)
	harness_cloud.ensure_daemon(name='default')
	err = capsys.readouterr().err
	assert 'cli task' in err
	assert 'reusing the shared daemon' in err
	entries = [json.loads(line) for line in (tmp_path / 'attach-status.log').read_text().splitlines()]
	assert [e['status'] for e in entries] == ['pending', 'connected']
