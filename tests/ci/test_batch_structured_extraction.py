"""Regression tests for the batch extraction example's local helpers."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

MODULE_PATH = Path(__file__).parents[2] / 'examples' / 'batch_structured_extraction.py'
SPEC = importlib.util.spec_from_file_location('batch_structured_extraction', MODULE_PATH)
assert SPEC and SPEC.loader
MODULE = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = MODULE
SPEC.loader.exec_module(MODULE)


def test_extract_json_accepts_json_wrapped_in_text() -> None:
    assert MODULE.extract_json('result:\n{"name": "Ada"}') == {'name': 'Ada'}


def test_normalize_record_rejects_missing_field() -> None:
    with pytest.raises(ValueError, match='missing fields: price'):
        MODULE.normalize_record('https://example.com', '{"name":"Ada"}', ('name', 'price'))


def test_normalize_record_rejects_reserved_field() -> None:
    with pytest.raises(ValueError, match='reserved columns: url'):
        MODULE.normalize_record('https://example.com', '{"url":"evil"}', ('url',))


def test_normalize_record_maps_null_to_empty_string() -> None:
    assert MODULE.normalize_record('https://example.com', '{"price":null}', ('price',)) == {
        'url': 'https://example.com',
        'price': '',
    }


def test_csv_cell_escapes_formula_prefixes() -> None:
    assert MODULE.csv_cell('=SUM(A1:A2)') == "'=SUM(A1:A2)"
    assert MODULE.csv_cell('ordinary text') == 'ordinary text'


def test_write_csv_escapes_formula_values(tmp_path: Path) -> None:
    path = tmp_path / 'results.csv'
    MODULE.write_csv(
        path,
        {
            'https://example.com': {
                'url': 'https://example.com',
                'name': '=HYPERLINK("https://example.org")',
                'status': 'success',
                'retrieved_at': '2026-12-28T00:00:00+00:00',
            }
        },
        ('name',),
    )
    assert "'=HYPERLINK" in path.read_text(encoding='utf-8')


def test_append_state_writes_jsonl(tmp_path: Path) -> None:
    path = tmp_path / 'state.jsonl'
    MODULE.append_state(path, {'url': 'https://example.com', 'status': 'success'})
    assert MODULE.load_state(path) == {'https://example.com': {'url': 'https://example.com', 'status': 'success'}}


def test_main_rejects_state_output_collision(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    output = tmp_path / 'results.csv'
    monkeypatch.setattr(
        sys,
        'argv',
        [
            'batch_structured_extraction.py',
            str(tmp_path / 'urls.txt'),
            '--fields',
            'name',
            '--output',
            str(output),
            '--state',
            str(output),
        ],
    )
    with pytest.raises(SystemExit, match='--state must be different from --output'):
        MODULE.main()


def test_load_urls_deduplicates_and_ignores_comments(tmp_path: Path) -> None:
    path = tmp_path / 'urls.txt'
    path.write_text('# comment\nhttps://example.com\nhttps://example.com\n\nhttps://example.org\n', encoding='utf-8')
    assert MODULE.load_urls(path) == ['https://example.com', 'https://example.org']
