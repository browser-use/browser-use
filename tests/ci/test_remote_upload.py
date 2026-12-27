import pytest

from browser_use.remote_upload import PUT, SET, set_files


@pytest.mark.parametrize('count', [1, 0, None])
def test_remote_upload_round_trips(tmp_path, count):
	path = tmp_path / 'a.txt'
	path.write_bytes(b'hello')
	calls = []

	def cdp(method, **params):
		fn = params['functionDeclaration']
		calls.append(fn)
		return {'result': {'value': count if fn == SET else None}}

	assert set_files(cdp, 'input', path, remote=True) == count
	assert calls[:2] == [PUT, SET]
	assert len(calls) == (3 if count is None else 2)


@pytest.mark.parametrize('failure', [PUT, SET])
def test_remote_upload_cleans_up_after_failure(tmp_path, failure):
	path = tmp_path / 'a.txt'
	path.write_bytes(b'hello')
	calls = []

	def cdp(method, **params):
		fn = params['functionDeclaration']
		calls.append((fn, params['arguments'][0]['value']))
		if fn == failure:
			raise RuntimeError('lost connection')
		return {'result': {}}

	with pytest.raises(RuntimeError, match='lost connection'):
		set_files(cdp, 'input', path, remote=True)
	assert 'delete' in calls[-1][0] and calls[-1][0] != SET
	assert calls[-1][1] == calls[0][1]
