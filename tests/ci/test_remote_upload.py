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


@pytest.mark.parametrize(
	('exception_details', 'expected'),
	[
		(
			{
				'text': 'Uncaught',
				'exception': {
					'description': 'TypeError: Cannot set properties\n    at HTMLInputElement.<anonymous> (<anonymous>:1:1)'
				},
			},
			'upload_file: TypeError: Cannot set properties',
		),
		({'text': 'Uncaught', 'exception': {'value': 'custom string throw'}}, 'upload_file: custom string throw'),
		({'text': 'SyntaxError: Unexpected token'}, 'upload_file: SyntaxError: Unexpected token'),
		({'text': ''}, 'upload_file: the page refused the files'),
	],
)
def test_remote_upload_surfaces_exception_details_and_cleans_up(tmp_path, exception_details, expected):
	path = tmp_path / 'a.txt'
	path.write_bytes(b'hello')
	calls = []

	def cdp(method, **params):
		fn = params['functionDeclaration']
		calls.append((fn, params['arguments'][0]['value']))
		if fn == SET:
			return {'exceptionDetails': exception_details}
		return {'result': {}}

	with pytest.raises(RuntimeError) as exc_info:
		set_files(cdp, 'input', path, remote=True)
	assert str(exc_info.value) == expected
	assert 'delete' in calls[-1][0] and calls[-1][0] != SET
	assert calls[-1][1] == calls[0][1]
