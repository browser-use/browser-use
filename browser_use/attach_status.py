"""Who is attaching to the user's Chrome, and why: a local status line and record.

Chrome's remote-debugging prompt does not say which agent asked. Before browser-use
requests access to a personal Chrome (or reuses a shared daemon that already has it),
it prints one line to stderr and appends the same facts to attach-status.log in the
browser-harness runtime dir, then records the outcome. The caller is only ever what
the operator labelled it (BU_ATTACH_LABEL / BU_ATTACH_REASON) or the harness owner
session; anything else is reported as unverified rather than guessed.
"""

import json
import os
import sys
import time
from collections.abc import Mapping
from pathlib import Path


def _clean(value: str | None, limit: int = 120) -> str | None:
	if not value:
		return None
	cleaned = ' '.join(value.split())[:limit].strip()
	return cleaned or None


def caller(env: Mapping[str, str] | None = None) -> dict:
	env = os.environ if env is None else env
	label = _clean(env.get('BU_ATTACH_LABEL'))
	reason = _clean(env.get('BU_ATTACH_REASON'))
	owner = _clean(env.get('BH_OWNER'), 64)
	if owner in (None, 'default'):
		try:
			from browser_harness import _ipc as ipc

			owner = _clean(ipc.owner(), 64)
		except Exception:
			owner = None
	if owner == 'default':
		owner = None
	host = 'Claude Code' if env.get('CLAUDECODE') else None
	program = Path(sys.argv[0]).name if sys.argv and sys.argv[0] else None
	return {
		'label': label,
		'reason': reason,
		'host': host,
		'session': owner,
		'program': program,
		'pid': os.getpid(),
		'verified': bool(label or owner),
	}


def _describe(who: dict) -> str:
	parts = []
	if who['label']:
		parts.append(who['label'])
	if who['host']:
		parts.append(who['host'])
	if who['session']:
		parts.append(f'session {who["session"][:12]}')
	if not parts:
		parts.append('unverified caller')
	if who['program']:
		parts.append(f'via {who["program"]}')
	parts.append(f'pid {who["pid"]}')
	return ', '.join(parts)


def status_path() -> Path:
	from browser_harness import _ipc as ipc

	return Path(ipc._RUNTIME) / 'attach-status.log'


def record(status: str, *, target: str, daemon: str, reused: bool, who: dict | None = None) -> dict:
	who = caller() if who is None else who
	entry = {
		'time': time.strftime('%Y-%m-%dT%H:%M:%S%z'),
		'status': status,
		'target': target,
		'daemon': daemon,
		'reused_daemon': reused,
		'caller': who,
	}
	try:
		path = status_path()
		path.parent.mkdir(parents=True, exist_ok=True)
		fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
		with os.fdopen(fd, 'a') as f:
			if os.name != 'nt':
				os.fchmod(fd, 0o600)
			f.write(json.dumps(entry) + '\n')
	except OSError:
		pass
	return entry


def announce(*, target: str, daemon: str, reused: bool, who: dict | None = None) -> dict:
	who = caller() if who is None else who
	record('pending', target=target, daemon=daemon, reused=reused, who=who)
	action = 'reusing the shared daemon for' if reused else 'requesting access to'
	reason = f' Reason: {who["reason"]}.' if who['reason'] else ' No reason supplied.'
	print(
		f'Browser Use: {_describe(who)} is {action} your {target} (daemon {daemon}).{reason} '
		f'Status is recorded in {status_path()}.',
		file=sys.stderr,
		flush=True,
	)
	return who


def outcome(error: BaseException | None) -> str:
	if error is None:
		return 'connected'
	text = str(error).lower()
	if 'declined' in text or 'denied' in text:
		return 'declined'
	if 'permission-blocked' in text or 'timed out' in text or 'timeout' in text:
		return 'timed_out'
	return 'disconnected'


def finish(status: str, *, target: str, daemon: str, reused: bool, who: dict) -> None:
	record(status, target=target, daemon=daemon, reused=reused, who=who)
	print(f'Browser Use: attach to your {target} {status.replace("_", " ")} (daemon {daemon}).', file=sys.stderr, flush=True)
