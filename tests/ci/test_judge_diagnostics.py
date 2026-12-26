"""Judge diagnostics: the post-run judge's outcome, execution path, usage and cost on the result (#6641)."""

import json

import pytest
from conftest import script

import browser_use.agent.service as service
from browser_use import Agent, Browser
from browser_use.agent.judge import Judgement
from browser_use.agent.views import AgentHistoryList, JudgeDiagnostics

VERDICT = {
	'success': True,
	'failure_reason': None,
	'description': 'Opened the page and reported the price.',
	'prompt_injection_detected': False,
	'bot_block_or_captcha_detected': True,
	'gotchas': ['Open the home page before a product page, else a bot check shows.'],
}
FINISH = ('finish', {'success': True, 'result': 'done'})
ZERO = {'input': 0, 'output': 0, 'cache_read': 0, 'cache_write': 0, 'requests': 0}
JUDGED = {'input': 7, 'output': 3, 'cache_read': 0, 'cache_write': 0, 'requests': 1}

# conftest stubs Agent._judge in every module but test_judge: the real one, restored per test below.
_real_judge = service.Agent._judge


@pytest.fixture
def fake_browser(monkeypatch):
	async def start(self):
		return {}

	async def stop(self, downloads_dir=None):
		return []

	monkeypatch.setattr(Browser, 'start', start)
	monkeypatch.setattr(Browser, 'stop', stop)


@pytest.fixture
def real_judge(monkeypatch):
	"""conftest stubs Agent._judge outside test_judge.py: restore it so these runs are judged."""
	monkeypatch.setattr(service.Agent, '_judge', _real_judge)


def agent(model, tmp_path, **kwargs):
	return Agent('find the price', model, browser=Browser(local=True), workspace=tmp_path, **kwargs)


def made_result(usage=None, cost=1.0, steps=1):
	return AgentHistoryList(
		'completed', 'done', 'done', steps, 1.0, dict(ZERO if usage is None else usage), cost, None, None, [], True
	)


async def cached_ok(*args):
	return Judgement(**VERDICT), ['cached']


async def cached_rejected(*args):
	return None, ['cached']


async def separate_ok(*args):
	return Judgement(**VERDICT), ['separate']


async def separate_failed(*args):
	return None, ['separate']


async def no_messages(*args):
	return None, []


async def must_not_run(*args):
	raise AssertionError('must not be called')


def must_not_be_called(*args):
	raise AssertionError('must not be called')


async def test_cached_success_records_path_usage_and_cost(fake_browser, real_judge, tmp_path):
	"""The cached judge is one more turn of the run: its tokens are the diagnostics, the totals stay inclusive."""
	model, seen = script(FINISH, json.dumps(VERDICT))
	r = await agent(model, tmp_path).run()
	assert r.judgement == Judgement(**VERDICT)
	assert (len(seen), r.usage['requests']) == (2, 2)
	d = r.judge_diagnostics
	assert (d.outcome, d.path) == ('succeeded', 'cached')
	assert d.usage['requests'] == 1 and d.usage['input'] > 0 and d.usage['output'] > 0
	assert r.usage['requests'] - d.usage['requests'] == 1  # the totals minus the judge leave the run itself
	assert r.usage['input'] - d.usage['input'] > 0
	assert d.cost_usd is None and r.cost_usd is None  # a scripted model has no known price: unknown, not zero


async def test_cached_rejection_falls_back_to_a_separate_judge(fake_browser, real_judge, tmp_path):
	"""A cached turn that does not answer the schema falls back to judge_run, and the path says so."""
	model, seen = script(FINISH, 'not a judgement', ('final_result', VERDICT))
	r = await agent(model, tmp_path).run()
	assert r.judgement == Judgement(**VERDICT)
	assert (len(seen), r.usage['requests']) == (3, 3)
	d = r.judge_diagnostics
	assert (d.outcome, d.path) == ('succeeded', 'cached_then_separate')
	assert d.usage['requests'] == 2 and d.usage['input'] > 0 and d.usage['output'] > 0
	assert r.usage['requests'] - d.usage['requests'] == 1  # both judge attempts are in the diagnostics, not the run


