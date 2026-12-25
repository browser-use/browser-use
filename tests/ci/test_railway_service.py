from unittest.mock import AsyncMock, Mock

from starlette.testclient import TestClient

from docker import railway_service as service


def test_railway_service(monkeypatch):
	client = TestClient(service.app)
	monkeypatch.delenv('BROWSER_SERVICE_TOKEN', raising=False)
	assert client.get('/health').json() == {'ok': True}
	assert client.post('/run').status_code == 503
	monkeypatch.setenv('BROWSER_SERVICE_TOKEN', 'test-token')
	assert client.post('/run').status_code == 401
	client.headers['Authorization'] = 'Bearer test-token'
	monkeypatch.delenv('BROWSER_USE_API_KEY', raising=False)
	assert client.post('/run').status_code == 503
	monkeypatch.setenv('BROWSER_USE_API_KEY', 'mock')
	assert client.post('/run', json={'task': ' '}).status_code == 400
	assert client.post('/run', content=b'x' * 65537).status_code == 413
	result = Mock(status='completed')
	result.final_result.return_value = 'hello'
	agent = Mock()
	agent.return_value.run = AsyncMock(return_value=result)
	monkeypatch.setattr(service, 'Agent', agent)
	response = client.post('/run', json={'task': 'Say hello'})
	assert response.json() == {'status': 'completed', 'result': 'hello'}
	assert agent.call_args.args == ('Say hello',)


def test_private_preview(monkeypatch):
	client = TestClient(service.app)
	monkeypatch.setenv('QIWA_PREVIEW_TOKEN', 'preview-test')
	assert client.post('/qiwa/login').status_code == 401
	client.headers['Authorization'] = 'Bearer preview-test'
	assert client.post('/qiwa/other').status_code == 400
	assert client.post('/run').status_code in (401, 503)
	process = Mock(returncode=0)
	process.communicate = AsyncMock(return_value=(b'{"status":"verification"}', None))
	spawn = AsyncMock(return_value=process)
	monkeypatch.setattr(service.asyncio, 'create_subprocess_exec', spawn)
	assert client.post('/qiwa/login').json() == {'status': 'verification'}
	assert spawn.call_args.args[-1] == 'login'
	assert 'QIWA_PREVIEW_TOKEN' not in spawn.call_args.kwargs['env']


def test_live_requires_private_bearer(monkeypatch):
	from pytest import raises
	from starlette.websockets import WebSocketDisconnect

	monkeypatch.setenv('QIWA_PREVIEW_TOKEN', 'private-test')
	with TestClient(service.app) as client:
		with raises(WebSocketDisconnect):
			with client.websocket_connect('/live'):
				pass
		monkeypatch.setattr(service, 'live_count', 2)
		with client.websocket_connect('/live', headers={'Authorization': 'Bearer private-test'}) as ws:
			assert ws.receive()['code'] == 1013
