"""EnCompass-inspired browser state checkpointing and backtracking helpers.

Provides lightweight state capture (URL, tab, scroll offset, metadata) and
automatic rollback/branch-search when a multi-step browser trajectory fails or
hits a dead end.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any, TypeVar

from pydantic import BaseModel, Field

T = TypeVar('T')


class BrowserCheckpoint(BaseModel):
	"""Snapshot of a browser tab's recoverable navigation state."""

	name: str
	url: str
	tab_id: str | None = None
	scroll_x: float = 0.0
	scroll_y: float = 0.0
	metadata: dict[str, Any] = Field(default_factory=dict)


class BranchOutcome(BaseModel):
	"""Result of evaluating one candidate trajectory from a checkpoint."""

	index: int
	succeeded: bool
	score: float
	error: str | None = None


class BacktrackManager:
	"""Stores named browser checkpoints and restores or searches across them."""

	def __init__(self) -> None:
		self._checkpoints: dict[str, BrowserCheckpoint] = {}

	def save(
		self,
		name: str,
		*,
		url: str,
		tab_id: str | None = None,
		scroll_x: float = 0.0,
		scroll_y: float = 0.0,
		metadata: dict[str, Any] | None = None,
	) -> BrowserCheckpoint:
		"""Record (or overwrite) a named browser state checkpoint."""
		cp = BrowserCheckpoint(
			name=name,
			url=url,
			tab_id=tab_id,
			scroll_x=scroll_x,
			scroll_y=scroll_y,
			metadata=dict(metadata or {}),
		)
		self._checkpoints[name] = cp
		return cp

	def get(self, name: str) -> BrowserCheckpoint:
		"""Return a saved checkpoint or raise KeyError if not found."""
		if name not in self._checkpoints:
			raise KeyError(f'Unknown browser checkpoint: {name!r}')
		return self._checkpoints[name]

	def list_names(self) -> list[str]:
		"""List saved checkpoint names in insertion order."""
		return list(self._checkpoints.keys())

	async def restore(
		self,
		name: str,
		*,
		navigate: Callable[[str], Awaitable[Any]],
		switch_tab: Callable[[str], Awaitable[Any]] | None = None,
		scroll: Callable[[float, float], Awaitable[Any]] | None = None,
	) -> BrowserCheckpoint:
		"""Restore browser state to the named checkpoint."""
		cp = self.get(name)
		if cp.tab_id is not None and switch_tab is not None:
			await switch_tab(cp.tab_id)
		await navigate(cp.url)
		if scroll is not None and (cp.scroll_x != 0.0 or cp.scroll_y != 0.0):
			await scroll(cp.scroll_x, cp.scroll_y)
		return cp

	async def search_branches(
		self,
		checkpoint_name: str,
		branches: list[Callable[[], Awaitable[T]]],
		*,
		score: Callable[[T], float],
		navigate: Callable[[str], Awaitable[Any]],
		switch_tab: Callable[[str], Awaitable[Any]] | None = None,
		scroll: Callable[[float, float], Awaitable[Any]] | None = None,
		min_score: float | None = None,
	) -> tuple[T | None, list[BranchOutcome]]:
		"""Try candidate branches from a checkpoint, backtracking between attempts.

		Stops early if a branch succeeds with ``score >= min_score``. Otherwise
		returns the highest-scoring branch result along with per-branch outcomes.
		"""
		best_result: T | None = None
		best_score = float('-inf')
		outcomes: list[BranchOutcome] = []

		for idx, branch in enumerate(branches):
			if idx > 0:
				await self.restore(
					checkpoint_name,
					navigate=navigate,
					switch_tab=switch_tab,
					scroll=scroll,
				)
			try:
				result = await branch()
				s = float(score(result))
				outcomes.append(BranchOutcome(index=idx, succeeded=True, score=s))
				if s > best_score:
					best_score = s
					best_result = result
				if min_score is not None and s >= min_score:
					break
			except Exception as exc:
				outcomes.append(
					BranchOutcome(
						index=idx,
						succeeded=False,
						score=float('-inf'),
						error=str(exc),
					)
				)

		if best_result is None and branches:
			await self.restore(
				checkpoint_name,
				navigate=navigate,
				switch_tab=switch_tab,
				scroll=scroll,
			)

		return best_result, outcomes
