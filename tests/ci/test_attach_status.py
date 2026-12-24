import asyncio
import json
import threading
import time

import pytest

from browser_use import attach_status, harness_cloud


def test_caller_uses_operator_label_and_reason(monkeypatch):
	monkeypatch.setenv('BU_ATTACH_LABEL', 'screenshot task')
	monkeypatch.setenv('BU_ATTACH_REASON', 'attach a screenshot\nto the issue')
	monkeypatch.setenv('BH_OWNER', 'default')
	who = attach_status.caller()
	assert who['label'] == 'screenshot task'
	assert who['reason'] == 'attach a screenshot to the issue'
	assert who['verified'] is False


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
		(asyncio.CancelledError(), 'cancelled'),
	],
)
def test_outcome_mapping(error, expected):
	assert attach_status.outcome(error) == expected


def test_announce_survives_a_closed_stderr_and_a_failed_record(tmp_path, monkeypatch, capsys):
	who = {'label': 'task', 'reason': None, 'host': None, 'session': None, 'program': None, 'pid': 7, 'verified': True}
	blocker = tmp_path / 'blocker'
	blocker.write_text('not a dir')
	monkeypatch.setattr(attach_status, 'status_path', lambda: blocker / 'attach-status.log')
	attach_status.announce(target='personal Chrome', daemon='default', reused=False, who=who)
	assert 'Status could not be recorded' in capsys.readouterr().err

	class Closed:
		def write(self, text):
			raise ValueError('I/O operation on closed file')

		def flush(self):
			raise ValueError('I/O operation on closed file')

	monkeypatch.setattr(attach_status, 'status_path', lambda: tmp_path / 'attach-status.log')
	monkeypatch.setattr('sys.stderr', Closed())
	attach_status.announce(target='personal Chrome', daemon='default', reused=False, who=who)
	attach_status.finish('connected', target='personal Chrome', daemon='default', reused=False, who=who)
	entries = [json.loads(line) for line in (tmp_path / 'attach-status.log').read_text().splitlines()]
	assert [e['status'] for e in entries] == ['pending', 'connected']


def _local_chrome_daemon(tmp_path, monkeypatch, *, alive, ensure):
	from browser_harness import admin

	monkeypatch.setattr(attach_status, 'status_path', lambda: tmp_path / 'attach-status.log')
	monkeypatch.setenv('BU_ATTACH_LABEL', 'cli task')
	monkeypatch.setattr(harness_cloud, '_check_socket_path', lambda name: None)
	monkeypatch.setattr(harness_cloud, 'was_cloud', lambda name: False)
	monkeypatch.setattr(admin, '_is_local_chrome_mode', lambda env=None: True)
	monkeypatch.setattr(admin, 'daemon_alive', lambda name=None: alive)
	monkeypatch.setattr(admin, 'ensure_daemon', ensure)
	monkeypatch.setattr('browser_use.browser.local.require_debug_port_unless_attached', lambda name=None: None)


def _entries(tmp_path):
	return [json.loads(line) for line in (tmp_path / 'attach-status.log').read_text().splitlines()]


def test_local_chrome_attach_is_announced_and_recorded(tmp_path, monkeypatch, capsys):
	_local_chrome_daemon(tmp_path, monkeypatch, alive=True, ensure=lambda wait=None, name=None, env=None: None)
	harness_cloud.ensure_daemon(name='default')
	err = capsys.readouterr().err
	assert 'cli task' in err
	assert 'reusing the shared daemon' in err
	assert [e['status'] for e in _entries(tmp_path)] == ['pending', 'connected']


def test_local_chrome_cold_attach_and_failure_are_recorded(tmp_path, monkeypatch, capsys):
	_local_chrome_daemon(tmp_path, monkeypatch, alive=False, ensure=lambda wait=None, name=None, env=None: None)
	harness_cloud.ensure_daemon(name='default')
	assert 'requesting access to your personal Chrome' in capsys.readouterr().err
	assert [(e['status'], e['reused_daemon']) for e in _entries(tmp_path)] == [('pending', False), ('connected', False)]

	def declined(wait=None, name=None, env=None):
		raise RuntimeError('user declined')

	_local_chrome_daemon(tmp_path, monkeypatch, alive=False, ensure=declined)
	with pytest.raises(RuntimeError, match='declined'):
		harness_cloud.ensure_daemon(name='default')
	assert [e['status'] for e in _entries(tmp_path)] == ['pending', 'connected', 'pending', 'declined']


def _browser_chrome(tmp_path, monkeypatch, ensure):
	from browser_harness import admin

	from browser_use import Browser
	from browser_use.browser import browser as browser_mod

	calls = []
	monkeypatch.setattr(attach_status, 'status_path', lambda: tmp_path / 'attach-status.log')
	monkeypatch.setenv('BU_ATTACH_LABEL', 'browser task')
	monkeypatch.setenv('BU_NAME', 'work')
	monkeypatch.setattr(browser_mod, 'require_harness_dirs', lambda: None)
	monkeypatch.setattr(browser_mod, '_check_runtime_dir', lambda: None)
	monkeypatch.setattr(browser_mod, '_check_one_chrome', lambda: None)
	monkeypatch.setattr(admin, 'daemon_alive', lambda name=None: calls.append(('alive', name)) or False)
	monkeypatch.setattr(admin, 'ensure_daemon', ensure)
	monkeypatch.setattr(browser_mod._local, 'require_debug_port_unless_attached', lambda name=None: calls.append(('port', name)))
	return Browser('chrome'), calls