async def test_both_judges_failing_still_counts_the_judge_and_records_failed(fake_browser, real_judge, tmp_path):
	"""Both attempts fail: the run stands, their tokens are still counted, and the outcome is failed, not skipped."""
	model, seen = script(FINISH, '{"success": "maybe"}', ('final_result', {'success': 'maybe'}))
	r = await agent(model, tmp_path).run()
	assert (r.status, r.text, r.judgement, len(seen), r.usage['requests']) == ('completed', 'done', None, 3, 3)
	d = r.judge_diagnostics
	assert (d.outcome, d.path) == ('failed', 'cached_then_separate')
	assert d.usage['requests'] == 2 and d.usage['input'] > 0
	assert r.usage['requests'] - d.usage['requests'] == 1


async def test_judge_false_records_disabled(fake_browser, real_judge, tmp_path):
	"""judge=False sends no judge request: the outcome is disabled, distinct from a failed judge."""
	model, seen = script(FINISH)
	r = await agent(model, tmp_path, judge=False).run()
	assert (len(seen), r.judgement, r.usage['requests']) == (1, None, 1)
	assert r.judge_diagnostics == JudgeDiagnostics('disabled', None, ZERO, None)


def test_a_result_without_diagnostics_defaults_to_none():
	"""Old behaviour is untouched: a result built without diagnostics has none."""
	assert made_result().judge_diagnostics is None


async def test_cached_success_with_a_known_cost(monkeypatch, tmp_path):
	"""The judge's own usage and cost, and the run's totals with them added — the existing behaviour, plus diagnostics."""
	a = agent(script()[0], tmp_path)
	a._build()
	a._judge_prefix = (['history'], object())
	monkeypatch.setattr(service, 'judge_cached', cached_ok)
	monkeypatch.setattr(service, 'judge_run', must_not_run)
	monkeypatch.setattr(service, 'usage_and_cost', lambda messages, ref: (JUDGED, 0.25))
	result = made_result({'input': 100, 'output': 10, 'cache_read': 0, 'cache_write': 0, 'requests': 1})
	await _real_judge(a, result)
	assert result.cost_usd == 1.25
	assert dict(result.usage) == {'input': 107, 'output': 13, 'cache_read': 0, 'cache_write': 0, 'requests': 2}
	assert result.judge_diagnostics == JudgeDiagnostics('succeeded', 'cached', JUDGED, 0.25)


async def test_separate_judge_when_there_is_no_cached_prefix(monkeypatch, tmp_path):
	"""No run prefix: the cached judge is never tried and the path is separate."""
	a = agent(script()[0], tmp_path)
	a._build()
	monkeypatch.setattr(service, 'judge_cached', must_not_run)
	monkeypatch.setattr(service, 'judge_run', separate_ok)
	monkeypatch.setattr(service, 'usage_and_cost', lambda messages, ref: (JUDGED, 0.25))
	result = made_result()
	await _real_judge(a, result)
	assert result.judgement is not None
	assert result.judge_diagnostics == JudgeDiagnostics('succeeded', 'separate', JUDGED, 0.25)


async def test_both_failures_with_messages_still_add_their_usage(monkeypatch, tmp_path):
	"""A failed judge's tokens are still counted in the totals, and its diagnostics still record them."""
	a = agent(script()[0], tmp_path)
	a._build()
	a._judge_prefix = (['history'], object())
	monkeypatch.setattr(service, 'judge_cached', cached_rejected)
	monkeypatch.setattr(service, 'judge_run', separate_failed)
	monkeypatch.setattr(service, 'usage_and_cost', lambda messages, ref: (JUDGED, 0.1))
	result = made_result()
	await _real_judge(a, result)
	assert result.judgement is None
	assert dict(result.usage) == JUDGED and result.cost_usd == 1.1
	assert result.judge_diagnostics == JudgeDiagnostics('failed', 'cached_then_separate', JUDGED, 0.1)


