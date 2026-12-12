"""printable() must escape lone surrogates so the result is always valid UTF-8."""

from browser_use.logging_config import printable


def test_lone_surrogate_is_escaped():
    text = 'tweet \ud83d end'
    result = printable(text)
    assert '\\ud83d' in result
    result.encode('utf-8')


def test_surrogate_pair_halves_are_both_escaped():
    text = '𐏿'
    result = printable(text)
    assert '\\ud800' in result
    assert '\\udfff' in result
    result.encode('utf-8')


def test_valid_text_is_unchanged():
    text = 'hello world \U0001f600'
    assert printable(text) == text
