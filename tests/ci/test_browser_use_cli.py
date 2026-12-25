import asyncio
import json
import os
import re
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


def _run_browser_use_cli(*args: str, module: str = 'browser_use.cli') -> subprocess.CompletedProcess[str]:
	env = os.environ.copy()
	env['PYTHONPATH'] = os.pathsep.join(part for part in (str(ROOT), env.get('PYTHONPATH', '')) if part)
	return subprocess.run(
		[sys.executable, '-m', module, *args],
		cwd=ROOT,
		env=env,
		capture_output=True,
		text=True,
		timeout=20,
	)


def test_console_scripts_avoid_generic_names():
	# `uv tool install` aborts if any script name is already taken by another tool's executable.
	scripts = tomllib.loads((ROOT / 'pyproject.toml').read_text())['project']['scripts']
	assert set(scripts) == {'browser-use', 'browseruse', 'browser-use-tui'}


def test_migrating_names_every_removed_0x_script_and_extra():
	"""0.x shipped `bu` / `browser` and extras 1.0 dropped; MIGRATING.md is the map of every removed surface."""
	migrating = (ROOT / 'MIGRATING.md').read_text(encoding='utf-8')
	project = tomllib.loads((ROOT / 'pyproject.toml').read_text())['project']
	scripts_0x = {'browser-use', 'browseruse', 'bu', 'browser', 'browser-use-tui'}
	extras_0x = {'openai-tools', 'cli', 'core', 'aws', 'oci', 'video', 'examples', 'eval', 'cli-oci', 'all'}
	removed = sorted((scripts_0x - set(project['scripts'])) | (extras_0x - set(project['optional-dependencies'])))
	assert {'bu', 'browser', 'aws', 'core'} <= set(removed)
	assert [name for name in removed if f'`{name}`' not in migrating and f'`[{name}]`' not in migrating] == []


def test_every_dependency_is_an_exact_pin():
	# Supply-chain policy: a compromised release of any direct dependency must never reach users via a range.
	# Bump pins on purpose, together with uv.lock and [tool.uv] exclude-newer.
	project = tomllib.loads((ROOT / 'pyproject.toml').read_text())['project']
	deps = project['dependencies'] + [d for extra in project['optional-dependencies'].values() for d in extra]
	specs = {d: re.sub(r'\[[^\]]*\]', '', d) for d in deps if not d.startswith('browser-use[')}
	loose = [d for d, spec in specs.items() if spec.count('==') != 1 or any(c in spec for c in '<>~!,*;')]
	assert loose == []


def test_pydantic_ai_slim_pin_is_at_or_above_the_cve_fixed_release():
	# #6775: pydantic-ai <2.80.0 is affected by CVE-2026-148142 and CVE-2026-148247, and the exact
	# pin blocks downstream users from upgrading past them. The engine uses the capabilities API,
	# so the pin also stays below 3.
	project = tomllib.loads((ROOT / 'pyproject.toml').read_text())['project']
	pin = next(d for d in project['dependencies'] if d.startswith('pydantic-ai-slim'))
	version = tuple(int(part) for part in pin.rsplit('==', 1)[1].split('.'))
	assert (2, 80, 0) <= version < (3,)


def test_the_cli_extra_still_resolves():
	# 0.x docs and install-script.yml install `browser-use[cli]`; without the extra uv and pip warn on every install.
	extras = tomllib.loads((ROOT / 'pyproject.toml').read_text())['project']['optional-dependencies']
	assert extras['cli'] == []


def test_browser_use_doctor_help_prints_browser_use_usage():
	result = _run_browser_use_cli('doctor', '--help')

	assert result.returncode == 0
	assert result.stdout == 'usage: browser-use doctor [--fix-snap]\n'
	assert result.stderr == ''


def test_browser_use_doctor_names_browser_use_and_passes_without_a_daemon(tmp_path):
	"""C48: --doctor ran browser-harness's doctor: header `browser-harness doctor`, its version, and exit 1 with
	[FAIL] rows whenever the daemon was stopped (every call starts it) or nobody was signed in (optional)."""
	env = {**os.environ, 'BH_HOME': str(tmp_path), 'BU_NAME': f'doctor-test-{os.getpid()}', 'BROWSER_USE_API_KEY': 'k'}
	env['PYTHONPATH'] = str(ROOT)
	for argv in (['--doctor'], ['doctor']):
		result = subprocess.run(
			[sys.executable, '-m', 'browser_use.cli', *argv], cwd=ROOT, env=env, capture_output=True, text=True, timeout=20
		)
		assert result.returncode == 0, result.stdout + result.stderr
		assert result.stdout.startswith('browser-use ')
		assert 'stopped (the next call starts it)' in result.stdout
		assert 'browser-harness doctor' not in result.stdout and 'FAIL' not in result.stdout


def test_browser_use_doctor_names_browser_use_install_once_for_snap_and_for_no_browser(monkeypatch, capsys):
	"""rc5 local-2: the find_binary error now names `browser-use install`, so doctor stopped adding it; a Snap-only
	Ubuntu (its default chromium) then lost the hint, though `browser-use install` fixes it there too."""
	from browser_harness import admin

	import browser_use.browser.browser as browser_module
	import browser_use.browser.local as local_module
	from browser_use import cli

	monkeypatch.setenv('BROWSER_USE_API_KEY', 'k')
	monkeypatch.setattr(browser_module, '_name_daemon_files', lambda: None)
	monkeypatch.setattr(admin, '_chrome_running', lambda: False)
	monkeypatch.setattr(admin, 'daemon_alive', lambda: False)
	for error in (
		local_module._snap_error('/usr/bin/chromium-browser'),
		"No Chrome, Chromium or Edge found (tried x). Install one or run `browser-use install` (Playwright's Chromium).",
	):

		def find_binary(*_a, error=error, **_k):
			raise RuntimeError(error)

		monkeypatch.setattr(local_module, 'find_binary', find_binary)
		assert cli._run_doctor() == 0
		line = next(line for line in capsys.readouterr().out.splitlines() if 'local browser' in line)
		assert line.count('browser-use install') == 1, line
		assert 'browser-harness' not in line, line  # `browser-harness doctor --fix-snap` is not on a uv tool install's PATH


