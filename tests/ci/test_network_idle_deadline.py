"""The network-idle wait is bounded by durations, so it must not read the wall clock."""

import sys
import time as real_time
import types
from unittest.mock import patch

from browser_use.repl.network_idle import wait_for_network_idle


class ForwardJumpClock:
	"""Wall clock that runs normally, then jumps an hour once the wait is inside its loop.

	Monotonic time advances a millisecond per read, so the idle window can never
	elapse within the fifty millisecond timeout.
	"""

	JUMP_AFTER_READS = 5

	def __init__(self) -> None:
		self._wall = 1_000.0
		self._monotonic = 0.0
		self._reads = 0

	def time(self) -> float:
		self._reads += 1
		self._wall += 0.001
		if self._reads > self.JUMP_AFTER_READS:
			self._wall += 3_600.0
		return self._wall

	def monotonic(self) -> float:
		self._monotonic += 0.001
		return self._monotonic

	def sleep(self, seconds: float) -> None:
		pass

	def __getattr__(self, name: str):
		return getattr(real_time, name)


def _install_fake_helpers(monkeypatch, events: list[dict]) -> None:
	"""Stand in for browser_harness so the test only exercises the wait itself."""
	helpers = types.ModuleType('browser_harness.helpers')
	helpers._send = lambda message: {'session_id': 'session'}
	helpers.drain_events = lambda: events  # type: ignore[attr-defined]
	package = types.ModuleType('browser_harness')
	package.helpers = helpers  # type: ignore[attr-defined]
	monkeypatch.setitem(sys.modules, 'browser_harness', package)
	monkeypatch.setitem(sys.modules, 'browser_harness.helpers', helpers)


def test_the_idle_window_is_waited_out(monkeypatch) -> None:
	"""A forward clock step used to end the wait before the page was quiet.

	The wait returns True once no request is in flight *and* no event arrived for
	``idle_ms``. With ``time.time()`` the second half of that condition is decided
	by the wall clock, so a correction that steps forward makes the first quiet
	poll look like a full idle window and the caller acts on a page that is still
	settling. A step backwards instead keeps the wait going past ``timeout``.
	"""
	events = [
		{
			'session_id': 'session',
			'method': 'Network.requestWillBeSent',
			'params': {'loaderId': 'loader', 'frameId': 'frame', 'requestId': 'request'},
		},
		{
			'session_id': 'session',
			'method': 'Network.loadingFinished',
			'params': {'requestId': 'request'},
		},
	]
	_install_fake_helpers(monkeypatch, events)

	clock = ForwardJumpClock()
	with patch('browser_use.repl.network_idle.time', clock):
		idle = wait_for_network_idle(timeout=0.05, idle_ms=500)

	assert idle is False, 'the idle window was skipped, so the wait followed the wall clock'
