from unittest.mock import Mock

import pytest

from browser_use.mcp import cli_mcp as m


@pytest.mark.asyncio
async def test_exec_reply_does_not_drop_output_when_cell_finishes_mid_read(monkeypatch):
	"""If the worker writes its final output and sets done between new_output() and done.is_set(),
	_exec_reply must not retire the cell while returning '(no output)'."""
	server = m.CLIMCPServer.__new__(m.CLIMCPServer)
	server._running = []
	server._note = None
	server._run_cell = Mock()
	monkeypatch.setattr(m, 'captcha_note', lambda: None)

	original_new_output = m._Cell.new_output

	def finish_during_read(cell):
		output = original_new_output(cell)
		cell.buffer.write('FINAL RESULT')
		cell.failed = False
		cell.done.set()
		return output

	monkeypatch.setattr(m._Cell, 'new_output', finish_during_read)

	result = await server._exec_reply('pass', 0)
	text = ''.join(block.text for block in result.content)
	assert server._running, 'cell finishing mid-read must stay tracked for the next poll'

	# A follow-up poll must deliver the buffered final output and then retire the cell.
	monkeypatch.setattr(m._Cell, 'new_output', original_new_output)
	followup = await server._exec_reply('', 0)
	followup_text = ''.join(block.text for block in followup.content)
	assert 'FINAL RESULT' in text or 'FINAL RESULT' in followup_text
	assert not server._running