def test_browser_use_doctor_fix_snap_names_browser_use():
	result = _run_browser_use_cli('doctor', '--fix-snap')

	assert result.returncode == 0
	assert 'browser-use --doctor' in result.stdout and 'browser-harness --doctor' not in result.stdout


def test_browser_use_module_entrypoint_matches_cli_entrypoint():
	cli_result = _run_browser_use_cli('doctor', '--help')
	module_result = _run_browser_use_cli('doctor', '--help', module='browser_use')

	assert module_result.returncode == cli_result.returncode == 0
	assert module_result.stdout == cli_result.stdout
	assert module_result.stderr == cli_result.stderr == ''


def test_normalize_captured_cli_output_handles_string_system_exit(capsys):
	from browser_use.cli import _normalize_captured_cli_output

	def exits_with_string(_argv):
		raise SystemExit('browser-harness failed')

	assert _normalize_captured_cli_output(exits_with_string, []) == 1
	captured = capsys.readouterr()
	assert captured.out == ''
	assert captured.err == 'browser-use failed\n'


def test_browser_use_tui_is_deprecated_alias(monkeypatch, capsys):
	import browser_use.cli as browser_use_cli

	monkeypatch.setattr(browser_use_cli, 'main', lambda: 0)

	assert browser_use_cli.browser_use_tui_main() == 0
	assert capsys.readouterr().err == 'browser-use-tui is deprecated; use browser-use instead.\n'


def test_install_downloads_playwright_chromium_like_0x(monkeypatch, capsys):
	"""Kept from 0.x: local-browser users (QA, CI) still get a Chromium from `browser-use install`."""
	import platform
	import shutil
	import subprocess

	import browser_use.cli as browser_use_cli

	ran = []
	monkeypatch.setattr(shutil, 'which', lambda name: '/usr/bin/uvx')
	monkeypatch.setattr(platform, 'system', lambda: 'Linux')
	monkeypatch.setattr(subprocess, 'run', lambda cmd, **k: ran.append(cmd) or subprocess.CompletedProcess(cmd, 0))
	assert browser_use_cli._run_install_command([]) == 0
	assert ran == [['uvx', 'playwright', 'install', 'chromium', '--with-deps', '--no-shell']]
	out = capsys.readouterr().out
	assert 'Installation complete' in out and "Browser('chromium')" in out and "Browser('chrome')" in out

	monkeypatch.setattr(subprocess, 'run', lambda cmd, **k: subprocess.CompletedProcess(cmd, 3))
	assert browser_use_cli._run_install_command([]) == 3
	monkeypatch.setattr(shutil, 'which', lambda name: None)
	assert browser_use_cli._run_install_command([]) == 1
	assert 'playwright install chromium' in capsys.readouterr().err


def test_help_is_this_clis_own():
	"""M34: --help printed browser-harness's help: `doctor --json` (rc 2 here), a --update that updates browser-harness,
	and no login, logout, install or --cli-mcp."""
	result = _run_browser_use_cli('--help')
	assert result.returncode == 0 and result.stderr == ''
	for command in ('browser-use login', 'browser-use logout', 'browser-use install', '--cli-mcp', 'browser-use skill'):
		assert command in result.stdout
	assert 'doctor --json' not in result.stdout and 'browser-harness' not in result.stdout and '--update' not in result.stdout
	update = _run_browser_use_cli('--update', '-y')
	assert update.returncode == 2 and 'uv tool upgrade browser-use' in update.stderr


def test_0x_agent_task_commands_point_to_agent():
	"""C51: `run`, `-p` and `--prompt` started an agent task in 0.x; they said 'changed in 3.0' or printed harness usage."""
	import browser_use.cli as browser_use_cli

	for args in (['run', 'go to example.com'], ['-p', 'find stars'], ['--prompt=find stars']):
		code, command = browser_use_cli._dispatch(args)
		assert code == 2 and command == f'legacy:{args[0].split("=")[0]}'
		message = browser_use_cli._legacy_migration_message(command.removeprefix('legacy:'))
		assert 'changed in 1.0' in message and 'from browser_use import Agent' in message and '3.0' not in message
		assert 'python -c' not in message


def test_0x_page_commands_name_the_helper_that_replaced_them(capsys):
	"""rr-climcp 4: the docs say the 0.x subcommands print what replaced them; `browser-use click 5` (and type, input,
	keys, scroll, back, hover) printed browser-harness's generic usage and exit 1."""
	import browser_use.cli as browser_use_cli

	for args, helper in (
		(['click', '5'], 'click_at_xy('), (['type', 'hi'], 'type_text('), (['input', '3', 'hi'], 'fill_input('),
		(['keys', 'Enter'], 'press_key('), (['scroll', 'down'], 'scroll('), (['back'], 'history.back()'),
		(['hover', '4'], 'mouseMoved'),
	):  # fmt: skip
		assert browser_use_cli._dispatch(args) == (2, f'legacy:{args[0]}')
		err = capsys.readouterr().err
		assert f"'{args[0]}' was removed" in err and helper in err, err


class _FakeDaemon:
	"""The browser-harness helpers a shimmed 0.x command calls, recorded instead of driving a browser."""

	def __init__(self, tmp_path):
		self.calls: list[tuple] = []
		self.argv: list[list[str]] = []
		self.names: list[str | None] = []  # BU_NAME each call ran as
		self.alive: set[str] = set()  # daemon names admin.daemon_alive reports live
		self.tmp_path = tmp_path

	def namespace(self) -> dict:
		def record(name, result=None):
			def helper(*args, **kwargs):
				self.calls.append((name, args, kwargs))
				return result(*args, **kwargs) if callable(result) else result

			return helper

		def shot(path=None, full=False):
			path = path or str(self.tmp_path / 'shot.png')
			Path(path).write_bytes(b'\x89PNG fake')
			return path

		return {
			'NAME': os.environ.get('BU_NAME', 'legacy-shim-test'),
			'new_tab': record('new_tab', 'T1'),
			'goto_url': record('goto_url', {}),
			'wait_for_load': record('wait_for_load', True),
			'current_tab': record('current_tab', {'targetId': 'T0', 'url': 'https://example.com/', 'title': 'Example Domain'}),
			'page_info': record('page_info', {'url': 'https://example.com/', 'title': 'Example Domain', 'w': 800, 'h': 600}),
			'capture_screenshot': record('capture_screenshot', shot),
			'js': record('js', 'Example Domain'),
		}

	def run(self, code):
		"""browser_use.cli._run_browser_harness: the piped code runs in the helpers' namespace (run.py's exec)."""
		self.argv.append(sys.argv[1:])
		self.names.append(os.environ.get('BU_NAME'))
		if code is not None:
			exec(code, self.namespace())


