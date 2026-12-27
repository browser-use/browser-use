"""Exercise the real SDK retry loop against an offline HTTP transport."""

import asyncio
import json

import anyio
import httpx2
import pytest
from openai import DEFAULT_MAX_RETRIES, AsyncOpenAI
from pydantic_ai.models.openrouter import OpenRouterModel
from pydantic_ai.models.wrapper import WrapperModel
from pydantic_ai.providers.openrouter import OpenRouterProvider
from test_compaction import FakeRepl
from test_llm import tool_call

from browser_use.agent.loop import Session, build_agent, run


@pytest.fixture
def waits(monkeypatch):
	delays = []

	async def sleep(seconds):
		delays.append(seconds)

	monkeypatch.setattr(anyio, 'sleep', sleep)  # SDK
	monkeypatch.setattr(asyncio, 'sleep', sleep)  # agent
	return delays


async def exercise(
	tmp_path,
	failures,
	*,
	headers=None,
	code=429,
	message_text='busy',
	metadata=None,
	settings=None,
	timeout=1700,
	turns=1,
	client_retries=DEFAULT_MAX_RETRIES,
	last_errors=None,
	secrets=None,
	wrapped=False,
	summaries=None,
):
	calls = []
	session = Session(repl=FakeRepl(tmp_path, secrets), timeout_s=timeout)
	actions = []

	async def after_tool(name, args, output):
		actions.append(args['code'])

	session.after_tool = after_tool

	errors = [[429] * failures for _ in range(turns)]
	if last_errors is not None:
		errors[-1] = last_errors
	replies = iter((turn, status) for turn, burst in enumerate(errors) for status in [*burst, 200])

	def handler(request):
		body = json.loads(request.content)
		if summaries is not None and not body.get('tools'):
			summaries.append(body['messages'])
			return httpx2.Response(429, json={'error': {'code': 429, 'message': 'busy'}})
		calls.append(body['messages'])
		turn, status = next(replies)
		if status == 'nested':
			return httpx2.Response(429, json=[{'error': {'code': code, 'message': 'busy'}}])
		if status == 'embedded':
			return httpx2.Response(200, json={'error': {'code': 429, 'message': 'busy'}})
		if status != 200:
			return httpx2.Response(
				status,
				headers=headers,
				json={'error': {'message': message_text, 'metadata': metadata or {}, 'code': code if status == 429 else status}},
			)
		message = (
			tool_call('python', {'code': str(turn)})
			if turn + 1 < turns
			else tool_call('finish', {'result': 'ok', 'success': True})
		)
		return httpx2.Response(
			200,
			json={
				'id': 'c1',
				'object': 'chat.completion',
				'created': 0,
				'model': 'test',
				'provider': 'test',
				'choices': [{'index': 0, 'finish_reason': 'tool_calls', 'message': message}],
				'usage': {'prompt_tokens': 10, 'completion_tokens': 2, 'total_tokens': 12},
			},
		)

	async with httpx2.AsyncClient(transport=httpx2.MockTransport(handler)) as http:
		client = AsyncOpenAI(api_key='x', base_url='https://example.invalid/v1', http_client=http, max_retries=client_retries)
		model = OpenRouterModel('openai/test', provider=OpenRouterProvider(openai_client=client))
		hooks = list(http.event_hooks['request'])
		agent = build_agent(
			WrapperModel(model) if wrapped else model,
			model_settings=settings,
			max_context_chars=9000 if summaries is not None else None,
		)
		result = await run(agent, 'task', session, 'test')
		assert hooks == http.event_hooks['request']
	return result, calls, actions


@pytest.mark.parametrize('failures, expected_calls, status', [(3, 4, 'completed'), (10, 11, 'completed'), (11, 11, 'error')])
async def test_rate_limit_after_sdk_exhaustion(tmp_path, waits, failures, expected_calls, status):
	result, calls, _ = await exercise(tmp_path, failures)
	assert (result.status, len(calls)) == (status, expected_calls), result.error
	assert all(c == calls[0] for c in calls)
	assert len(waits) == expected_calls - 1 and all(0 < d <= 30 for d in waits)
	if status == 'error':
		assert result.error and 'ModelRateLimitError' in result.error


@pytest.mark.parametrize(
	'headers, seconds', [({'Retry-After': '4'}, 4), ({'retry-after-ms': '20'}, 0.02), ({'Retry-After': '2.5'}, 2.5)]
)
async def test_rate_limit_resets_without_replaying_tools(tmp_path, waits, headers, seconds):
	result, calls, actions = await exercise(tmp_path, 10, headers=headers, turns=2)
	assert result.status == 'completed', result.error
	assert actions == ['0']
	assert len(calls) == 22 and waits == [seconds] * 20
	assert calls == [calls[0]] * 11 + [calls[11]] * 11
	assert len(calls[11]) > len(calls[0])


@pytest.mark.parametrize(
	'options, attempts',
	[
		({'headers': {'x-should-retry': 'false'}}, 1),
		({'settings': {'max_retries': 0}}, 1),
		({'headers': {'Retry-After': '180'}}, 1),
		({'headers': {'retry-after-ms': '1e400'}}, 1),
		({'headers': {'Retry-After': '10'}, 'timeout': 20}, 3),
		({'code': 'insufficient_quota'}, 3),
		({'code': 'insufficient_quota', 'last_errors': ['nested'] * 11}, 3),
		({'code': 'billing_hard_limit_reached', 'last_errors': ['nested'] * 11}, 3),
		({'metadata': {'raw': json.dumps({'error': {'code': 'insufficient_quota'}})}}, 3),
		({'message_text': 'You exceeded your current quota, please check your plan and billing details.'}, 3),
		({'message_text': 'Rate limit reached for test on requests per day (RPD)'}, 3),
		({'message_text': 'Request too large for test on tokens per min (TPM)'}, 3),
		({'code': 'billing_hard_limit_reached'}, 3),
	],
)
async def test_no_extra_attempts(tmp_path, waits, options, attempts):
	result, calls, _ = await exercise(tmp_path, 11, **options)
	assert (result.status, len(calls), len(waits)) == ('error', attempts, attempts - 1), result.error


