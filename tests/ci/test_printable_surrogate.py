"""printable() must escape lone surrogates so the result is always valid UTF-8."""

from browser_use.logging_config import printable


def test_lone_surrogate_is_escaped():
	text = 'tweet \ud83d end'
	result = printable(text)
	assert '\\ud83d' in result
	result.encode('utf-8')


def test_high_and_low_lone_surrogates_are_escaped():
	high = '\ud800'
	low = '\udfff'
	assert '\\ud800' in printable(high)
	assert '\\udfff' in printable(low)
	printable(high).encode('utf-8')
	printable(low).encode('utf-8')


def test_valid_supplementary_char_is_unchanged():
	text = '\U000103ff'
	assert printable(text) == text


def test_valid_text_is_unchanged():
	text = 'hello world \U0001f600'
	assert printable(text) == text