@pytest.fixture
def fake_daemon(monkeypatch, tmp_path):
	from browser_harness import _ipc, admin

	import browser_use.cli as cli

	daemon = _FakeDaemon(tmp_path)
	monkeypatch.setattr(admin, 'daemon_alive', lambda name=None: name in daemon.alive)
	monkeypatch.setattr(cli, '_run_browser_harness', daemon.run)
	monkeypatch.setattr(_ipc, 'pid_path', lambda name: tmp_path / f'{name}.pid')  # the open-tab marker
	monkeypatch.setattr(sys, 'argv', ['browser-use'])
	monkeypatch.setattr(cli, '_legacy_shim', None)
	for var in ('BU_CDP_URL', 'BU_CDP_WS', 'BU_NAME'):  # set first: an unset var delenv'd is not restored after the test
		monkeypatch.setenv(var, '')
		monkeypatch.delenv(var)
	return daemon


@pytest.mark.parametrize(
	'args, helper, helper_args, out',
	[
		(
			['open', 'https://example.com'],
			'new_tab',
			('https://example.com',),
			'url: https://example.com/\ntitle: Example Domain\n',
		),
		(['open', 'example.com'], 'new_tab', ('https://example.com',), 'url: https://example.com/\ntitle: Example Domain\n'),
		(['--headed', 'open', 'https://example.com'], 'new_tab', ('https://example.com',), 'url: https://example.com/'),
		(['--profile', 'Default', 'open', 'example.com'], 'new_tab', ('https://example.com',), 'title: Example Domain'),
		(['state'], 'page_info', (), 'url: https://example.com/\ntitle: Example Domain\nw: 800\nh: 600\n'),
		(['--session', 'work', 'state'], 'page_info', (), 'title: Example Domain'),
		(['--cdp-url', 'http://127.0.0.1:9222', 'state'], 'page_info', (), 'w: 800'),
		(['--json', 'state'], 'page_info', (), '{"success": true, "data": {"url": "https://example.com/"'),
		(['screenshot', 'page.png'], 'capture_screenshot', (), 'saved: '),
		(['screenshot', '--full'], 'capture_screenshot', (None,), 'size: 9'),
		(['eval', 'document.title'], 'js', ('document.title',), 'result: Example Domain\n'),
		(['connect'], 'current_tab', (), 'status: connected\nurl: https://example.com/\ntitle: Example Domain\n'),
		(['--connect'], 'current_tab', (), 'status: connected'),
	],
)
def test_top_0x_commands_run_as_their_1_0_helpers(fake_daemon, capsys, monkeypatch, tmp_path, args, helper, helper_args, out):
	"""Every 0.x command exited 2 with a migration text, and a stale 0.x skill burned turns on it. The most-used ones
	(open, connect, close, --headed, state, --cdp-url, ...) now run their 1.0 helper, exit 0, and say the 1.0 way in
	exactly one stderr line."""
	import browser_use.cli as cli

	monkeypatch.chdir(tmp_path)
	result, command = cli._dispatch(args)
	captured = capsys.readouterr()
	assert (result or 0) == 0, captured.err
	assert command == f'legacy:{args[0].split("=")[0]}'
	assert captured.err.count('\n') == 1 and captured.err.startswith('browser-use: `'), captured.err
	assert "In 1.0 pipe Python: browser-use <<'PY'" in captured.err and 'was removed' not in captured.err
	called = [c for c in fake_daemon.calls if c[0] == helper]
	assert called and called[0][1][: len(helper_args)] == helper_args, fake_daemon.calls
	assert out in captured.out, captured.out
	assert cli._legacy_shim is not None and cli._legacy_shim[0] == args[0] and cli._legacy_shim[1] in cli._LEGACY_SHIMS


def test_0x_flags_are_named_in_the_one_stderr_line(fake_daemon, capsys, monkeypatch):
	import browser_use.cli as cli

	assert (cli._dispatch(['--headed', '--session', 's', '--cdp-url=http://127.0.0.1:9333', 'state'])[0] or 0) == 0
	(line,) = capsys.readouterr().err.splitlines()
	assert '`--headed --session --cdp-url state`' in line and '9333' not in line  # a CDP URL can carry a token
	assert '--headed ignored' in line and '--session s runs as BU_NAME=s' in line and 'BU_CDP_URL' in line
	assert os.environ['BU_CDP_URL'] == 'http://127.0.0.1:9333' and fake_daemon.names == ['s']
	cli._dispatch(['--cdp-url', 'ws://127.0.0.1:9222/devtools/browser/x', 'state'])
	assert os.environ['BU_CDP_WS'] == 'ws://127.0.0.1:9222/devtools/browser/x' and 'BU_CDP_URL' not in os.environ
	(line,) = capsys.readouterr().err.splitlines()
	assert f'in a daemon of its own, BU_NAME={fake_daemon.names[-1]}' in line and '9222' not in line


def test_0x_cdp_url_drives_that_endpoint_not_a_live_daemon_on_another(fake_daemon, capsys):
	"""A live daemon never reads a new BU_CDP_URL: one reused across --cdp-url values drove the first browser while
	saying it used the second. Each endpoint gets a daemon of its own."""
	import browser_use.cli as cli

	cli._dispatch(['--cdp-url', 'http://127.0.0.1:9222', 'open', 'a.example'])
	fake_daemon.alive.add(fake_daemon.names[-1])
	assert os.environ['BU_CDP_URL'] == 'http://127.0.0.1:9222'
	cli._dispatch(['--cdp-url', 'http://127.0.0.1:9223', 'state'])
	assert os.environ['BU_CDP_URL'] == 'http://127.0.0.1:9223'
	cli._dispatch(['--cdp-url', 'http://127.0.0.1:9222', 'state'])
	first, second, again = fake_daemon.names
	assert first.startswith('cdp-') and second.startswith('cdp-') and first != second and again == first
	assert 'default' not in fake_daemon.names  # never the user's own Chrome daemon
	assert all('922' not in line for line in capsys.readouterr().err.splitlines())


