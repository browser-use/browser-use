"""Extract structured fields from a URL list with retries and resumable CSV output.

The example keeps its own JSONL state file. A completed URL is skipped on a
later run, while a failed URL can be retried without re-running successful
rows. The state file is written after every result so an interrupted run can
resume safely.
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import json
import os
import tempfile
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any


RESERVED_FIELDS = frozenset({'url', 'status', 'error', 'attempts', 'retrieved_at'})


@dataclass(frozen=True)
class ExtractionConfig:
    fields: tuple[str, ...]
    model: str
    max_concurrency: int
    max_retries: int


def load_urls(path: Path) -> list[str]:
    """Load non-empty, non-comment URLs and preserve their first-seen order."""
    seen: set[str] = set()
    urls: list[str] = []
    for line in path.read_text(encoding='utf-8').splitlines():
        url = line.strip()
        if not url or url.startswith('#') or url in seen:
            continue
        seen.add(url)
        urls.append(url)
    return urls


def load_state(path: Path) -> dict[str, dict[str, Any]]:
    """Read the latest state record for each URL, tolerating a partial last line."""
    if not path.exists():
        return {}
    state: dict[str, dict[str, Any]] = {}
    for line in path.read_text(encoding='utf-8').splitlines():
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(record, dict) and isinstance(record.get('url'), str):
            state[record['url']] = record
    return state


def extract_json(text: str) -> dict[str, Any]:
    """Extract the first JSON object from a model response."""
    decoder = json.JSONDecoder()
    for index, character in enumerate(text):
        if character != '{':
            continue
        try:
            value, _ = decoder.raw_decode(text[index:])
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict):
            return value
    raise ValueError('model response did not contain a JSON object')


def normalize_record(url: str, raw: str, fields: tuple[str, ...]) -> dict[str, str]:
    """Validate the model payload and return CSV-safe string values."""
    reserved = sorted(set(fields) & RESERVED_FIELDS)
    if reserved:
        raise ValueError(f'fields cannot overwrite reserved columns: {", ".join(reserved)}')
    payload = extract_json(raw)
    missing = [field for field in fields if field not in payload]
    if missing:
        raise ValueError(f'missing fields: {", ".join(missing)}')
    return {'url': url, **{field: '' if payload[field] is None else str(payload[field]) for field in fields}}


def append_state(path: Path, record: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('a', encoding='utf-8', newline='') as handle:
        handle.write(json.dumps(record, ensure_ascii=False) + '\n')


def csv_cell(value: object) -> object:
    """Prevent spreadsheet formula injection from model-controlled text."""
    if isinstance(value, str) and value[:1] in {'=', '+', '-', '@'}:
        return f"'{value}"
    return value


def write_csv(path: Path, state: dict[str, dict[str, Any]], fields: tuple[str, ...]) -> None:
    """Atomically write successful rows from the current state."""
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = [record for record in state.values() if record.get('status') == 'success']
    columns = ['url', *fields, 'retrieved_at']
    with tempfile.NamedTemporaryFile('w', encoding='utf-8', newline='', dir=path.parent, delete=False) as handle:
        writer = csv.DictWriter(handle, fieldnames=columns, extrasaction='ignore')
        writer.writeheader()
        for row in rows:
            writer.writerow({key: csv_cell(value) for key, value in row.items()})
        temporary = Path(handle.name)
    temporary.replace(path)


async def extract_one(url: str, config: ExtractionConfig, semaphore: asyncio.Semaphore) -> dict[str, Any]:
    """Run one browser agent with bounded retries."""
    from browser_use import Agent

    task = (
        f'Open {url}. Extract these fields from the page: {", ".join(config.fields)}. '
        'Return exactly one JSON object with those field names and no Markdown. '
        'Use null when a field is unavailable. Do not invent values.'
    )
    last_error = 'unknown error'
    async with semaphore:
        for attempt in range(config.max_retries + 1):
            try:
                agent = Agent(task=task, llm=config.model)
                result = await agent.run()
                raw = result.final_result()
                if raw is None:
                    raise ValueError('model response was empty')
                payload = normalize_record(url, raw, config.fields)
                return {
                    **payload,
                    'status': 'success',
                    'retrieved_at': datetime.now(UTC).isoformat(),
                    'attempts': attempt + 1,
                }
            except Exception as error:  # noqa: BLE001 - keep the batch moving per URL
                last_error = f'{type(error).__name__}: {error}'
                if attempt < config.max_retries:
                    await asyncio.sleep(2**attempt)
    return {'url': url, 'status': 'error', 'error': last_error, 'attempts': config.max_retries + 1}


async def run_batch(urls: list[str], output: Path, state_path: Path, config: ExtractionConfig) -> dict[str, dict[str, Any]]:
    """Process pending URLs and persist each result before starting the next one."""
    state = load_state(state_path)
    pending = [url for url in urls if state.get(url, {}).get('status') != 'success']
    semaphore = asyncio.Semaphore(config.max_concurrency)
    for start in range(0, len(pending), config.max_concurrency):
        batch = pending[start : start + config.max_concurrency]
        tasks = [asyncio.create_task(extract_one(url, config, semaphore)) for url in batch]
        for task in asyncio.as_completed(tasks):
            result = await task
            state[result['url']] = result
            write_csv(output, state, config.fields)
            append_state(state_path, result)
    return state


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('input', type=Path, help='text file containing one URL per line')
    parser.add_argument('--output', type=Path, default=Path('results.csv'))
    parser.add_argument('--state', type=Path, help='JSONL state file, default: <output>.state.jsonl')
    parser.add_argument('--fields', required=True, help='comma-separated field names')
    parser.add_argument('--model', default=os.getenv('BROWSER_USE_MODEL', 'openai:gpt-4o-mini'))
    parser.add_argument('--max-concurrency', type=int, default=3)
    parser.add_argument('--retries', type=int, default=2)
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    if args.max_concurrency < 1 or args.retries < 0:
        raise SystemExit('--max-concurrency must be positive and --retries cannot be negative')
    fields = tuple(field.strip() for field in args.fields.split(',') if field.strip())
    if not fields:
        raise SystemExit('--fields must contain at least one field')
    state = args.state or args.output.with_name(f'{args.output.name}.state.jsonl')
    if state.resolve() == args.output.resolve():
        raise SystemExit('--state must be different from --output')
    config = ExtractionConfig(fields, args.model, args.max_concurrency, args.retries)
    result = asyncio.run(run_batch(load_urls(args.input), args.output, state, config))
    successes = sum(record.get('status') == 'success' for record in result.values())
    errors = sum(record.get('status') == 'error' for record in result.values())
    print(f'completed={successes} errors={errors} output={args.output} state={state}')


if __name__ == '__main__':
    main()
