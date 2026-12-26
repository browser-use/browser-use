"""Regression tests for _CellBuffer memory bounding and poll-freeing in cli_mcp."""

import io

import pytest

from browser_use.mcp.cli_mcp import MAX_CELL_BUFFER_CHARS, _Cell, _CellBuffer


def test_cell_buffer_caps_single_oversized_write_and_frees_on_take():
	buf = _CellBuffer()
	excess = 500_000
	tail = 'END_MARKER'
	payload = ('a' * (MAX_CELL_BUFFER_CHARS + excess - len(tail))) + tail

	written = buf.write(payload)
	assert written == len(payload)
	retained = buf.getvalue()
	assert len(retained) == MAX_CELL_BUFFER_CHARS
	assert retained.endswith(tail)

	out = buf.take()
	assert out.startswith(f'[... {excess} characters dropped ...]\n')
	assert out.endswith(tail)
	assert len(out) == len(f'[... {excess} characters dropped ...]\n') + MAX_CELL_BUFFER_CHARS

	# Consumed text is freed and drop counter resets
	assert buf.getvalue() == ''
	assert buf.take() == ''


def test_cell_buffer_drops_oldest_chunks_across_writes():
	buf = _CellBuffer()
	chunk_size = 1_500_000
	buf.write('1' * chunk_size)
	buf.write('2' * chunk_size)
	buf.write('3' * chunk_size)  # total 4.5M -> oldest 1.5M chunk dropped

	retained = buf.getvalue()
	assert len(retained) <= MAX_CELL_BUFFER_CHARS
	assert retained == ('2' * chunk_size) + ('3' * chunk_size)

	out = buf.take()
	assert out.startswith(f'[... {chunk_size} characters dropped ...]\n')
	assert out.endswith('3' * chunk_size)
	assert buf.take() == ''


def test_cell_new_output_frees_consumed_text_across_polls():
	cell = _Cell()
	cell.buffer.write('first-')
	assert cell.new_output() == 'first-'
	assert cell.new_output() == ''

	cell.buffer.write('second')
	assert cell.new_output() == 'second'
	assert cell.new_output() == ''


def test_cell_buffer_stream_interface():
	buf = _CellBuffer()
	assert buf.encoding is None
	assert buf.errors is None
	assert buf.writable() is True
	assert buf.readable() is False
	assert buf.seekable() is False
	assert buf.isatty() is False
	buf.flush()
	with pytest.raises(io.UnsupportedOperation):
		buf.fileno()
