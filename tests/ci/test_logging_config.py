"""Terminal-safety sanitizer behind the browser_use stderr handler (browser_use/logging_config.py).

`printable()` escapes control characters so page and model text cannot rewrite the terminal. A lone surrogate is not a
control character, but it is not UTF-8 encodable either: left alone it reaches the StreamHandler and the write raises
UnicodeEncodeError, which takes the log call down instead of printing the line."""

import logging

from browser_use.logging_config import _PrintableFormatter, printable


def test_control_characters_are_escaped():
	assert printable('a\x1b[2Jb') == 'a\\x1b[2Jb'
	assert printable('a\x00b') == 'a\\x00b'
	assert printable('a\x9bb') == 'a\\x9bb'


def test_tab_and_newline_survive():
	assert printable('a\tb\nc') == 'a\tb\nc'


def test_lone_surrogates_are_escaped():
	assert printable('step 3: \ud800bad') == 'step 3: \\ud800bad'
	assert printable('step 3: \udfffbad') == 'step 3: \\udfffbad'


def test_lone_surrogates_leave_a_utf8_encodable_string():
	# the write to a UTF-8 stderr stream is what fails without the escape
	printable('step 3: \ud800bad').encode('utf-8')


def test_formatter_writes_a_record_that_holds_a_lone_surrogate(capsys):
	record = logging.LogRecord(
		name='browser_use',
		level=logging.WARNING,
		pathname=__file__,
		lineno=1,
		msg='step 3: %s',
		args=('\ud800bad',),
		exc_info=None,
	)

	_PrintableFormatter('%(levelname)-8s [%(name)s] %(message)s').format(record).encode('utf-8')