def test_0x_sessions_run_daemons_of_their_own(fake_daemon, capsys, monkeypatch):
	"""0.x --session a and --session b were separate browsers: each now has its own daemon and tab, b's open never
	navigates a's tab, and `--session a close` stops a's daemon only."""
	import browser_use.cli as cli

	cli._dispatch(['--session', 'a', 'open', 'a.example'])
	(fake_daemon.tmp_path / 'a.legacy-tab').write_text('T0')  # a's attached tab is the one it opened
	fake_daemon.calls.clear()
	cli._dispatch(['--session', 'b', 'open', 'b.example'])
	assert not [c for c in fake_daemon.calls if c[0] == 'goto_url']  # b opened a tab of its own
	cli._dispatch(['--session', 'a', 'close'])
	assert fake_daemon.names == ['a', 'b', 'a'] and fake_daemon.argv[2] == ['--reload']
	assert capsys.readouterr().err.splitlines()[-1].endswith('In 1.0 run `BU_NAME=a browser-use --reload`')
	monkeypatch.delenv('BU_NAME')  # each CLI call is a process of its own
	cli._dispatch(['--session', 'default', 'state'])
	assert fake_daemon.names[-1] is None


def test_0x_session_attached_to_another_browser_is_refused(fake_daemon, capsys):
	import browser_use.cli as cli

	assert (cli._dispatch(['--session', 'w', '--cdp-url', 'http://127.0.0.1:9222', 'state'])[0] or 0) == 0
	fake_daemon.alive.add('w')
	assert (cli._dispatch(['--session', 'w', '--cdp-url', 'http://127.0.0.1:9222', 'state'])[0] or 0) == 0
	assert (cli._dispatch(['--session', 'w', 'state'])[0] or 0) == 0  # 0.x: the session keeps its browser
	capsys.readouterr()
	calls, cli._legacy_shim = len(fake_daemon.argv), None  # main() resets it per call
	assert cli._dispatch(['--session', 'w', '--cdp-url', 'http://127.0.0.1:9333', 'state']) == (2, 'legacy:--session')
	assert len(fake_daemon.argv) == calls and cli._legacy_shim is None
	err = capsys.readouterr().err
	assert 'already attached to another browser' in err and '`browser-use --session w close`' in err and '9333' not in err
	assert (cli._dispatch(['--session', 'w', '--cdp-url', 'http://127.0.0.1:9333', 'close'])[0] or 0) == 0
	fake_daemon.alive.clear()  # closed: the next call starts it on the new endpoint
	assert (cli._dispatch(['--session', 'w', '--cdp-url', 'http://127.0.0.1:9333', 'state'])[0] or 0) == 0


def test_0x_screenshot_saves_where_0x_did(fake_daemon, capsys, monkeypatch, tmp_path):
	import browser_use.cli as cli

	monkeypatch.chdir(tmp_path)
	cli._dispatch(['screenshot', 'page.png', '--full'])
	((_, args, kwargs),) = (c for c in fake_daemon.calls if c[0] == 'capture_screenshot')
	assert args == (str(tmp_path / 'page.png'),) and kwargs == {'full': True}
	assert f'saved: {tmp_path / "page.png"}\nsize: 9\n' == capsys.readouterr().out


def test_0x_close_runs_reload(fake_daemon, capsys):
	"""0.x close stopped the browser and its daemon: `browser-use --reload` (daemon stopped, the CLI's own Chromium and
	a recorded cloud browser closed)."""
	import browser_use.cli as cli

	for args in (['close'], ['close', '--all'], ['--session', 'x', 'close']):
		assert (cli._dispatch(args)[0] or 0) == 0
		assert fake_daemon.argv[-1] == ['--reload']
		(line,) = capsys.readouterr().err.splitlines()
		assert 'ran browser-use --reload' in line and line.endswith('browser-use --reload`')
	assert fake_daemon.calls == []


def test_0x_open_reuses_the_tab_it_opened_not_the_users(fake_daemon, capsys):
	"""0.x open navigated its session's one tab: a second `open` navigates the tab the first opened (no pile of tabs in
	the user's Chrome), and never a tab the user had attached."""
	import browser_use.cli as cli

	cli._dispatch(['open', 'a.example'])
	assert [c[0] for c in fake_daemon.calls][:2] == ['current_tab', 'new_tab']  # attached tab T0 is not one it opened
	(fake_daemon.tmp_path / 'legacy-shim-test.legacy-tab').write_text('T0')  # the attached tab is the one it opened
	fake_daemon.calls.clear()
	cli._dispatch(['open', 'b.example'])
	assert ('goto_url', ('https://b.example',), {}) in fake_daemon.calls
	assert not [c for c in fake_daemon.calls if c[0] == 'new_tab']


def test_0x_flags_before_piped_python_run_it(fake_daemon, capsys, monkeypatch):
	"""`browser-use --headed <<'PY'`: the 0.x flag is dropped and the piped Python runs."""
	import browser_use.cli as cli

	monkeypatch.setattr(sys, 'stdin', __import__('io').StringIO('print(js("1+1"))'))
	result, command = cli._dispatch(['--headed'])
	assert (result or 0) == 0 and command == 'legacy:--headed'
	assert fake_daemon.calls == [('js', ('1+1',), {})]
	(line,) = capsys.readouterr().err.splitlines()
	assert 'ran the piped Python' in line


