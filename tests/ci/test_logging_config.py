from browser_use.logging_config import printable


def test_printable_escapes_unpaired_surrogates_and_preserves_text() -> None:
	text = '\ud800|\udfff|\ud83d\ude00|😀|漢字|\x01|\x85|\t\n'

	result = printable(text)

	assert result == r'\ud800|\udfff|' + '😀|😀|漢字|' + r'\x01|\x85' + '|\t\n'
	result.encode('utf-8')
