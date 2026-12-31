"""The judge: one request to the agent's own model after each run (Agent(judge=False) turns it off)."""

import json

import pytest
from conftest import script
from pydantic import ValidationError

import browser_use.agent.service as service
from browser_use import Agent, Browser
from browser_use.agent.judge import JUDGE_PROMPT, Judgement
from browser_use.agent.views import AgentHistoryList

VERDICT = {
	'success': True,
	'failure_reason': None,
	'description': 'Opened the page and reported the price.',
	'prompt_injection_detected': False,
	'bot_block_or_captcha_detected': True,
	'gotchas': ['Open the home page before a product page, else a bot check shows.'],
}
FINISH = ('finish', {'success': True, 'result': 'done'})


@pytest.fixture
def fake_browser(monkeypatch):
	async def start(self):
		return {}

	async def stop(self, downloads_dir=None):
		return []

	monkeypatch.setattr(Browser, 'start', start)
	monkeypatch.setattr(Browser, 'stop', stop)


@pytest.fixture
def sent(monkeypatch):
	"""The properties each agent_event would send, built as the telemetry thread builds them."""
	import browser_use.telemetry.service as telemetry

	events = []

	class FakeTelemetry:
		enabled = True

		def run_started(self, run_id, props, progress):
			pass

		def capture_run(self, job):
			events.append(job.build(200, 50))

	monkeypatch.setattr(telemetry, 'telemetry', FakeTelemetry)
	return events


def agent(model, tmp_path, **kwargs):
	return Agent('find the price', model, browser=Browser(local=True), workspace=tmp_path, **kwargs)


async def test_each_run_is_judged_once_by_the_agents_own_model(fake_browser, tmp_path):
	"""One more turn of the run: its messages and instructions go first, so the provider reads them from its cache."""
	model, seen = script(FINISH, json.dumps(VERDICT))
	r = await agent(model, tmp_path).run()
	assert len(seen) == 2  # the run's one request and the judge's
	assert r.judgement == Judgement(**VERDICT)
	assert r.usage['requests'] == 2
	run_request, judge_request = seen[0][-1], seen[1][-1]
	assert seen[1][: len(seen[0]) - 1] == seen[0][:-1] and judge_request.instructions == run_request.instructions
	assert JUDGE_PROMPT in judge_request.parts[-1].content[0]
	assert '<task>\nfind the price\n</task>' in judge_request.parts[-1].content[0]


@pytest.mark.parametrize('off', [{'judge': False}, {'use_judge': False}])
async def test_judge_false_sends_no_judge_request(off, fake_browser, tmp_path):
	model, seen = script(FINISH)
	r = await agent(model, tmp_path, **off).run()
	assert (len(seen), r.judgement, r.usage['requests']) == (1, None, 1)


async def test_a_failed_judge_leaves_the_run_as_it_was_and_is_still_counted(fake_browser, tmp_path):
	"""A judge answer that does not fit the schema is not retried (one judge request); its tokens are still counted."""
	model, seen = script(FINISH, '{"success": "maybe"}', ('final_result', {'success': 'maybe'}))
	r = await agent(model, tmp_path).run()
	assert (r.status, r.text, r.judgement, len(seen), r.usage['requests']) == ('completed', 'done', None, 3, 3)


async def test_the_judge_request_is_bounded(fake_browser, tmp_path):
	from browser_use.agent.judge import MAX_PART_CHARS, MAX_TASK_CHARS, MAX_TRACE_CHARS

	model, seen = script(FINISH, json.dumps(VERDICT))
	huge = 'word ' * 200_000
	await Agent(huge, model, browser=Browser(local=True), workspace=tmp_path, judge_context=huge).run()
	assert len(str(seen[1][-1].parts[-1].content)) < MAX_TRACE_CHARS + 2 * MAX_TASK_CHARS + 2 * MAX_PART_CHARS + 1000