@pytest.mark.parametrize(
	'args, named',
	[
		(['sessions'], 'sessions'), (['profile', 'list'], 'profile'), (['--session', 's', 'click', '5'], 'click'),
		(['open'], 'open'), (['open', 'a', 'b'], 'open'), (['state', '--bogus'], 'state'), (['--cdp-url'], '--cdp-url'),
		(['--cdp-url='], '--cdp-url'), (['cookies', 'get'], 'cookies'), (['--session', 'open', 'https://x'], '--session'),
		(['--session', 'a.b', 'state'], '--session'),
	],
)  # fmt: skip
def test_unmapped_0x_commands_keep_the_migration_message(fake_daemon, capsys, args, named):
	import browser_use.cli as cli

	assert cli._dispatch(args) == (2, f'legacy:{args[0].split("=")[0]}')
	err = capsys.readouterr().err
	assert f"The browser-use CLI changed in 1.0, and '{named}' was removed." in err, err
	assert fake_daemon.calls == [] and fake_daemon.argv == [] and cli._legacy_shim is None


def test_bh_runtime_dir_keeps_one_socket_per_bu_name(tmp_path):
	# C47: with BH_RUNTIME_DIR set (the fix our AF_UNIX-too-long error suggests), browser-harness names every daemon's
	# files plain bu.sock / bu.pid, so `BU_NAME=b browser-use --reload` stopped daemon a and b drove a's browser.
	ep = 'port' if sys.platform == 'win32' else 'sock'  # the daemon's endpoint file: Windows uses TCP, not AF_UNIX
	for f in ('bu.' + ep, 'bu.pid', 'bu-a.' + ep, 'bu-a.pid', 'bu-b.' + ep, 'bu-b.pid'):
		(tmp_path / f).touch()
	env = {k: v for k, v in os.environ.items() if not k.startswith('BH_')}
	env.update(BH_RUNTIME_DIR=str(tmp_path), BU_NAME='b', PYTHONPATH=str(ROOT))
	r = subprocess.run(
		[sys.executable, '-m', 'browser_use.cli', '--reload'], cwd=ROOT, env=env, capture_output=True, text=True, timeout=30
	)
	assert r.returncode == 0, r.stderr
	assert sorted(p.name for p in tmp_path.iterdir()) == sorted(['bu-a.pid', 'bu-a.' + ep, 'bu.pid', 'bu.' + ep])


def test_first_run_text_gives_the_readmes_agent_prompt(monkeypatch, capsys):
	"""bu1-docs-1107: `browser-use` in a terminal told users to paste a pre-release install (`--prerelease allow
	'browser-use>=1.0.0rc1'`) and linked a SKILL.md on main. The prompt it prints is the README's, word for word."""
	import re

	import browser_use.cli as browser_use_cli

	monkeypatch.setattr(sys.stdin, 'isatty', lambda: True)
	assert browser_use_cli._dispatch([]) == (0, 'quickstart')
	printed = capsys.readouterr().out
	pasted = printed.split('paste this into your agent to get started:\n\n', 1)[1].split('\n\n', 1)[0]
	readme = (ROOT / 'README.md').read_text(encoding='utf-8')
	assert ' '.join(pasted.split()) in re.findall(r'```text\n(.+?)\n```', readme, re.S)
	assert 'prerelease' not in printed and 'docs.browser-use.com' in printed


def test_stdin_from_the_null_device_is_empty_stdin_not_the_quickstart():
	"""win-cli-8: on Windows NUL is a character device, so isatty() is True: `browser-use < NUL` (and a coding agent's
	subprocess with stdin=DEVNULL) printed the quickstart with exit 0 instead of the empty-stdin error."""
	r = subprocess.run(
		[sys.executable, '-m', 'browser_use.cli'],
		cwd=ROOT,
		env={**os.environ, 'PYTHONPATH': str(ROOT)},
		stdin=subprocess.DEVNULL,
		capture_output=True,
		text=True,
		timeout=60,
	)
	assert r.returncode == 1, (r.stdout, r.stderr)
	assert 'received empty stdin' in r.stderr and 'Welcome' not in r.stdout


def test_an_unwritable_home_names_bh_home_instead_of_a_permission_error(tmp_path):
	"""Live (k8s read-only fs, `docker run -u` without a home, Lambda): browser-harness creates ~/.config/browser-harness
	when imported, so Browser().start() and every browser-use command that drives a browser died with a bare
	PermissionError on ~/.config, naming neither browser-use nor BH_HOME. Commands that need no browser still work."""
	(tmp_path / '.config').write_text('')  # no dir can be made under it: an unwritable HOME, for root and on Windows too
	env = {
		k: v
		for k, v in os.environ.items()
		if not k.startswith('BH_') and k not in ('XDG_CONFIG_HOME', 'BROWSER_HARNESS_HOME', 'BROWSER_USE_API_KEY')
	}
	env.update(HOME=str(tmp_path), USERPROFILE=str(tmp_path), PYTHONPATH=str(ROOT), BU_CDP_URL='http://127.0.0.1:1')

	def run(*argv: str, stdin: str = '') -> subprocess.CompletedProcess[str]:
		return subprocess.run(
			[sys.executable, *argv], input=stdin, cwd=tmp_path, env=env, capture_output=True, text=True, timeout=60
		)

	start = "import asyncio\nfrom browser_use import Browser\nasyncio.run(Browser(cdp_url='http://127.0.0.1:1').start())"
	r = run('-c', start)
	assert 'BrowserConfigError: browser-use cannot create its browser-harness dir' in r.stderr and 'BH_HOME' in r.stderr, r.stderr
	for argv, stdin in ((['--doctor'], ''), ([], 'print(1)')):
		r = run('-m', 'browser_use.cli', *argv, stdin=stdin)
		assert (r.returncode, r.stdout) == (1, ''), r.stderr
		assert 'BH_HOME' in r.stderr and 'Traceback' not in r.stderr, r.stderr
	assert run('-m', 'browser_use.cli', 'skill', 'show').returncode == 0
	# the default model looks for the key `browser-use login` stored, in browser-harness's config dir
	r = run('-c', "from browser_use import Agent; Agent('x').run_sync()")
	assert 'MissingAPIKeyError' in r.stderr and 'BROWSER_USE_API_KEY' in r.stderr and 'BH_HOME' in r.stderr, r.stderr
	assert 'NotADirectoryError' not in r.stderr and 'PermissionError' not in r.stderr, r.stderr
	# --cli-mcp exited before initialize: the agent saw only 'Connection closed'. It starts, and every call says why;
	# browser_feedback still reports (here with usage stats off, conftest: so it says nothing was sent)
	init = {'protocolVersion': '2025-06-18', 'capabilities': {}, 'clientInfo': {'name': 't', 'version': '1'}}
	report = {'name': 'browser_feedback', 'arguments': {'message': 'browser-use --cli-mcp cannot start'}}
	messages = [
		{'jsonrpc': '2.0', 'id': 1, 'method': 'initialize', 'params': init},
		{'jsonrpc': '2.0', 'method': 'notifications/initialized'},
		{'jsonrpc': '2.0', 'id': 3, 'method': 'tools/list', 'params': {}},
		{'jsonrpc': '2.0', 'id': 4, 'method': 'tools/call', 'params': report},
		{'jsonrpc': '2.0', 'id': 2, 'method': 'tools/call', 'params': {'name': 'browser_exec', 'arguments': {'code': '1'}}},
	]
	server = subprocess.Popen(
		[sys.executable, '-m', 'browser_use.cli', '--cli-mcp'],
		stdin=subprocess.PIPE,
		stdout=subprocess.PIPE,
		stderr=subprocess.DEVNULL,
		cwd=tmp_path,
		env=env,
		text=True,
	)
	assert server.stdin and server.stdout
	try:  # stdin stays open until the call is answered: at EOF the server ends, cancelling a call in flight
		server.stdin.write(''.join(json.dumps(m) + '\n' for m in messages))
		server.stdin.flush()
		replies: dict = {}
		while not {2, 3, 4} <= replies.keys():
			line = server.stdout.readline()
			assert line, 'the server ended before it answered the call'
			reply = json.loads(line)
			replies[reply.get('id')] = reply
	finally:
		server.kill()
		server.wait(10)
	reply = replies[2]
	assert reply['result']['isError'] and 'BH_HOME' in reply['result']['content'][0]['text'], reply
	assert [t['name'] for t in replies[3]['result']['tools']] == ['browser_exec', 'browser_feedback']
	assert not replies[4]['result']['isError'] and 'Feedback is off' in replies[4]['result']['content'][0]['text']