async def test_browser_chrome_attach_uses_the_named_daemon(tmp_path, monkeypatch, capsys):
	calls = []

	def ensure(wait=None, name=None, env=None):
		calls.append(('ensure', name))

	browser, alive_calls = _browser_chrome(tmp_path, monkeypatch, ensure)
	assert await browser._start() == {'BU_SHARED_DAEMON': '1'}
	assert alive_calls == [('alive', 'work'), ('port', 'work')]
	assert calls == [('ensure', 'work')]
	assert 'browser task' in capsys.readouterr().err
	entries = _entries(tmp_path)
	assert [(e['status'], e['daemon']) for e in entries] == [('pending', 'work'), ('connected', 'work')]


async def test_browser_chrome_cancelled_attach_is_recorded(tmp_path, monkeypatch):
	def ensure(wait=None, name=None, env=None):
		raise asyncio.CancelledError

	browser, _ = _browser_chrome(tmp_path, monkeypatch, ensure)
	with pytest.raises(asyncio.CancelledError):
		await browser._start()
	assert [e['status'] for e in _entries(tmp_path)] == ['pending', 'cancelled']


def test_env_owner_and_host_are_self_reported_not_verified(monkeypatch):
	monkeypatch.setenv('BH_OWNER', 'some-session')
	monkeypatch.setenv('CLAUDECODE', '1')
	who = attach_status.caller()
	assert who['session'] == 'some-session'
	assert who['verified'] is False
	assert 'Claude Code (self-reported host)' in attach_status._describe(who)
	assert 'session some-session (self-reported session)' in attach_status._describe(who)


def test_same_label_sessions_are_told_apart_by_pid_and_start():
	base = {'label': 'agent', 'reason': None, 'host': None, 'session': None, 'program': None, 'verified': False}
	first = attach_status._describe({**base, 'pid': 11, 'process_start': '100'})
	second = attach_status._describe({**base, 'pid': 22, 'process_start': '200'})
	assert first != second
	assert 'pid 11' in first and 'started 100' in first
	assert 'pid 22' in second and 'started 200' in second


def test_process_start_cache_is_keyed_by_pid(monkeypatch):
	reads = []
	monkeypatch.setattr(attach_status, '_process_start_cache', None)
	monkeypatch.setattr(attach_status, '_read_process_start', lambda: reads.append(1) or f'start-{len(reads)}')
	monkeypatch.setattr('os.getpid', lambda: 111)
	assert attach_status._process_start() == 'start-1'
	assert attach_status._process_start() == 'start-1'
	monkeypatch.setattr('os.getpid', lambda: 222)
	assert attach_status._process_start() == 'start-2'
	assert len(reads) == 2


def test_process_start_cache_is_thread_safe(monkeypatch):
	reads = []

	def read():
		reads.append(1)
		time.sleep(0.05)
		return 'start'

	monkeypatch.setattr(attach_status, '_process_start_cache', None)
	monkeypatch.setattr(attach_status, '_read_process_start', read)
	results = []
	threads = [threading.Thread(target=lambda: results.append(attach_status._process_start())) for _ in range(8)]
	for thread in threads:
		thread.start()
	for thread in threads:
		thread.join()
	assert results == ['start'] * 8
	assert len(reads) == 1


def test_process_start_is_reported_for_this_process():
	start = attach_status._process_start()
	assert start is None or start.replace('.', '').isdigit()


def test_harness_session_from_env_is_not_verified(monkeypatch):
	monkeypatch.delenv('BH_OWNER', raising=False)
	monkeypatch.setenv('CLAUDE_CODE_SESSION_ID', 'host-session')
	who = attach_status.caller()
	assert who['session'] == 'host-session'
	assert who['verified'] is False
	assert '(self-reported session)' in attach_status._describe(who)


def test_announce_never_raises_into_the_attach_flow(tmp_path, monkeypatch):
	monkeypatch.setattr(attach_status, 'status_path', lambda: tmp_path / 'attach-status.log')
	monkeypatch.setattr(attach_status, 'caller', lambda: (_ for _ in ()).throw(RuntimeError('boom')))
	who = attach_status.announce(target='personal Chrome', daemon='default', reused=False)
	assert who['verified'] is False


@pytest.mark.skipif(not hasattr(__import__('os'), 'fork'), reason='no fork on this platform')
def test_process_start_lock_does_not_stay_locked_after_fork():
	import os

	attach_status._process_start_lock.acquire()
	try:
		pid = os.fork()
	except BaseException:
		attach_status._process_start_lock.release()
		raise
	if pid == 0:
		try:
			attach_status._process_start()
		except BaseException:
			os._exit(1)
		os._exit(0)
	attach_status._process_start_lock.release()
	_, status = os.waitpid(pid, 0)
	assert os.waitstatus_to_exitcode(status) == 0