def test_trace_preserves_the_tail_of_nested_tool_results_but_not_arguments():
	from pydantic_ai.messages import ModelRequest, ModelResponse, ToolCallPart, ToolReturnPart

	from browser_use.agent.judge import MAX_PART_CHARS, trace

	text = 'Saved' + 'x' * MAX_PART_CHARS + 'Reloaded: Before'
	payload = {'rows': [{'text': text}]}
	call = ToolCallPart('save', payload)
	response = ToolReturnPart('save', payload, tool_call_id=call.tool_call_id)
	lines = trace([ModelResponse(parts=[call]), ModelRequest(parts=[response])]).splitlines()
	args, result = (json.loads(line)['parts'][0] for line in lines)
	assert 'Reloaded:' not in args['args']['rows'][0]['text']
	output = result['content']['rows'][0]['text']
	assert output.startswith('Saved') and output.endswith('Reloaded: Before')
	assert len(output) <= MAX_PART_CHARS


@pytest.mark.parametrize('nested', [False, True])
def test_tool_arguments_that_look_like_return_parts_keep_the_argument_cut(nested):
	from pydantic_ai.messages import ModelResponse, ToolCallPart

	from browser_use.agent.judge import MAX_PART_CHARS, trace

	text = 'x' * MAX_PART_CHARS + 'end of argument'
	record = {'part_kind': 'tool-return', 'content': text}
	args = {'rows': [record]} if nested else record
	message = ModelResponse(parts=[ToolCallPart('save', args)])
	cut = json.loads(trace([message]))['parts'][0]['args']
	assert (cut['rows'][0] if nested else cut)['content'] == f'{text[:MAX_PART_CHARS]}... [{len(text)} chars]'


async def test_a_responses_model_is_judged_streamed_at_low_effort(monkeypatch):
	"""A gateway bu-* alias has no effort in the loop's settings (its own applies): the judge asks for low."""
	from types import SimpleNamespace

	from pydantic_ai.models.openai import OpenAIResponsesModel
	from pydantic_ai.providers.openai import OpenAIProvider

	import browser_use.agent.judge as judge
	from browser_use.agent.judge import judge_run
	from browser_use.agent.loop import StreamedRequest

	built = {}

	class Recorded:
		def __init__(self, model, **kwargs):
			built.update(kwargs, model=model)

		async def run(self, text):
			raise RuntimeError('no provider in tests')

	monkeypatch.setattr(judge, 'Agent', Recorded)
	model = OpenAIResponsesModel('gpt-6-luna', provider=OpenAIProvider(api_key='k'))
	loop_agent = SimpleNamespace(model=model, model_settings={'openai_store': False, 'tool_choice': 'required'})
	result = AgentHistoryList('completed', 'done', 'done', 1, 1.0, {}, None, None, None, [], True)
	assert await judge_run(loop_agent, 't', result, None, {}) == (None, [])
	assert isinstance(built['model'], StreamedRequest)
	assert built['model_settings'] == {'openai_store': False, 'openai_reasoning_effort': 'low'}
	assert built['retries'] == {'output': 0}


def test_the_schema_rejects_an_incomplete_judgement():
	with pytest.raises(ValidationError):
		Judgement.model_validate({'success': True})
	assert Judgement.model_validate({**VERDICT, 'gotchas': []}).gotchas == []


async def test_the_judges_tokens_and_cost_are_added_to_the_run(monkeypatch, tmp_path):
	model, seen = script(('final_result', VERDICT))
	a = agent(model, tmp_path)
	a._build()
	usage = {'input': 100, 'output': 10, 'cache_read': 0, 'cache_write': 0, 'requests': 1}
	result = AgentHistoryList('completed', 'done', 'done', 1, 1.0, usage, 1.0, None, None, [], True)
	judged = {'input': 7, 'output': 3, 'cache_read': 0, 'cache_write': 0, 'requests': 1}
	monkeypatch.setattr(service, 'usage_and_cost', lambda messages, ref: (judged, 0.25))
	await a._judge(result)
	assert result.cost_usd == 1.25
	assert dict(result.usage) == {'input': 107, 'output': 13, 'cache_read': 0, 'cache_write': 0, 'requests': 2}
	for run_cost, judge_cost in ((None, 0.25), (1.0, None)):  # an unknown cost stays unknown
		model, seen = script(('final_result', VERDICT))
		b = agent(model, tmp_path)
		b._build()
		result.cost_usd, result.judgement = run_cost, None
		monkeypatch.setattr(service, 'usage_and_cost', lambda messages, ref, c=judge_cost: (judged, c))
		await b._judge(result)
		assert (len(seen), result.judgement is not None, result.cost_usd) == (1, True, None)