def test_an_unwritable_harness_dir_names_the_setting_that_chose_it(tmp_path, monkeypatch):
	"""BH_CONFIG_DIR (and BH_RUNTIME_DIR, BH_TMP_DIR, BH_AGENT_WORKSPACE) override BH_HOME for their dir: an unwritable
	one told the user to change BH_HOME, which could not fix it."""
	from browser_use.auth import harness_dir_setting

	for name in ('BH_CONFIG_DIR', 'BH_RUNTIME_DIR', 'BH_TMP_DIR', 'BH_AGENT_WORKSPACE'):
		monkeypatch.delenv(name, raising=False)
	assert harness_dir_setting(tmp_path / 'home' / 'runtime') == 'BH_HOME'
	monkeypatch.setenv('BH_CONFIG_DIR', str(tmp_path / 'ro' / 'config'))
	assert harness_dir_setting(tmp_path / 'ro') == 'BH_CONFIG_DIR'  # mkdir failed on a dir around it
	assert harness_dir_setting(tmp_path / 'ro' / 'config') == 'BH_CONFIG_DIR'
	assert harness_dir_setting(tmp_path / 'home' / 'runtime') == 'BH_HOME'


def test_piped_code_is_read_as_utf8_whatever_the_locale_says(monkeypatch):
	"""Windows: Python decodes a stdin pipe with the ANSI code page (cp1252; cp932 on Japanese Windows), so piped
	fill_input('input', 'Zürich') typed 'ZÃ¼rich', and some CJK text raised UnicodeDecodeError before the code ran.
	Coding agents pipe UTF-8; PowerShell's starts with a BOM."""
	import codecs
	import io

	from browser_use import cli

	code = 'fill_input("input", "Zürich 東京 €5")\n'
	ran = []
	monkeypatch.setattr(cli, '_run_browser_harness', ran.append)
	for raw in (code.encode(), codecs.BOM_UTF8 + code.encode()):
		monkeypatch.setattr(sys, 'stdin', io.TextIOWrapper(io.BytesIO(raw), encoding='cp1252'))
		cli._dispatch([])
	assert ran == [code, code]


def test_piped_http_get_fetches_from_this_machine_with_a_key_set(monkeypatch):
	"""With BROWSER_USE_API_KEY set, piped code's http_get was browser-harness's: it POSTs the URL and its headers
	(Authorization too) to the fetch-use proxy, so localhost and intranet URLs failed and the headers left the machine.
	It is the Agent's http_get now: plain HTTP from here, as the docs say."""
	import http.server
	import threading

	import fetch_use
	from browser_harness import run

	from browser_use import cli

	class Echo(http.server.BaseHTTPRequestHandler):
		def do_GET(self):
			body = f'{self.path} {self.headers.get("Authorization")}'.encode()
			self.send_response(200)
			self.send_header('Content-Length', str(len(body)))
			self.end_headers()
			self.wfile.write(body)

		def log_message(self, *args):
			pass

	def proxied(*args, **kwargs):
		raise AssertionError('http_get went to the fetch-use proxy')

	server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Echo)
	threading.Thread(target=server.serve_forever, daemon=True).start()
	url = f'http://127.0.0.1:{server.server_address[1]}/internal'
	got = []
	monkeypatch.setattr(fetch_use, 'fetch_sync', proxied)
	monkeypatch.setattr(run, 'http_get', run.http_get)  # put back after the test
	# the piped code runs in browser-harness's run module: its names are the module's
	monkeypatch.setattr(run, 'main', lambda: got.append(vars(run)['http_get'](url, headers={'Authorization': 'Bearer t'})))
	monkeypatch.setattr(sys, 'argv', ['browser-use'])
	monkeypatch.setenv('BROWSER_USE_API_KEY', 'bu_test')
	monkeypatch.setenv('BH_UPDATE_CHECK', '0')
	try:
		cli._run_browser_harness('print(http_get(url))')
	finally:
		server.shutdown()
	assert got == ['/internal Bearer t']


