"""Cloud download deadline regressions: no cloud or browser is started."""

import asyncio
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from browser_use import Browser
from browser_use.browser import browser as browser_mod


@pytest.mark.parametrize('case', ['expired', 'listing_timeout', 'listing_boundary', 'partial', 'normal', 'api_timeout', 'cancel'])
async def test_cloud_download_files_honors_deadline(monkeypatch, case):
	browser = Browser()
	browser.id = 'fake-browser'
	calls = []
	copied = []
	out = []
	skip = set()
	release = threading.Event()
	listing_started = asyncio.Event()
	loop = asyncio.get_running_loop()
	clock = [0.0]
	if case in ('partial', 'listing_boundary'):
		# Change only this module's clock. A completed transfer can return just
		# before the next iteration notices the deadline has passed.
		monkeypatch.setattr(browser_mod, 'time', SimpleNamespace(monotonic=lambda: clock[0]))

	def cloud(path):
		calls.append(path)
		if case in ('listing_timeout', 'cancel'):
			loop.call_soon_threadsafe(listing_started.set)
			release.wait(2)
		if case == 'api_timeout':
			raise TimeoutError('API socket expired')
		if case == 'listing_boundary':
			clock[0] = 10.0
		first = len(calls) == 1
		name = 'a.txt' if first else 'b.txt'
		return {
			'files': [{'path': f'/dl/{name}', 'url': f'https://mock.test/{name}'}],
			'hasMore': first and case in ('partial', 'normal'),
			'nextCursor': 'next' if first else None,
		}

	def download(url, dest, name, deadline):
		copied.append(name)
		if case == 'partial':
			clock[0] = deadline
		return Path(dest) / name

	monkeypatch.setattr(browser_mod, '_cloud', cloud)
	monkeypatch.setattr(browser_mod, '_download', download)
	deadline = (
		time.monotonic() - 1
		if case == 'expired'
		else 10.0
		if case in ('partial', 'listing_boundary')
		else time.monotonic() + (0.05 if case == 'listing_timeout' else 10)
	)
	try:
		if case == 'cancel':
			task = asyncio.create_task(browser.download_files('.', skip, out=out, deadline=deadline))
			await asyncio.wait_for(listing_started.wait(), timeout=1)
			task.cancel()
			with pytest.raises(asyncio.CancelledError):
				await task
			assert len(calls) == 1 and not copied and not out and not skip
			return
		if case == 'api_timeout':
			with pytest.raises(TimeoutError, match='API socket expired'):
				await browser.download_files('.', skip, out=out, deadline=deadline)
			return
		result = await asyncio.wait_for(browser.download_files('.', skip, out=out, deadline=deadline), timeout=1)
	finally:
		release.set()
	assert result is out
	if case in ('expired', 'listing_timeout', 'listing_boundary'):
		assert out == copied == []
		assert skip == set()
		assert len(calls) == (0 if case == 'expired' else 1)
	elif case == 'partial':
		assert out == [Path('a.txt')]
		assert copied == ['a.txt']
		assert skip == {'/dl/a.txt'}
		assert len(calls) == 1
	else:
		assert out == [Path('a.txt'), Path('b.txt')]
		assert copied == ['a.txt', 'b.txt']
		assert skip == {'/dl/a.txt', '/dl/b.txt'}
		assert len(calls) == 2


@pytest.mark.parametrize('elapsed', [4.0, 10.0])
async def test_cloud_download_listing_uses_remaining_budget(monkeypatch, elapsed):
	browser = Browser()
	clock = [0.0]
	calls = []
	budgets = []

	class SlowBrowserId(str):
		def __format__(self, format_spec):
			clock[0] += elapsed
			return super().__format__(format_spec)

	def cloud(path):
		calls.append(path)
		return {'files': []}

	def timeout(seconds):
		budgets.append(seconds)
		return asyncio.timeout(seconds)

	monkeypatch.setattr(browser_mod, 'time', SimpleNamespace(monotonic=lambda: clock[0]))
	monkeypatch.setattr(browser_mod, 'asyncio', SimpleNamespace(timeout=timeout, to_thread=asyncio.to_thread))
	monkeypatch.setattr(browser_mod, '_cloud', cloud)
	result = await browser.download_files('.', browser_id=SlowBrowserId('fake-browser'), deadline=10.0)

	assert result == []
	if elapsed == 10.0:
		assert not calls and not budgets
	else:
		assert len(calls) == 1
		assert budgets == [10.0 - elapsed]