def test_more_than_five_gotchas_keep_the_first_five():
	assert Judgement.model_validate({**VERDICT, 'gotchas': [str(i) for i in range(8)]}).gotchas == list('01234')


def test_0x_judge_class_names_point_to_result_judgement():
	import browser_use.agent.judge as judge

	with pytest.raises(AttributeError, match=r'result\.judgement'):
		judge.JudgementResult


def test_the_prompt_forbids_personal_data_and_secrets():
	for words in ('emails', 'personal', 'credentials', 'secrets', 'URLs are fine'):
		assert words in JUDGE_PROMPT


async def test_secrets_never_reach_the_judge_or_its_answer(fake_browser, tmp_path):
	secret = 'hunter2-Zq9x'
	leaky = {**VERDICT, 'gotchas': [f'The password {secret} works']}
	model, seen = script(FINISH, json.dumps(leaky))
	r = await Agent(
		f'log in with {secret}', model, browser=Browser(local=True), workspace=tmp_path, sensitive_data={'pw': secret}
	).run()
	assert secret not in str(seen[1])
	assert r.judgement and r.judgement.gotchas == ['The password <secret:pw> works']


async def test_the_whole_judgement_is_sent_scrubbed_when_telemetry_is_on(sent, fake_browser, tmp_path):
	leaky = {**VERDICT, 'gotchas': ['Write to jane.doe@example.com for access', 'Wait 2 s after search']}
	leaky['description'] = 'It found that the price is 10 on the page.'  # judge_context, never sent
	model, _ = script(FINISH, json.dumps(leaky))
	await agent(model, tmp_path, judge_context='the price is 10').run()
	(event,) = sent
	assert (event['judge'], event['judge_context']) == (True, True)
	judgement = event['judgement']
	assert judgement['gotchas'] == ['Write to <email> for access', 'Wait 2 s after search']
	assert {k: judgement[k] for k in ('success', 'bot_block_or_captcha_detected')} == {
		'success': True,
		'bot_block_or_captcha_detected': True,
	}
	assert 'cost_usd' in judgement
	assert 'the price is 10' not in str(event)


async def test_with_telemetry_off_nothing_is_sent(sent, fake_browser, tmp_path, monkeypatch):
	import browser_use.telemetry.service as telemetry

	monkeypatch.setattr(telemetry.telemetry, 'enabled', False)
	model, _ = script(FINISH, json.dumps(VERDICT))
	r = await agent(model, tmp_path).run()
	assert r.judgement and sent == []


def test_0x_ground_truth_is_the_judge_context(tmp_path):
	assert agent(script()[0], tmp_path, ground_truth='the price is 10').judge_context == 'the price is 10'
	with pytest.raises(TypeError, match='judge must be True or False'):
		agent(script()[0], tmp_path, judge='yes')


def test_the_judge_gets_the_last_distinct_screenshots_and_the_final_page():
	from pydantic_ai import BinaryContent
	from pydantic_ai.messages import ModelRequest, ToolReturnPart

	from browser_use.agent.judge import MAX_SCREENSHOTS, screenshots

	def shot(n):
		return BinaryContent(bytes([n]) * 8, media_type='image/jpeg')

	def cell(*images):
		return ModelRequest(parts=[ToolReturnPart('python', ['out', *images], tool_call_id='c')])

	messages = [cell(shot(1)), cell(shot(2), shot(3)), cell(shot(3)), cell(shot(4))]  # 3 twice: an unchanged page
	assert [s.data[0] for s in screenshots(messages)] == [1, 2, 3, 4]
	assert MAX_SCREENSHOTS == 4 and [s.data[0] for s in screenshots(messages, shot(5))] == [2, 3, 4, 5]  # the final page counts
	assert [s.data[0] for s in screenshots(messages, shot(4))] == [1, 2, 3, 4]  # the final page as the last screenshot
	assert screenshots([]) == []


