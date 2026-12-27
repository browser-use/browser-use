"""Check the domain index against the full parser for mixed rule lists."""

import pytest

from browser_use.domains import DomainRules, parse_url, pattern_matches


@pytest.mark.parametrize('pattern', ['example.test/', 'example.test/docs', 'example.test/*', 'ex*.test', 'https://example.test'])
@pytest.mark.parametrize('prohibited', [False, True])
def test_mixed_patterns_use_the_full_parser(pattern, prohibited):
	patterns = ('other.test', pattern)
	rules = DomainRules.of(prohibited=patterns) if prohibited else DomainRules.of(allowed=patterns)
	assert rules._bare_hosts() is None
	for url in ('https://example.test/docs/1', 'http://example.test/news', 'https://other.test/'):
		parsed = parse_url(url)
		assert parsed
		matched = any(pattern_matches(p, parsed, prohibited) for p in patterns)
		assert bool(rules.blocked(url)) == (matched if prohibited else not matched)


def test_replacing_bare_hosts_rebuilds_the_index():
	rules = DomainRules.of(allowed=['first.test'])
	assert rules._bare_hosts() == {'first.test', 'www.first.test'}
	object.__setattr__(rules, 'allowed', ('second.test',))
	assert rules._bare_hosts() == {'second.test', 'www.second.test'}
