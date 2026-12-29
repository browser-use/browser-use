import asyncio
import csv
import sqlite3

import pytest
from pydantic import ValidationError

from examples.batch_structured_extraction import Checkpoint, PageData, csv_cell, read_urls, run_batch

URLS = ['https://example.com/a', 'https://example.com/b', 'https://example.com/c']


def rows(path):
	with path.open(newline='', encoding='utf-8') as stream:
		return list(csv.DictReader(stream))


async def extract(url):
	return PageData(title=url.rsplit('/', 1)[-1], description='line 1,\nline 2')


@pytest.mark.asyncio
async def test_retry_concurrency_and_resume(tmp_path):
	active = peak = 0
	calls = {}

	async def flaky(url):
		nonlocal active, peak
		calls[url] = calls.get(url, 0) + 1
		active += 1
		peak = max(active, peak)
		try:
			await asyncio.sleep(0.01)
			if url == URLS[1] and calls[url] == 1:
				raise RuntimeError('temporary')
			return await extract(url)
		finally:
			active -= 1

	state, output = tmp_path / 'state.db', tmp_path / 'out.csv'
	assert await run_batch(URLS, state, output, flaky, concurrency=2, backoff=0) == 0
	assert peak == 2
	assert calls == {URLS[0]: 1, URLS[1]: 2, URLS[2]: 1}
	assert [row['url'] for row in rows(output)] == URLS
	assert rows(output)[0]['description'] == 'line 1,\nline 2'
	assert await run_batch(URLS, state, output, flaky, concurrency=2, backoff=0) == 0
	assert calls == {URLS[0]: 1, URLS[1]: 2, URLS[2]: 1}


@pytest.mark.asyncio
async def test_failed_url_retried_next_run(tmp_path):
	state, output = tmp_path / 'state.db', tmp_path / 'out.csv'

	async def broken(url):
		if url == URLS[1]:
			raise RuntimeError('failure')
		return await extract(url)

	assert await run_batch(URLS, state, output, broken, retries=0) == 1
	assert [row['url'] for row in rows(output)] == [URLS[0], URLS[2]]
	calls = []

	async def recovered(url):
		calls.append(url)
		return await extract(url)

	assert await run_batch(URLS, state, output, recovered) == 0
	assert calls == [URLS[1]]
	assert [row['url'] for row in rows(output)] == URLS


@pytest.mark.asyncio
async def test_timeout(tmp_path):
	async def slow(url):
		await asyncio.sleep(10)
		return PageData(title='never')

	assert await run_batch(URLS[:1], tmp_path / 'state.db', tmp_path / 'out.csv', slow, timeout=0.01, retries=0) == 1


def test_committed_checkpoint_repairs_csv(tmp_path, monkeypatch):
	state, output = tmp_path / 'state.db', tmp_path / 'out.csv'
	checkpoint = Checkpoint(state, output, URLS, None, 180, False)
	checkpoint.export()

	def interrupted():
		raise OSError('simulated interruption between commit and CSV export')

	monkeypatch.setattr(checkpoint, 'export', interrupted)
	with pytest.raises(OSError):
		checkpoint.save(URLS[0], PageData(title='saved'))
	checkpoint.close()
	reopened = Checkpoint(state, output, URLS, None, 180, False)
	try:
		assert reopened.pending() == URLS[1:]
		reopened.export()
		assert rows(output)[0]['title'] == 'saved'
	finally:
		reopened.close()


def test_exclusive_checkpoint(tmp_path):
	state, output = tmp_path / 'state.db', tmp_path / 'out.csv'
	first = Checkpoint(state, output, URLS, None, 180, False)
	try:
		with pytest.raises(sqlite3.OperationalError, match='locked'):
			Checkpoint(state, output, URLS, None, 180, False)
	finally:
		first.close()
	second = Checkpoint(state, output, URLS, None, 180, False)
	second.close()


def test_mismatched_job_and_output_protected(tmp_path):
	state, output = tmp_path / 'state.db', tmp_path / 'out.csv'
	Checkpoint(state, output, URLS, None, 180, False).close()
	with pytest.raises(ValueError, match='does not match'):
		Checkpoint(state, output, URLS[:1], None, 180, False)
	with pytest.raises(ValueError, match='does not match'):
		Checkpoint(state, output, URLS, 'different', 180, False)
	with pytest.raises(ValueError, match='different paths'):
		Checkpoint(state, state, URLS, None, 180, False)
	output.write_text('do not overwrite', encoding='utf-8')
	with pytest.raises(ValueError, match='CSV exists'):
		Checkpoint(tmp_path / 'new.db', output, URLS, None, 180, False)
	assert output.read_text() == 'do not overwrite'


@pytest.mark.parametrize('value', ['=SUM(1,2)', ' +1', '-1', '@x', '\tcmd', '\rtext', '\ntext'])
def test_csv_formula_escape(value):
	assert csv_cell(value) == "'" + value


def test_url_input_and_schema(tmp_path):
	path = tmp_path / 'urls.txt'
	path.write_text('\ufeff# header\nhttps://example.com/a\n\nhttps://example.com/a\nhttps://example.com/b\n', encoding='utf-8')
	assert read_urls(path) == URLS[:2]
	for invalid in ('file:///etc/passwd', 'https://user:pass@example.com', 'https://example.com:bad', 'not a URL'):
		path.write_text(invalid, encoding='utf-8')
		with pytest.raises(ValueError, match='Line 1'):
			read_urls(path)
	with pytest.raises(ValidationError):
		PageData(title='x', url='overwrite')
	with pytest.raises(ValidationError):
		PageData(title='')