async def test_the_screenshots_go_to_the_judge_as_images_after_the_text(monkeypatch):
	from types import SimpleNamespace

	from pydantic_ai import BinaryContent
	from pydantic_ai.models.test import TestModel

	import browser_use.agent.judge as judge
	from browser_use.agent.judge import judge_run

	sent = []

	class Recorded:
		def __init__(self, model, **kwargs):
			pass

		async def run(self, content):
			sent.append(content)
			raise RuntimeError('no provider in tests')

	monkeypatch.setattr(judge, 'Agent', Recorded)
	loop_agent = SimpleNamespace(model=TestModel(), model_settings={})
	result = AgentHistoryList('completed', 'done', 'done', 1, 1.0, {}, None, None, None, [], True)
	final = BinaryContent(b'page', media_type='image/jpeg')
	await judge_run(loop_agent, 't', result, None, {}, final)
	await judge_run(loop_agent, 't', result, None, {})
	assert sent[0][1:] == ['Screenshot 1 of 1, oldest first.', final] and '<task>' in sent[0][0]
	assert isinstance(sent[1], str)  # no screenshots: the text alone


async def test_a_text_only_model_that_rejects_the_images_is_judged_from_the_text(monkeypatch):
	from types import SimpleNamespace

	from pydantic_ai import BinaryContent
	from pydantic_ai.exceptions import ModelHTTPError
	from pydantic_ai.models.test import TestModel

	import browser_use.agent.judge as judge
	from browser_use.agent.judge import judge_run

	sent = []

	class TextOnly:
		def __init__(self, model, **kwargs):
			pass

		async def run(self, content):
			sent.append(content)
			if not isinstance(content, str):
				raise ModelHTTPError(400, 'm', {'error': 'image input is not supported'} if not sent[1:] else {'error': 'x'})
			return SimpleNamespace(output=Judgement.model_validate(VERDICT), all_messages=lambda: ['judged'])

	monkeypatch.setattr(judge, 'Agent', TextOnly)
	result = AgentHistoryList('completed', 'done', 'done', 1, 1.0, {}, None, None, None, [], True)
	final = BinaryContent(b'page', media_type='image/jpeg')
	judgement, messages = await judge_run(SimpleNamespace(model=TestModel(), model_settings={}), 't', result, None, {}, final)
	assert judgement is not None and judgement.success and messages == ['judged']
	assert [type(c) for c in sent] == [list, str]


async def test_the_final_page_is_taken_through_the_daemon_and_never_fails_the_run(fake_browser, tmp_path, monkeypatch):
	import base64

	import browser_use.browser.browser as browser_module

	asked = []

	def daemon(name, request, timeout=30):
		asked.append(request['method'])
		if request['method'] == 'Runtime.evaluate':
			return {'result': {'result': {'value': 'visible'}}}
		return {'result': {'data': base64.b64encode(b'jpeg').decode()}}

	monkeypatch.setattr(browser_module, '_daemon_request', daemon)
	model, seen = script(FINISH, json.dumps(VERDICT))
	result = await agent(model, tmp_path).run()
	assert result.judgement is not None and asked == ['Runtime.evaluate', 'Overlay.hideHighlight', 'Page.captureScreenshot']
	assert seen[1][-1].parts[-1].content[-1].data == b'jpeg'

	def gone(name, request, timeout=30):
		raise ConnectionError('no daemon')

	monkeypatch.setattr(browser_module, '_daemon_request', gone)
	model, seen = script(FINISH, json.dumps(VERDICT))
	assert (await agent(model, tmp_path).run()).judgement is not None
	assert len(seen[1][-1].parts[-1].content) == 1  # no final page: the text alone

	asked.clear()
	monkeypatch.setattr(browser_module, '_daemon_request', daemon)
	model, seen = script(FINISH)
	await agent(model, tmp_path, judge=False).run()
	model, seen = script(FINISH, json.dumps(VERDICT))
	await agent(model, tmp_path, use_vision=False).run()
	assert asked == []  # judge=False or use_vision=False: no capture