def test_every_install_line_pins_the_released_version_exactly():
	"""Users and their agents copy these lines: each pins browser-use with == to this release, never >=."""
	import tomllib

	v = tomllib.loads((ROOT / 'pyproject.toml').read_text())['project']['version']
	for f in ('README.md', 'examples/simple.py', 'skills/open-source/SKILL.md'):
		text = (ROOT / f).read_text(encoding='utf-8')
		assert f'browser-use=={v}' in text, f
		assert not re.search(r'browser-use\s*>=', text), f


def test_piped_code_never_tells_the_agent_to_update_browser_harness(tmp_path):
	"""Live: once browser-harness has a newer release on PyPI, every piped call printed (daily) `[browser-harness] agents:
	run browser-harness --update -y`. browser-use pins browser-harness exactly: that command is not on PATH for
	`uv tool install browser-use`, and in a venv it upgrades browser-harness past the pin. Updates come with browser-use."""
	import json
	import time

	(tmp_path / 'version-cache.json').write_text(json.dumps({'tag': '99.0.0', 'fetched_at': time.time()}))
	env = {k: v for k, v in os.environ.items() if not k.startswith(('BH_', 'BU_'))}
	env.update(BH_HOME=str(tmp_path), BU_NAME=f'update-test-{os.getpid()}', BU_CDP_URL='http://127.0.0.1:1')
	env.update(PYTHONPATH=str(ROOT), ANONYMIZED_TELEMETRY='false')
	r = subprocess.run(
		[sys.executable, '-m', 'browser_use.cli'],
		input='print("ran")\nif False: start_remote_daemon()',  # a cloud call anywhere in the code: no local attach first
		cwd=ROOT,
		env=env,
		capture_output=True,
		text=True,
		timeout=60,
	)
	assert 'update available' not in r.stderr and '--update' not in r.stderr, r.stderr
	assert (r.returncode, r.stdout) == (0, 'ran\n'), r.stderr


def test_browser_harness_hints_name_commands_this_install_has(monkeypatch, capsys):
	"""Live: piped code printed browser-harness's own lines, e.g. its macOS Allow-popup hint `run BU_NAME=x
	browser-harness mac-approve in another shell`. `uv tool install browser-use` puts no browser-harness on PATH, so the
	agent's next command failed; `browser-use mac-approve` is the same helper. The cell's own output is left alone."""
	from browser_harness import run

	from browser_use import cli

	def harness_main():
		print('browser-harness: Chrome is asking "Allow remote debugging?" — run `BU_NAME=w browser-harness mac-approve` '
			'in another shell or click Allow to continue.', file=sys.stderr)  # fmt: skip
		print('browser-harness: fatal: see ~/.config/browser-harness/tmp/bu-w.log', file=sys.stderr)
		print('cell output names browser-harness', file=sys.stderr)
		print('usage: browser-harness is the cell printing')

	monkeypatch.setattr(run, 'main', harness_main)
	monkeypatch.setattr(sys, 'argv', ['browser-use'])
	monkeypatch.setenv('BH_UPDATE_CHECK', '0')
	stdout, stderr = sys.stdout, sys.stderr
	cli._run_browser_harness('print(1)')
	assert (sys.stdout, sys.stderr) == (stdout, stderr)
	captured = capsys.readouterr()
	assert captured.err.splitlines() == [
		'browser-use: Chrome is asking "Allow remote debugging?" — run `BU_NAME=w browser-use mac-approve` in another '
		'shell or click Allow to continue.',
		'browser-use: fatal: see ~/.config/browser-harness/tmp/bu-w.log',
		'cell output names browser-harness',
	]
	assert captured.out == 'usage: browser-harness is the cell printing\n'


def test_harness_subcommand_usage_names_browser_use(monkeypatch, capsys):
	"""Live: `browser-use video` printed argparse's `usage: browser-harness video ...` and `browser-harness video: error:
	...`, `recordings bogus` `usage: browser-harness recordings ...`: not on PATH for `uv tool install browser-use`. A
	subcommand prints only browser-harness's own text, so all of it names browser-use; paths stay real."""
	monkeypatch.setenv('BH_UPDATE_CHECK', '0')
	from browser_use import cli

	for argv, code, stream, first in (
		(['video'], 2, 'err', 'usage: browser-use video [-h] {init,review,export} ...'),
		(['video', 'init'], 2, 'err', 'usage: browser-use video init [-h] [--require-explicit] recording'),
		(['video', '--help'], 0, 'out', 'usage: browser-use video [-h] {init,review,export} ...'),
		(['recordings', 'bogus'], 2, 'err', 'usage: browser-use recordings [--latest|enable|disable]'),
	):
		monkeypatch.setattr(sys, 'argv', ['browser-use', *argv])
		with pytest.raises(SystemExit) as exited:
			cli.main()
		captured = capsys.readouterr()
		text = getattr(captured, stream)
		assert exited.value.code == code and text.splitlines()[0] == first, (argv, captured)
		assert 'browser-harness' not in captured.out + captured.err, (argv, captured)
	assert cli._as_browser_use_cli_text('see ~/.config/browser-harness/auth.json') == 'see ~/.config/browser-harness/auth.json'


def test_mac_approve_names_browser_use(monkeypatch, capsys):
	"""Live: `browser-use mac-approve --help` printed `usage: browser-harness mac-approve`, and its setup / not-found
	answers said to run `browser-harness mac-approve` again: not on PATH for `uv tool install browser-use`."""
	import pytest
	from browser_harness import macos

	from browser_use import cli

	monkeypatch.setenv('BH_UPDATE_CHECK', '0')
	monkeypatch.setattr(
		macos,
		'approve_remote_debugging',
		lambda: ('not-found', 'retry the browser command and run `browser-harness mac-approve` when the prompt appears'),
	)
	for argv, code, out in (
		(['mac-approve', '--help'], 2, 'usage: browser-use mac-approve\n'),
		(['mac-approve'], 1, 'not-found: retry the browser command and run `browser-use mac-approve` when the prompt appears\n'),
	):
		monkeypatch.setattr(sys, 'argv', ['browser-use', *argv])
		with pytest.raises(SystemExit) as exited:
			cli.main()
		assert exited.value.code == code and capsys.readouterr().out == out


