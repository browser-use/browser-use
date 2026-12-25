from browser_use.ax import _visible_matcher


def test_visible_text_matches_substring_search_across_reordered_and_overlapping_nodes():
	page = 'a' * 600 + 'ababa 🌱 b' + 'z' * 700
	for visible in (page, '', None):
		match = _visible_matcher(visible)
		for text in ('aba', 'bab', 'ababa', '🌱', 'missing', 'zz', 'aa', 'aa', page, page + 'x', '🌱 b'):
			assert match(text) == (visible is None or text in visible)
