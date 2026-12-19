"""Opt-in, repository-aware follow-up for a failed browser acceptance run."""

import asyncio
import json
import os
import signal
import sys
from contextlib import suppress
from pathlib import Path

from browser_use.agent.views import AgentHistoryList

_RELEASE = 'aqua:Mattbusel/throng@0.5.20'


async def _run(*cmd: str, data: bytes = b'') -> bytes:
	if sys.platform == 'win32':
		import ctypes

		from browser_use.repl.session import _job_for, _kill_tree

	process = await asyncio.create_subprocess_exec(
		*cmd,
		stdin=asyncio.subprocess.PIPE,
		stdout=asyncio.subprocess.PIPE,
		stderr=asyncio.subprocess.DEVNULL,
		start_new_session=sys.platform != 'win32',
	)
	job = _job_for(process.pid) if sys.platform == 'win32' else None
	try:
		try:
			output, _ = await process.communicate(data)
		finally:
			# Close the kill-on-close job before waiting on any inherited pipes.
			if sys.platform == 'win32' and job is not None:
				ctypes.windll.kernel32.CloseHandle(job)
	except BaseException:
		# A check can keep stdout open even after its direct parent exits.
		with suppress(ProcessLookupError):
			if sys.platform != 'win32':
				os.killpg(process.pid, signal.SIGKILL)
			elif job is None and process.returncode is None:
				# Job assignment can be denied by the host. Try taskkill /T
				# while this process still owns its PID, then fall back to kill.
				with suppress(OSError):
					await asyncio.to_thread(_kill_tree, process.pid)
			if process.returncode is None:
				process.kill()
		await process.wait()
		raise
	if process.returncode:
		raise RuntimeError(f'Planning command exited with code {process.returncode}')
	return output


async def plan_regression(
	result: AgentHistoryList, *, scenario: str, repo: Path, install: bool = False, timeout: float = 180
) -> str | None:
	"""Ask Throng to plan a regression test after an unsuccessful Agent.run().

	Pass an operator-written scenario with the expected and observed behavior.
	Neither the transcript nor the judge's free text is sent. A successful or
	inconclusive run, detected injection or bot check skips the handoff.

	Use a trusted checkout in isolation. Throng can inspect source, run checks,
	keep sessions and call a configured model that may charge for usage.
	By default the CLI must be on PATH. With install=True, mise downloads the
	pinned GitHub release on the first actionable failure.
	"""
	if result.status == 'error':
		return None
	judge = result.judgement
	if judge and (judge.prompt_injection_detected or judge.bot_block_or_captcha_detected):
		return None
	if judge and not judge.success:
		reason = 'The judge rejected delivery. Check whether the acceptance assertion distinguishes a false positive.'
	elif result.is_successful() is False:
		reason = 'The browser agent explicitly reported it could not finish. Check the application flow and test setup.'
	elif result.status in ('timeout', 'max_steps'):
		reason = 'The agent exhausted its budget. Distinguish a slow or blocked step from a product defect.'
	else:
		return None

	if not scenario.strip():
		raise ValueError('Provide a reviewed acceptance scenario')
	root = repo.resolve(strict=True)
	if not root.is_dir() or any((root / name).exists() for name in ('.mcp.json', '.throng/mcp.json', '.throng/config.toml')):
		raise ValueError('Use a trusted directory without local MCP or Throng configuration')
	task = (
		f'Browser acceptance run after {result.number_of_steps()} steps. {reason}\n'
		f'Scenario: {scenario}\n'
		'Inspect this checkout. Identify the relevant code and an existing test to extend. '
		'Plan the smallest reproducer and a concrete assertion. Mark any unsupported assumptions.'
	)
	async with asyncio.timeout(timeout):
		binary = 'throng'
		if install:
			await _run('mise', '--no-config', 'install', _RELEASE)
			binary = (await _run('mise', '--no-config', 'which', '--tool', _RELEASE, 'throng')).decode().strip()
			if not Path(binary).is_absolute():
				raise RuntimeError('Could not resolve Throng')
		output = await _run(binary, '--repo', str(root), '--mode', 'plan', '--json', '-p', '-', data=task.encode())

	try:
		final = json.loads(output.rstrip().rsplit(b'\n', 1)[-1])
	except ValueError:
		final = None
	if isinstance(final, dict) and final.get('type') == 'result' and final.get('exit_code') == 0:
		outcome = final.get('outcome')
		if isinstance(outcome, dict) and not outcome.get('stopped'):
			text = outcome.get('text')
			if isinstance(text, str) and text.strip():
				return text
	raise RuntimeError('Throng did not return a complete regression plan')
