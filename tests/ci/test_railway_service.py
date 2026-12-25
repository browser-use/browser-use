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