@pytest.mark.parametrize(
	'raw, failures, expected_status, attempts',
	[
		(json.dumps({'error': {'message': 'Rate limit reached for test on requests per day (RPD)'}}), 11, 'error', 3),
		(json.dumps({'error': {'message': 'Rate limit reached for test on tokens per day (TPD)'}}), 11, 'error', 3),
		(json.dumps({'error': {'message': 'Rate limit reached for test on requests per minute (RPM)'}}), 3, 'completed', 4),
		(json.dumps({'message': 'Request too large for test on tokens per min (TPM)'}), 11, 'error', 3),
		(json.dumps({'error': {'message': 'busy', 'details': 'requests per day'}}), 3, 'completed', 4),
		('not JSON', 3, 'completed', 4),
	],
)
async def test_openrouter_forwarded_rate_limit_message(tmp_path, waits, raw, failures, expected_status, attempts):
	result, calls, _ = await exercise(tmp_path, failures, metadata={'raw': raw}, message_text='Provider returned error')
	assert (result.status, len(calls), len(waits)) == (expected_status, attempts, attempts - 1), result.error


@pytest.mark.parametrize('settings, client_retries', [({'max_retries': 15}, 2), (None, 15)])
async def test_sdk_cannot_exceed_inference_budget(tmp_path, waits, settings, client_retries):
	result, calls, _ = await exercise(tmp_path, 11, settings=settings, client_retries=client_retries)
	assert (result.status, len(calls), len(waits)) == ('error', 11, 10), result.error


@pytest.mark.parametrize(
	'statuses, status, attempts',
	[
		(['embedded'] * 10, 'completed', 11),
		([429, 429] + ['embedded'] * 9, 'error', 11),
		([429] * 3 + [408], 'completed', 5),
		([429] * 3 + [409], 'completed', 5),
		([429] * 3 + [503], 'completed', 5),
		([429] * 3 + [502, 429], 'completed', 6),
		([429] * 3 + [503, 502], 'error', 5),
		([429] * 10 + [503], 'error', 11),
		([429] * 9 + [503, 429], 'error', 11),
		([429] * 3 + [400], 'error', 4),
	],
)
async def test_mixed_failure_after_rate_limit(tmp_path, waits, statuses, status, attempts):
	result, calls, actions = await exercise(tmp_path, 0, last_errors=statuses, turns=2)
	assert actions == ['0']
	assert (result.status, len(calls) - 1) == (status, attempts), result.error


async def test_retry_error_in_result_is_redacted(tmp_path, waits):
	result, _, _ = await exercise(tmp_path, 3, secrets={'test': 'test-private-marker'}, code='test-private-marker')
	assert result.status == 'completed'
	errors = [a.error for m in result.messages for a in getattr(m, 'failed_attempts', None) or []]
	assert errors and all('test-private-marker' not in (e or '') for e in errors)


@pytest.mark.parametrize('status', [429, 503])
async def test_transport_retries_are_not_multiplied(tmp_path, waits, status):
	tenacity = pytest.importorskip('tenacity')
	retries = pytest.importorskip('pydantic_ai.retries')
	calls = []

	def handler(request):
		calls.append(request)
		return httpx2.Response(status, json={'error': {'code': status, 'message': 'busy'}})

	transport = retries.AsyncHTTPX2TenacityTransport(
		retries.RetryConfig(stop=tenacity.stop_after_attempt(5), reraise=True),
		wrapped=httpx2.MockTransport(handler),
		validate_response=lambda r: r.raise_for_status(),
	)
	async with httpx2.AsyncClient(transport=transport) as http:
		client = AsyncOpenAI(api_key='x', base_url='https://example.invalid/v1', http_client=http)
		model = OpenRouterModel('openai/test', provider=OpenRouterProvider(openai_client=client))
		result = await run(build_agent(model), 'task', Session(repl=FakeRepl(tmp_path)), 'test')
	assert result.status == 'error' and len(calls) == 5


async def test_recovered_rate_limits_do_not_hide_terminal_error(tmp_path, waits):
	from browser_use.telemetry.recorder import RunRecorder

	rec = RunRecorder()
	for _ in range(32):
		rec.attempt_start()
		rec.attempt_failed(TimeoutError())
	rec.attempt_start()
	rec.attempt_failed(ValueError())
	assert len(rec.model_fails) == 30 and rec.model_fails[-1][2] is ValueError


async def test_compaction_is_not_repeated_during_a_429_burst(tmp_path, waits):
	summaries = []
	result, calls, actions = await exercise(tmp_path, 0, turns=4, last_errors=[429] * 10, summaries=summaries)
	assert result.status == 'completed', result.error
	assert actions == ['0', '1', '2']
	assert len(calls) == 3 + 11
	assert len(summaries) == 3  # one independent SDK round


async def test_wrapped_client_has_the_same_budget(tmp_path, waits):
	result, calls, _ = await exercise(tmp_path, 10, wrapped=True)
	assert (result.status, len(calls)) == ('completed', 11)
