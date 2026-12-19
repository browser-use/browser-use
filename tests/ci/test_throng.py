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
	assert run.await_args.args == (binary, '--repo', str(tmp_path.resolve()), '--mode', 'plan', '--json', '-p', '-')
	task = run.await_args.kwargs['data']
	assert b'cart missing' in task and b'judge rejected' in task and b'secret' not in task


@pytest.mark.parametrize('result', [history(success=False), history(status='timeout'), history(status='max_steps')])
async def test_incomplete_plan_is_never_forwarded(result, tmp_path, monkeypatch):
	run = AsyncMock(return_value=b'{"type":"result","exit_code":0,"outcome":{"stopped":"budget","text":"partial"}}')
	monkeypatch.setattr('browser_use.agent.throng._run', run)
	with pytest.raises(RuntimeError, match='complete regression plan'):
		await plan_regression(result, scenario='review', repo=tmp_path)
	assert run.await_count == 1 and run.await_args.args[0] == 'throng'
