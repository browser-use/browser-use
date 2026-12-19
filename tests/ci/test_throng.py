import asyncio
import os
from unittest.mock import AsyncMock

import pytest

from browser_use.agent.judge import Judgement
from browser_use.agent.throng import plan_regression
from browser_use.agent.views import AgentHistoryList


def history(status='completed', success=None):
	return AgentHistoryList(status, 'secret', 'secret', 5, 12, {}, None, 'secret', 'secret', [], success)


def rejected(**flags):
	return Judgement(
		success=False,
		description='secret',
		failure_reason='secret',
		prompt_injection_detected=flags.get('injection', False),
		bot_block_or_captcha_detected=flags.get('bot', False),
	)


async def test_no_download_on_success_unknown_or_unsafe_page(tmp_path, monkeypatch):
	run = AsyncMock()
	monkeypatch.setattr('browser_use.agent.throng._run', run)
	for result in (history(success=True), history(), history(status='error', success=False)):
		assert await plan_regression(result, scenario='review', repo=tmp_path, install=True) is None
	for judge in (rejected(injection=True), rejected(bot=True)):
		result = history(success=False)
		result.judgement = judge
		assert await plan_regression(result, scenario='review', repo=tmp_path, install=True) is None
	run.assert_not_awaited()


async def test_failed_judgement_overrides_agent_success_without_forwarding_page_content(tmp_path, monkeypatch):
	binary = str(tmp_path / 'throng')
	run = AsyncMock(
		side_effect=[
			b'',
			binary.encode(),
			b'{"type":"progress"}\n{"type":"result","exit_code":0,"outcome":{"text":"Check the cart."}}\n',
		]
	)
	monkeypatch.setattr('browser_use.agent.throng._run', run)
	result = history(success=True)
	result.judgement = rejected()
	answer = await plan_regression(result, scenario='--yes\ncart missing', repo=tmp_path, install=True)
	assert answer == 'Check the cart.'
	assert run.await_args_list[0].args == ('mise', '--no-config', 'install', 'aqua:Mattbusel/throng@0.5.20')
	assert run.await_args is not None
	assert run.await_args.args == (binary, '--repo', str(tmp_path.resolve()), '--mode', 'plan', '--json', '-p', '-')
	task = run.await_args.kwargs['data']
	assert b'cart missing' in task and b'judge rejected' in task and b'secret' not in task


@pytest.mark.parametrize('result', [history(success=False), history(status='timeout'), history(status='max_steps')])
async def test_incomplete_plan_is_never_forwarded(result, tmp_path, monkeypatch):
	run = AsyncMock(return_value=b'{"type":"result","exit_code":0,"outcome":{"stopped":"budget","text":"partial"}}')
	monkeypatch.setattr('browser_use.agent.throng._run', run)
	with pytest.raises(RuntimeError, match='complete regression plan'):
		await plan_regression(result, scenario='review', repo=tmp_path)
	assert run.await_count == 1 and run.await_args is not None and run.await_args.args[0] == 'throng'


async def test_throng_cancellation_stops_descendants(tmp_path):
	import sys

	if sys.platform == 'win32':
		pytest.skip('POSIX process groups')
	import fcntl

	from browser_use.agent.throng import _run

	# The child inherits stdout and holds the lock after its parent exits.
	lock = tmp_path / 'lock'
	child = (
		"import fcntl, sys, time; f = open(sys.argv[1], 'w'); "
		"fcntl.flock(f, fcntl.LOCK_EX); f.write('ready'); f.flush(); time.sleep(15)"
	)
	command = [
		sys.executable,
		'-c',
		'import subprocess, sys; subprocess.Popen(sys.argv[1:])',
		sys.executable,
		'-c',
		child,
		str(lock),
	]
	async with asyncio.timeout(5):
		async with asyncio.TaskGroup() as group:
			task = group.create_task(_run(*command))
			while not lock.exists() or not lock.read_text():  # noqa: ASYNC110 - file written by a separate process
				await asyncio.sleep(0.01)
			task.cancel()
		with lock.open() as stream:
			while True:
				try:
					fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
					break
				except BlockingIOError:
					await asyncio.sleep(0.01)


@pytest.mark.skipif(os.name != 'nt', reason='Windows job objects')
async def test_throng_cancellation_stops_windows_descendant_after_parent_exits(tmp_path):
	import sys

	from browser_use.agent.throng import _run

	# An inherited stdout handle can outlive the CLI. Windows prevents deletion
	# of this file until the child closes its handle or exits.
	lock = tmp_path / 'lock'
	child = "import sys, time; f = open(sys.argv[1], 'w'); f.write('ready'); f.flush(); time.sleep(5)"
	task = asyncio.create_task(
		_run(
			sys.executable,
			'-c',
			'import subprocess, sys; subprocess.Popen(sys.argv[1:])',
			sys.executable,
			'-c',
			child,
			str(lock),
		)
	)
	try:
		async with asyncio.timeout(4):
			while not lock.exists() or not lock.read_text():  # noqa: ASYNC110 - wait for the child to hold the file
				await asyncio.sleep(0.01)
	finally:
		task.cancel()
		with pytest.raises(asyncio.CancelledError):
			await task
	async with asyncio.timeout(1):
		while True:
			try:
				lock.unlink()
				break
			except PermissionError:
				await asyncio.sleep(0.01)