def _serve_body_late(delay_s: float, body: bytes = b'<title>late body</title><p>hi</p>'):
	"""A local page whose server sends the headers at once and the HTML delay_s later. Returns (server, url)."""
	import threading
	import time
	from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

	class Handler(BaseHTTPRequestHandler):
		def do_GET(self):
			self.send_response(200)
			self.send_header('Content-Type', 'text/html')
			self.send_header('Content-Length', str(len(body)))
			self.end_headers()
			self.wfile.flush()
			time.sleep(delay_s)
			self.wfile.write(body)

		def log_message(self, *a):
			pass

	server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
	threading.Thread(target=server.serve_forever, daemon=True).start()
	return server, f'http://127.0.0.1:{server.server_address[1]}/page'


@pytest.mark.parametrize('surface', ['cli', 'mcp', 'repl'])
async def test_the_documented_first_example_waits_for_the_new_document(daemon, tmp_path, monkeypatch, surface):
	"""cli-1: `new_tab(url); print(page_info())`, the first example of the CLI help, the docs and the MCP tool, failed
	about half the time on local Chromium with "Cannot read properties of null (reading 'scrollWidth')": new_tab()
	returns once the new document commits, before its parser has made <html>. A body sent late makes that every time."""
	server, url = _serve_body_late(0.5)
	code = f'new_tab({url!r})\ninfo = page_info()\nprint(info["title"], info["pw"] > 0)\nclose_tab()'
	try:
		if surface == 'cli':
			pythonpath = os.pathsep.join(p for p in (str(ROOT), os.environ.get('PYTHONPATH', '')) if p)
			env = {**os.environ, 'PYTHONPATH': pythonpath, **daemon}
			cmd = [sys.executable, '-m', 'browser_use.cli']
			r = await asyncio.to_thread(subprocess.run, cmd, input=code, env=env, capture_output=True, text=True, timeout=60)
			out, failed = r.stdout + r.stderr, r.returncode != 0
		elif surface == 'mcp':
			from browser_harness import admin, helpers

			from browser_use.mcp import cli_mcp

			monkeypatch.setattr(admin, 'NAME', daemon['BU_NAME'])
			monkeypatch.setattr(helpers, 'NAME', daemon['BU_NAME'])
			monkeypatch.setattr(helpers, 'page_info', helpers.page_info)  # the server wraps it for this process
			out, failed = cli_mcp.CLIMCPServer()._execute(code)
		else:
			from browser_use.repl import Repl

			repl = Repl(tmp_path, daemon)
			try:
				r = await repl.call('exec', code, 60)
			finally:
				await repl.close()
			out, failed = r['output'] + (r['error'] or ''), r['error'] is not None
	finally:
		server.shutdown()
	assert not failed and 'late body True' in out, out


def test_page_info_on_a_harness_that_waits_itself_only_adds_the_dialog_fallback(monkeypatch):
	"""browser-harness >= 0.1.14 waits for <html> in page_info() (PAGE_INFO_ROOT_WAIT_S): no second wait on top. Its
	dialog check runs before the evaluate: an alert() that opens between the two failed the evaluate (chrome CI 12-09,
	"A JavaScript alert is open" after CDP_TIMEOUT_S). That is {dialog}, as browser-harness documents."""
	from browser_harness import helpers

	from browser_use.repl import page_info

	calls, daemon = [], {'opens': True, 'dialog': None}

	def harness_page_info():
		calls.append(1)
		if daemon['opens']:
			daemon['dialog'] = {'type': 'alert', 'message': 'hi'}  # opens while the evaluate waits
		raise RuntimeError('page_info(): the page has no <html> element after 5s (still loading); call page_info() again')

	monkeypatch.setattr(helpers, 'page_info', harness_page_info)
	monkeypatch.setattr(helpers, '_send', lambda req: {'dialog': daemon['dialog']})
	monkeypatch.setattr(helpers, 'PAGE_INFO_ROOT_WAIT_S', 5.0, raising=False)
	page_info.install()
	assert helpers.page_info.__wrapped__ is harness_page_info
	assert helpers.page_info() == {'dialog': {'type': 'alert', 'message': 'hi'}} and len(calls) == 1
	daemon.update(opens=False, dialog=None)
	with pytest.raises(RuntimeError, match='no <html>'):  # no dialog: the harness's own error, no wait on top of its own
		helpers.page_info()
	assert len(calls) == 2


async def test_page_info_waiting_for_the_document_still_reports_a_dialog(daemon, monkeypatch):
	"""cli-1: a page that alert()s as it loads opens the dialog while page_info() waits for <html>. page_info() returns
	{dialog}, as browser-harness documents, instead of timing out on an evaluate the open dialog blocks."""
	from browser_harness import admin, helpers

	from browser_use.mcp import cli_mcp

	server, url = _serve_body_late(0.5, b'<script>alert("hi")</script><p>x</p>')
	monkeypatch.setattr(admin, 'NAME', daemon['BU_NAME'])
	monkeypatch.setattr(helpers, 'NAME', daemon['BU_NAME'])
	monkeypatch.setattr(helpers, 'page_info', helpers.page_info)  # the server wraps it for this process
	code = f'new_tab({url!r})\ninfo = page_info()\ncdp("Page.handleJavaScriptDialog", accept=True)\nclose_tab()\nprint(info)'
	try:
		out, failed = cli_mcp.CLIMCPServer()._execute(code)
	finally:
		server.shutdown()
	assert not failed and "'dialog'" in out and "'hi'" in out, out


def test_a_malformed_bh_dir_override_keeps_the_bh_home_hint(monkeypatch, tmp_path):
	"""Retest 1.0.1 review: picking the hint resolved every BH_* override, so '~nosuchuser_x/dir' (RuntimeError) raised inside the handler that reports the unwritable dir."""
	from browser_use.auth import harness_dir_setting

	for name in ('BH_CONFIG_DIR', 'BH_RUNTIME_DIR', 'BH_TMP_DIR', 'BH_AGENT_WORKSPACE'):
		monkeypatch.delenv(name, raising=False)
	monkeypatch.setenv('BH_CONFIG_DIR', '~nosuchuser_bu101/cfg')
	assert harness_dir_setting(tmp_path / 'x') == 'BH_HOME'
	assert harness_dir_setting('~nosuchuser_bu101/x') == 'BH_HOME'
