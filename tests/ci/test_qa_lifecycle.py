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


@pytest.mark.parametrize('permanent_limit', [False, True])
def test_fanout_drains_created_tasks(monkeypatch, permanent_limit):
	doc = (QA / 'references/browser-use-v2.md').read_text(encoding='utf-8')
	helpers = doc[doc.index('def call(') : doc.index('created = call(')]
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
			if permanent_limit or len(attempts) in (2, 4):
				raise urllib.error.HTTPError(req.full_url, 429, 'busy', {}, io.BytesIO())
			if tid == '2':
				raise urllib.error.HTTPError(req.full_url, 400, 'invalid', {}, io.BytesIO())
			active.add(tid)
			data = {'id': tid, 'sessionId': 's' + tid}
		else:
			tid = req.full_url.split('/')[-1]
			polls.append(tid)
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
	exec(code.split('\n]\n', 1)[1], env)
	assert not active and sleep.called
	expected = set() if permanent_limit else {'0', '1', '3', '4', '5', '6'}
	assert set(env['results']) == expected
	assert len(env['errors']) == 7 - len(expected)
	assert watch.call_count == len(expected)
	assert all(result['score'] == 2 for result in env['results'].values())