@pytest.mark.asyncio
async def test_cancelled_run_recovers_completed_rows(tmp_path):
	state, output = tmp_path / 'state.db', tmp_path / 'out.csv'
	started = asyncio.Event()

	async def interrupted(url):
		if url == URLS[1]:
			started.set()
			await asyncio.Event().wait()
		return await extract(url)

	task = asyncio.create_task(run_batch(URLS, state, output, interrupted, concurrency=1))
	await started.wait()
	task.cancel()
	with pytest.raises(asyncio.CancelledError):
		await task
	assert [entry['url'] for entry in rows(output)] == URLS[:1]
	assert await run_batch(URLS, state, output, extract) == 0
	assert [entry['url'] for entry in rows(output)] == URLS


def test_atomic_replace_error_keeps_old_csv(tmp_path, monkeypatch):
	import os

	state, output = tmp_path / 'state.db', tmp_path / 'out.csv'
	checkpoint = Checkpoint(state, output, URLS, None, 180, False)
	try:
		checkpoint.export()
		before = output.read_bytes()

		def fail_replace(*args):
			raise PermissionError('file is locked')

		with monkeypatch.context() as m:
			m.setattr(os, 'replace', fail_replace)
			with pytest.raises(PermissionError):
				checkpoint.save(URLS[0], PageData(title='committed'))
		assert output.read_bytes() == before
		checkpoint.export()
		assert rows(output)[0]['title'] == 'committed'
	finally:
		checkpoint.close()


@pytest.mark.asyncio
async def test_browser_agent_end_to_end(chrome, tmp_path, monkeypatch):
	"""Real isolated Chromium + actual Agent/REPL, deterministic model; no paid APIs."""
	from conftest import script

	import browser_use
	from examples.batch_structured_extraction import extract_page

	agent_class, browser_class = browser_use.Agent, browser_use.Browser
	model, _ = script(
		(
			'python',
			{
				'code': "new_tab('data:text/html,<title>Local fixture</title><h1>Fixture heading</h1>'); wait_for_load(); "
				"data = {'title': page_info()['title'], 'description': None, 'main_heading': js('document.querySelector(\"h1\").textContent')}"
			},
		),
		('finish_from_repl', {'success': True, 'expression': 'data'}),
	)

	def test_browser(*args, **kwargs):
		assert kwargs['allowed_domains'] == ['example.com']
		assert kwargs['block_ip_addresses'] is True
		return browser_class(cdp_url=chrome['http'])

	def test_agent(task, **kwargs):
		kwargs.update(llm=model, workspace=tmp_path / 'agent')
		return agent_class(task, **kwargs)

	monkeypatch.setattr(browser_use, 'Browser', test_browser)
	monkeypatch.setattr(browser_use, 'Agent', test_agent)
	state, output = tmp_path / 'state.db', tmp_path / 'out.csv'
	assert await run_batch(URLS[:1], state, output, lambda url: extract_page(url, None, True), retries=0, local=True) == 0
	assert rows(output) == [{'url': URLS[0], 'title': 'Local fixture', 'description': '', 'main_heading': 'Fixture heading'}]


@pytest.mark.parametrize(
	'status, success, data, expected',
	[
		(True, True, PageData(title='valid'), True),
		(True, None, PageData(title='valid'), True),
		(False, None, PageData(title='partial'), False),
		(True, False, PageData(title='failed'), False),
		(True, True, None, False),
	],
)
@pytest.mark.asyncio
async def test_browser_adapter_contract(monkeypatch, status, success, data, expected):
	import browser_use
	from examples.batch_structured_extraction import extract_page

	closed = []

	class Result:
		structured_output = data

		def is_done(self):
			return status

		def is_successful(self):
			return success

	class FakeAgent:
		def __init__(self, task, **kwargs):
			assert URLS[0] in task
			assert kwargs['output_model_schema'] is PageData
			assert kwargs['judge'] is False

		async def run(self, max_steps):
			assert max_steps == 25
			return Result()

		async def close(self):
			closed.append(True)

	def fake_browser(*args, **kwargs):
		assert args == ('chromium',)
		assert kwargs == {'allowed_domains': ['example.com'], 'block_ip_addresses': True}
		return object()

	monkeypatch.setattr(browser_use, 'Browser', fake_browser)
	monkeypatch.setattr(browser_use, 'Agent', FakeAgent)
	if expected:
		assert await extract_page(URLS[0], None, True) == data
	else:
		with pytest.raises(RuntimeError):
			await extract_page(URLS[0], None, True)
	assert closed == [True]


@pytest.mark.asyncio
async def test_seeded_batch_recovery(tmp_path):
	"""One hundred independent workloads; vary failures and worker limits."""
	import random

	rng = random.Random(6861)
	for trial in range(100):
		urls = [f'https://example.com/{n}' for n in range(rng.randint(1, 8))]
		failure = {url: rng.choice([0, 1, 2]) for url in urls}
		calls = {}
		peak = active = 0
		limit = rng.randint(1, 4)

		async def flaky(url):
			nonlocal active, peak
			active += 1
			peak = max(peak, active)
			try:
				await asyncio.sleep(0)
				calls[url] = calls.get(url, 0) + 1
				if calls[url] <= failure[url]:
					raise RuntimeError('scripted failure')
				return PageData(title=url)
			finally:
				active -= 1

		state, output = tmp_path / f'{trial}.db', tmp_path / f'{trial}.csv'
		remaining = await run_batch(urls, state, output, flaky, concurrency=limit, retries=1, backoff=0)
		assert remaining == sum(n == 2 for n in failure.values())
		assert peak <= limit
		before = calls.copy()
		assert await run_batch(urls, state, output, flaky, concurrency=limit, retries=1, backoff=0) == 0
		assert [entry['url'] for entry in rows(output)] == urls
		assert all(calls[url] == before[url] + (failure[url] == 2) for url in urls)
