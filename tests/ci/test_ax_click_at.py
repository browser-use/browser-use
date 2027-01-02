import pytest

from browser_use.ax import AxHelpers


class _FakeAX:
	def __init__(self) -> None:
		self.calls: list[tuple[tuple, dict]] = []

	def cdp(self, *args, **kwargs) -> None:
		self.calls.append((args, kwargs))


@pytest.mark.parametrize('coords', [(True, 10.0), (10.0, False), (float('nan'), 1.0), (1.0, float('inf'))])
def test_click_at_rejects_bool_and_non_finite_coordinates(coords: tuple[float, float]) -> None:
	fake = _FakeAX()
	with pytest.raises(ValueError, match='finite'):
		AxHelpers._click_at(fake, *coords)  # type: ignore[arg-type]
	assert fake.calls == []
