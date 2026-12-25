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
import threading
import time
from collections.abc import Mapping
from pathlib import Path


def _clean(value: str | None, limit: int = 120) -> str | None:
	if not value:
		return None
	cleaned = ' '.join(value.split())[:limit].strip()
	return cleaned or None


_process_start_cache: tuple[int, str | None] | None = None
_process_start_lock = threading.Lock()


def _reset_after_fork() -> None:
	global _process_start_cache, _process_start_lock
	_process_start_cache = None
	_process_start_lock = threading.Lock()


if hasattr(os, 'register_at_fork'):
	os.register_at_fork(after_in_child=_reset_after_fork)


def _process_start() -> str | None:
	global _process_start_cache
	pid = os.getpid()
	cached = _process_start_cache
	if cached is not None and cached[0] == pid:
		return cached[1]
	with _process_start_lock:
		cached = _process_start_cache
		if cached is not None and cached[0] == pid:
			return cached[1]
		start = _read_process_start()
		_process_start_cache = (pid, start)
		return start


def _read_process_start() -> str | None:
	try:
		if os.name == 'nt':
			import ctypes
			from ctypes import wintypes

			creation, exit_time, kernel, user = (wintypes.FILETIME() for _ in range(4))
			kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
			kernel32.GetCurrentProcess.restype = ctypes.c_void_p
			kernel32.GetProcessTimes.argtypes = [ctypes.c_void_p] + [ctypes.POINTER(wintypes.FILETIME)] * 4
			kernel32.GetProcessTimes.restype = wintypes.BOOL
			if not kernel32.GetProcessTimes(
				kernel32.GetCurrentProcess(),
				ctypes.byref(creation),
				ctypes.byref(exit_time),
				ctypes.byref(kernel),
				ctypes.byref(user),
			):
				return None
			return str((creation.dwHighDateTime << 32) | creation.dwLowDateTime)
		if sys.platform == 'darwin':
			import ctypes

			class ProcBsdInfo(ctypes.Structure):
				_fields_ = [
					('flags', ctypes.c_uint32),
					('status', ctypes.c_uint32),
					('xstatus', ctypes.c_uint32),
					('pid', ctypes.c_uint32),
					('ppid', ctypes.c_uint32),
					('uid', ctypes.c_uint32),
					('gid', ctypes.c_uint32),
					('ruid', ctypes.c_uint32),
					('rgid', ctypes.c_uint32),
					('svuid', ctypes.c_uint32),
					('svgid', ctypes.c_uint32),
					('rfu', ctypes.c_uint32),
					('comm', ctypes.c_char * 16),
					('name', ctypes.c_char * 32),
					('nfiles', ctypes.c_uint32),
					('pgid', ctypes.c_uint32),
					('pjobc', ctypes.c_uint32),
					('tdev', ctypes.c_uint32),
					('tpgid', ctypes.c_uint32),
					('nice', ctypes.c_int32),
					('start_sec', ctypes.c_uint64),
					('start_usec', ctypes.c_uint64),
				]

			libproc = ctypes.CDLL(None)
			libproc.proc_pidinfo.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_uint64, ctypes.c_void_p, ctypes.c_int]
			libproc.proc_pidinfo.restype = ctypes.c_int
			info = ProcBsdInfo()
			if libproc.proc_pidinfo(os.getpid(), 3, 0, ctypes.byref(info), ctypes.sizeof(info)) != ctypes.sizeof(info):
				return None
			if info.pid != os.getpid() or not info.start_sec or info.start_usec >= 1_000_000:
				return None
			return f'{info.start_sec}.{info.start_usec:06d}'
		stat = Path('/proc/self/stat').read_text()
		return stat.rsplit(') ', 1)[1].split()[19]
	except Exception:
		return None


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
	program = _clean(Path(sys.argv[0]).name, 64) if sys.argv and sys.argv[0] else None
	return {
		'label': label,
		'reason': reason,
		'host': host,
		'session': owner,
		'program': program,
		'pid': os.getpid(),
		'process_start': _process_start(),
		'verified': False,
	}


def _describe(who: dict) -> str:
	parts = []
	if who['label']:
		parts.append(f'{who["label"]} (self-reported label)')
	if who['host']:
		parts.append(f'{who["host"]} (self-reported host)')
	if who['session']:
		parts.append(
			f'session {who["session"][:12]}' if who.get('verified') else f'session {who["session"][:12]} (self-reported session)'
		)
	if not parts:
		parts.append('unverified caller')
	if who['program']:
		parts.append(f'via {who["program"]}')
	parts.append(f'pid {who["pid"]}')
	if who.get('process_start'):
		parts.append(f'started {who["process_start"]}')
	return ', '.join(parts)


def status_path() -> Path:
	from browser_harness import _ipc as ipc

	return Path(ipc._RUNTIME) / 'attach-status.log'


