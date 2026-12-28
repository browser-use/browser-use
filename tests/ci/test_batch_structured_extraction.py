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
    assert MODULE.extract_json('result:\\n{"name": "Ada"}') == {'name': 'Ada'}


def test_normalize_record_rejects_missing_field() -> None:
    with pytest.raises(ValueError, match='missing fields: price'):
        MODULE.normalize_record('https://example.com', '{"name":"Ada"}', ('name', 'price'))


def test_load_urls_deduplicates_and_ignores_comments(tmp_path: Path) -> None:
    path = tmp_path / 'urls.txt'
    path.write_text('# comment\\nhttps://example.com\\nhttps://example.com\\n\\nhttps://example.org\\n', encoding='utf-8')
    assert MODULE.load_urls(path) == ['https://example.com', 'https://example.org']
