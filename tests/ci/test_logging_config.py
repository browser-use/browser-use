from browser_use.logging_config import printable


def test_printable_escapes_lone_surrogates():
	"""Lone surrogates must be escaped so the output is always UTF-8 encodable."""
	out = printable('step 3: \ud800bad')
	assert '\ud800' not in out
	out.encode('utf-8')