def _restrict_windows(path: Path) -> None:
	import ctypes

	advapi32 = ctypes.WinDLL('advapi32', use_last_error=True)  # type: ignore[attr-defined]
	last_error = ctypes.get_last_error  # type: ignore[attr-defined]
	kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)  # type: ignore[attr-defined]
	kernel32.GetCurrentProcess.restype = ctypes.c_void_p
	kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
	advapi32.OpenProcessToken.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.POINTER(ctypes.c_void_p)]
	advapi32.GetTokenInformation.argtypes = [
		ctypes.c_void_p,
		ctypes.c_int,
		ctypes.c_void_p,
		ctypes.c_ulong,
		ctypes.POINTER(ctypes.c_ulong),
	]
	advapi32.GetLengthSid.argtypes = [ctypes.c_void_p]
	advapi32.GetLengthSid.restype = ctypes.c_ulong
	advapi32.InitializeAcl.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_ulong]
	advapi32.AddAccessAllowedAce.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_void_p]
	advapi32.SetNamedSecurityInfoW.argtypes = [
		ctypes.c_wchar_p,
		ctypes.c_int,
		ctypes.c_ulong,
		ctypes.c_void_p,
		ctypes.c_void_p,
		ctypes.c_void_p,
		ctypes.c_void_p,
	]
	advapi32.SetNamedSecurityInfoW.restype = ctypes.c_ulong
	token = ctypes.c_void_p()
	if not advapi32.OpenProcessToken(kernel32.GetCurrentProcess(), 0x0008, ctypes.byref(token)):  # TOKEN_QUERY
		raise OSError(last_error(), 'OpenProcessToken failed')
	try:
		size = ctypes.c_ulong()
		advapi32.GetTokenInformation(token, 1, None, 0, ctypes.byref(size))  # TokenUser
		if not size.value:
			raise OSError(last_error(), 'GetTokenInformation failed')
		info = ctypes.create_string_buffer(size.value)
		if not advapi32.GetTokenInformation(token, 1, info, size, ctypes.byref(size)):
			raise OSError(last_error(), 'GetTokenInformation failed')
	finally:
		kernel32.CloseHandle(token)
	sid = ctypes.cast(info, ctypes.POINTER(ctypes.c_void_p)).contents
	acl = ctypes.create_string_buffer(8 + 8 + advapi32.GetLengthSid(sid))
	if not advapi32.InitializeAcl(acl, len(acl), 2):  # ACL_REVISION
		raise OSError(last_error(), 'InitializeAcl failed')
	if not advapi32.AddAccessAllowedAce(acl, 2, 0x001F01FF, sid):  # FILE_ALL_ACCESS for this user only
		raise OSError(last_error(), 'AddAccessAllowedAce failed')
	# SE_FILE_OBJECT, DACL_SECURITY_INFORMATION | PROTECTED_DACL_SECURITY_INFORMATION: no inherited access.
	error = advapi32.SetNamedSecurityInfoW(str(path), 1, 0x80000004, None, None, acl, None)
	if error:
		raise OSError(error, 'SetNamedSecurityInfoW failed')


def record(status: str, *, target: str, daemon: str, reused: bool, who: dict | None = None) -> bool:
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
		fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, 'O_NOFOLLOW', 0), 0o600)
		with os.fdopen(fd, 'a') as f:
			if os.name == 'nt':
				_restrict_windows(path)
			else:
				os.fchmod(fd, 0o600)
			f.write(json.dumps(entry) + '\n')
	except Exception:
		return False
	return True


def _print(line: str) -> None:
	try:
		print(line, file=sys.stderr, flush=True)
	except (OSError, ValueError):
		pass


def announce(*, target: str, daemon: str, reused: bool, who: dict | None = None) -> dict:
	target = _clean(target, 64) or 'personal Chrome'
	daemon = _clean(daemon, 64) or 'default'
	if who is None:
		try:
			who = caller()
		except Exception:
			who = {
				'label': None,
				'reason': None,
				'host': None,
				'session': None,
				'program': None,
				'pid': os.getpid(),
				'verified': False,
			}
	recorded = record('pending', target=target, daemon=daemon, reused=reused, who=who)
	action = 'reusing the shared daemon for' if reused else 'requesting access to'
	reason = f' Reason: {who["reason"]}.' if who['reason'] else ' No reason supplied.'
	try:
		where = f'Status is recorded in {status_path()}.' if recorded else f'Status could not be recorded in {status_path()}.'
	except Exception:
		where = 'Status could not be recorded.'
	_print(f'Browser Use: {_describe(who)} is {action} your {target} (daemon {daemon}).{reason} {where}')
	return who


def outcome(error: BaseException | None) -> str:
	if error is None:
		return 'connected'
	if isinstance(error, KeyboardInterrupt) or type(error).__name__ == 'CancelledError':
		return 'cancelled'
	text = str(error).lower()
	if 'declined' in text or 'denied' in text:
		return 'declined'
	if 'permission-blocked' in text or 'timed out' in text or 'timeout' in text:
		return 'timed_out'
	return 'disconnected'


def finish(status: str, *, target: str, daemon: str, reused: bool, who: dict) -> None:
	target = _clean(target, 64) or 'personal Chrome'
	daemon = _clean(daemon, 64) or 'default'
	record(status, target=target, daemon=daemon, reused=reused, who=who)
	_print(f'Browser Use: attach to your {target} {status.replace("_", " ")} (daemon {daemon}).')
