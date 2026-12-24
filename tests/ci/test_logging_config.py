from browser_use.logging_config import printable


def test_printable_escapes_lone_surrogates_and_preserves_unicode() -> None:
	text = 'before \ud800 middle \udfff after 😀 漢字\t\n'

	result = printable(text)

	assert result == r'before \ud800 middle \udfff after ' + '😀 漢字\t\n'
	result.encode('utf-8')
