import io
import json
import urllib.error
import urllib.request
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

QA = Path(__file__).resolve().parents[2] / 'skills/qa'


def test_parallel_tunnel_ownership():
	skill = (QA / 'SKILL.md').read_text(encoding='utf-8')
	guide = (QA / 'references/methodology.md').read_text(encoding='utf-8')
	assert 'one tunnel per local port' in skill
	assert 'unique `BU_NAME`' in skill
	assert 'skip step 1' in guide and 'only the owner' in guide.lower()
	assert 'start_remote_daemon("$BU_NAME",' in guide
	assert 'stop_remote_daemon("$BU_NAME")' in guide
	for unsafe in ('pkill', '/tmp/qa-public-url', 'BU_NAME=qa ', 'daemon("qa"'):
		assert unsafe not in guide


@pytest.mark.parametrize('method', ['POST', 'GET'])
def test_single_http_error(monkeypatch, method):
	doc = (QA / 'references/browser-use-v2.md').read_text(encoding='utf-8')
	code = doc[doc.index('def call(') : doc.index('\nPY\n')]

	def respond(req, **kwargs):
		if req.method == method:
			raise urllib.error.HTTPError(req.full_url, 401, 'unauthorized', {}, io.BytesIO())
		return io.BytesIO(b'{"id":"job","sessionId":"session"}')

	monkeypatch.setattr(urllib.request, 'urlopen', respond)
	with pytest.raises(SystemExit, match='401'):
		exec(code, dict(json=json, urllib=urllib, BASE='https://offline.invalid', KEY='fake', open_local=Mock()))


@pytest.mark.parametrize('scenario', ['busy', 'mixed', '404', 'invalid_json', 'outage'])
def test_fanout_drains_created_tasks(monkeypatch, scenario, capsys):
	doc = (QA / 'references/browser-use-v2.md').read_text(encoding='utf-8')
	helpers = doc[doc.index('def call(') : doc.index('# Single task')]
	code = doc.split('## Fan out')[1].split('```python\n')[1].split('```')[0]
	active = set()
	polls = []
	attempts = []
	watch = Mock()
	sleep = Mock()

	def respond(req, **kwargs):
		assert len(attempts) + len(polls) < 40
		if req.method == 'POST':
			assert len(active) < 3
			tid = json.loads(req.data)['task']
			attempts.append(tid)
			if scenario == 'busy' or len(attempts) == 2:
				raise urllib.error.HTTPError(req.full_url, 429, 'busy', {}, io.BytesIO())
			if tid == '2':
				assert '0' in active
				raise urllib.error.HTTPError(req.full_url, 400, 'invalid', {}, io.BytesIO())
			active.add(tid)
			data = {'id': tid, 'sessionId': 's' + tid}
		else:
			tid = req.full_url.split('/')[-1]
			polls.append(tid)
			if scenario == 'outage' or (tid == '0' and scenario == '404'):
				raise urllib.error.HTTPError(req.full_url, 404, 'missing', {}, io.BytesIO())
			if tid == '0' and scenario == 'invalid_json':
				return io.BytesIO(b'{')
			if len(polls) == 1:
				raise urllib.error.HTTPError(req.full_url, 503, 'retry', {}, io.BytesIO())
			active.remove(tid)
			data = {'status': 'finished', 'judgeVerdict': False, 'output': '{"score":5}'}
		return io.BytesIO(json.dumps(data).encode())

	monkeypatch.setattr(urllib.request, 'urlopen', respond)
	env = dict(
		json=json, urllib=urllib, BASE='https://offline.invalid', KEY='fake', time=SimpleNamespace(sleep=sleep), open_local=watch
	)
	exec(helpers, env)
	env['flows'] = [{'task': str(i)} for i in range(7)]
	loop = code.split('\n]\n', 1)[1]
	if scenario in ('404', 'invalid_json', 'outage'):
		with pytest.raises(SystemExit) as exit_info:
			exec(loop, env)
		assert exit_info.value.code == 1
	else:
		exec(loop, env)
	assert sleep.called
	created = {'0', '1', '3', '4', '5', '6'}
	if scenario == 'busy':
		created = set()
	elif scenario == 'outage':
		created = {'0', '1', '3'}
	assert watch.call_count == len(created)
	unresolved = created if scenario == 'outage' else {'0'} if scenario in ('404', 'invalid_json') else set()
	assert active == set(env['poll_errors']) == unresolved
	output = capsys.readouterr().out
	for tid in unresolved:
		assert polls.count(tid) == 3
		assert env['poll_errors'][tid]['status'] == 'poll_failed'
		assert f'poll_failed: reconcile task {tid}' in output
	assert set(env['results']) == created - unresolved
	assert len(env['errors']) == 7 - len(created)
	assert all(result['score'] == 2 for result in env['results'].values())
