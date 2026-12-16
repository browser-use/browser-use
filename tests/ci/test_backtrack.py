import pytest

from browser_use.repl.backtrack import BacktrackManager


async def test_save_and_restore_checkpoint():
	mgr = BacktrackManager()
	mgr.save('checkout', url='https://shop.example/cart', tab_id='tab-1', scroll_x=10.0, scroll_y=420.0)

	events: list[tuple] = []

	async def switch_tab(tab_id: str) -> None:
		events.append(('switch', tab_id))

	async def navigate(url: str) -> None:
		events.append(('navigate', url))

	async def scroll(x: float, y: float) -> None:
		events.append(('scroll', x, y))

	cp = await mgr.restore('checkout', navigate=navigate, switch_tab=switch_tab, scroll=scroll)
	assert cp.url == 'https://shop.example/cart'
	assert events == [
		('switch', 'tab-1'),
		('navigate', 'https://shop.example/cart'),
		('scroll', 10.0, 420.0),
	]

	with pytest.raises(KeyError, match='Unknown browser checkpoint'):
		await mgr.restore('missing', navigate=navigate)


async def test_search_branches_backtracks_on_failure_and_picks_best():
	mgr = BacktrackManager()
	mgr.save('start', url='https://example.com/form', tab_id='t0', scroll_y=100.0)

	restores: list[str] = []

	async def navigate(url: str) -> None:
		restores.append(url)

	async def branch_fail() -> str:
		raise RuntimeError('button disabled')

	async def branch_partial() -> str:
		return 'partial'

	async def branch_good() -> str:
		return 'done'

	best, outcomes = await mgr.search_branches(
		'start',
		[branch_fail, branch_partial, branch_good],
		score=lambda val: 1.0 if val == 'done' else 0.3,
		navigate=navigate,
		min_score=0.9,
	)

	assert best == 'done'
	assert [o.succeeded for o in outcomes] == [False, True, True]
	assert outcomes[0].error == 'button disabled'
	# Restored before branch 1 and before branch 2
	assert restores == ['https://example.com/form', 'https://example.com/form']


async def test_search_branches_restores_checkpoint_when_all_branches_fail():
	mgr = BacktrackManager()
	mgr.save('start', url='https://example.com/start')
	restores: list[str] = []

	async def navigate(url: str) -> None:
		restores.append(url)

	async def fail_one() -> str:
		raise ValueError('err1')

	async def fail_two() -> str:
		raise ValueError('err2')

	best, outcomes = await mgr.search_branches(
		'start',
		[fail_one, fail_two],
		score=lambda _: 1.0,
		navigate=navigate,
	)

	assert best is None
	assert len(outcomes) == 2
	assert all(not o.succeeded for o in outcomes)
	# Restored before branch 2 AND after all branches failed
	assert restores == ['https://example.com/start', 'https://example.com/start']