async def test_an_error_that_is_not_about_images_is_not_retried(monkeypatch):
	from types import SimpleNamespace

	from pydantic_ai import BinaryContent
	from pydantic_ai.exceptions import ModelHTTPError
	from pydantic_ai.models.test import TestModel

	import browser_use.agent.judge as judge
	from browser_use.agent.judge import judge_run

	sent = []

	class Missing:
		def __init__(self, model, **kwargs):
			pass

		async def run(self, content):
			sent.append(content)
			raise ModelHTTPError(404, 'm', {'error': 'model not found'})

	monkeypatch.setattr(judge, 'Agent', Missing)
	result = AgentHistoryList('completed', 'done', 'done', 1, 1.0, {}, None, None, None, [], True)
	final = BinaryContent(b'page', media_type='image/jpeg')
	assert (await judge_run(SimpleNamespace(model=TestModel(), model_settings={}), 't', result, None, {}, final))[0] is None
	assert len(sent) == 1


def test_a_hidden_tab_is_not_captured(monkeypatch):
	import browser_use.browser.browser as browser_module
	from browser_use import Browser

	asked = []

	def daemon(name, request, timeout=30):
		asked.append(request['method'])
		return {'result': {'result': {'value': 'hidden'}}}

	monkeypatch.setattr(browser_module, '_daemon_request', daemon)
	assert Browser(local=True)._screenshot(10) is None
	assert asked == ['Runtime.evaluate']  # never activated, never captured


@pytest.mark.parametrize('persist', [False, True], ids=['silent-no-op', 'saved'])
async def test_separate_judge_sees_the_reload_after_a_long_save_result(chrome, tmp_path, persist):
	"""#6031 case 4. The POST and the toast agree either way. Only the final read-back distinguishes the two."""
	import threading
	from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

	from browser_use.agent.judge import MAX_PART_CHARS

	stored, posts = 'Before', []

	class Profile(BaseHTTPRequestHandler):
		def do_GET(self):
			self.send_response(200)
			self.send_header('Content-Type', 'text/html')
			self.send_header('Cache-Control', 'no-store')
			self.end_headers()
			self.wfile.write(
				f"""<input value="{stored}"><output></output>
				<script>async function save() {{
					const r = await fetch('/save', {{method:'POST', body:document.querySelector('input').value}});
					if ((await r.json()).ok) return document.querySelector('output').textContent = 'Saved';
				}}</script>""".encode()
			)

		def do_POST(self):
			nonlocal stored
			posts.append(self.rfile.read(int(self.headers['Content-Length'])).decode())
			if persist:
				stored = posts[-1]
			self.send_response(200)
			self.end_headers()
			self.wfile.write(b'{"ok":true}')

	with ThreadingHTTPServer(('127.0.0.1', 0), Profile) as server:
		threading.Thread(target=server.serve_forever, daemon=True).start()
		url = f'http://127.0.0.1:{server.server_port}/profile'
		code = f"""
new_tab({url!r})
wait_for_load()
print(js("document.querySelector('input').value = 'After'; save()"))
print('x' * {MAX_PART_CHARS})
goto_url({url!r})
wait_for_load()
print('Reloaded:', js("document.querySelector('input').value"))
"""
		# An invalid cached verdict forces the separate judge. Inspect its evidence, independent of its verdict.
		model, seen = script(('python', {'code': code}), FINISH, 'invalid', 'invalid')
		try:
			result = await Agent(
				'Save the name After', model, browser=Browser(cdp_url=chrome['http']), workspace=tmp_path, use_vision=False
			).run()
		finally:
			server.shutdown()

	assert posts == ['After'] and stored == ('After' if persist else 'Before')
	assert result.is_successful() is True  # the scripted agent always claims success
	assert len(seen) == 4
	question = seen[-1][-1].parts[-1].content
	assert '<agent_trace>' in question and 'Saved' in question
	assert f'Reloaded: {stored}' in question
	# The cut must fit the existing part budget, including its omission marker.
	trace = question.split('<agent_trace>\n', 1)[1].split('\n</agent_trace>', 1)[0]
	output = next(
		p['content'][0]
		for line in trace.splitlines()
		for p in json.loads(line)['parts']
		if p.get('tool_name') == 'python' and p['part_kind'] == 'tool-return'
	)
	assert len(output) <= MAX_PART_CHARS