async def test_both_failures_with_no_messages_add_nothing(monkeypatch, tmp_path):
	"""Both attempts fail before sending anything: no usage record to price, so the cost stays unknown."""
	a = agent(script()[0], tmp_path)
	a._build()
	a._judge_prefix = (['history'], object())
	monkeypatch.setattr(service, 'judge_cached', no_messages)
	monkeypatch.setattr(service, 'judge_run', no_messages)
	monkeypatch.setattr(service, 'usage_and_cost', must_not_be_called)
	result = made_result()
	await _real_judge(a, result)
	assert (result.judgement, dict(result.usage), result.cost_usd) == (None, ZERO, 1.0)
	assert result.judge_diagnostics == JudgeDiagnostics('failed', 'cached_then_separate', ZERO, None)


async def test_unknown_judge_cost_stays_unknown(monkeypatch, tmp_path):
	"""A judge with no known price: the diagnostics cost is None and the run total turns None, as before."""
	a = agent(script()[0], tmp_path)
	a._build()
	a._judge_prefix = (['history'], object())
	monkeypatch.setattr(service, 'judge_cached', cached_ok)
	monkeypatch.setattr(service, 'judge_run', must_not_run)
	monkeypatch.setattr(service, 'usage_and_cost', lambda messages, ref: (JUDGED, None))
	result = made_result()
	await _real_judge(a, result)
	assert dict(result.usage) == JUDGED and result.cost_usd is None
	assert result.judge_diagnostics == JudgeDiagnostics('succeeded', 'cached', JUDGED, None)


async def test_known_zero_judge_cost_is_not_unknown(monkeypatch, tmp_path):
	"""A judge priced at zero: the diagnostics cost is 0.0, distinct from an unknown cost."""
	a = agent(script()[0], tmp_path)
	a._build()
	a._judge_prefix = (['history'], object())
	monkeypatch.setattr(service, 'judge_cached', cached_ok)
	monkeypatch.setattr(service, 'judge_run', must_not_run)
	monkeypatch.setattr(service, 'usage_and_cost', lambda messages, ref: (JUDGED, 0.0))
	result = made_result()
	await _real_judge(a, result)
	assert result.cost_usd == 1.0
	assert result.judge_diagnostics == JudgeDiagnostics('succeeded', 'cached', JUDGED, 0.0)
	assert result.judge_diagnostics.cost_usd is not None


async def test_judge_disabled_and_no_steps_record_their_outcome(monkeypatch, tmp_path):
	"""Disabled and skipped are different outcomes, and neither adds usage or cost to the run."""
	a = agent(script()[0], tmp_path, judge=False)
	a._build()
	monkeypatch.setattr(service, 'usage_and_cost', must_not_be_called)
	result = made_result()
	await _real_judge(a, result)
	assert (dict(result.usage), result.cost_usd) == (ZERO, 1.0)
	assert result.judge_diagnostics == JudgeDiagnostics('disabled', None, ZERO, None)

	b = agent(script()[0], tmp_path)
	b._build()
	monkeypatch.setattr(service, 'judge_cached', must_not_run)
	monkeypatch.setattr(service, 'judge_run', must_not_run)
	result = made_result(steps=0)
	await _real_judge(b, result)
	assert (dict(result.usage), result.cost_usd) == (ZERO, 1.0)
	assert result.judge_diagnostics == JudgeDiagnostics('skipped', None, ZERO, None)

	await _real_judge(b, None)  # a run that failed before returning a result: nothing to record


async def test_diagnostics_are_independent_across_runs(monkeypatch, tmp_path):
	"""Per-run values on the result: a second run never overwrites the first result's diagnostics."""
	a = agent(script()[0], tmp_path)
	a._build()
	a._judge_prefix = (['history'], object())
	monkeypatch.setattr(service, 'judge_cached', cached_ok)
	monkeypatch.setattr(service, 'judge_run', must_not_run)
	monkeypatch.setattr(service, 'usage_and_cost', lambda messages, ref: (JUDGED, 0.25))
	first = made_result()
	await _real_judge(a, first)
	assert first.judge_diagnostics == JudgeDiagnostics('succeeded', 'cached', JUDGED, 0.25)

	a.judge = False
	second = made_result()
	await _real_judge(a, second)
	assert second.judge_diagnostics == JudgeDiagnostics('disabled', None, ZERO, None)
	assert first.judge_diagnostics == JudgeDiagnostics('succeeded', 'cached', JUDGED, 0.25)
	assert first.judgement is not None and second.judgement is None
