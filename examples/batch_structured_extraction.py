"""Resumable batch structured extraction example.

Reads URLs, runs bounded browser agents, and writes CSV plus JSONL state after each result.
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

@dataclass(frozen=True)
class Config:
    fields: tuple[str, ...]
    model: str
    concurrency: int
    retries: int

def load_urls(path: Path) -> list[str]:
    seen: set[str] = set()
    urls: list[str] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        url = line.strip()
        if url and not url.startswith("#") and url not in seen:
            seen.add(url)
            urls.append(url)
    return urls

def load_state(path: Path) -> dict[str, dict[str, Any]]:
    state: dict[str, dict[str, Any]] = {}
    if not path.exists():
        return state
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(record, dict) and isinstance(record.get("url"), str):
            state[record["url"]] = record
    return state

def parse_json(text: str) -> dict[str, Any]:
    decoder = json.JSONDecoder()
    for index, char in enumerate(text):
        if char == "{":
            try:
                value, _ = decoder.raw_decode(text[index:])
            except json.JSONDecodeError:
                continue
            if isinstance(value, dict):
                return value
    raise ValueError("model response did not contain a JSON object")

def normalize(url: str, text: str, fields: tuple[str, ...]) -> dict[str, str]:
    payload = parse_json(text)
    missing = [field for field in fields if field not in payload]
    if missing:
        raise ValueError(f"missing fields: {', '.join(missing)}")
    return {"url": url, **{field: str(payload[field]) for field in fields}}

def save_csv(path: Path, state: dict[str, dict[str, Any]], fields: tuple[str, ...]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    columns = ["url", *fields, "retrieved_at"]
    rows = [row for row in state.values() if row.get("status") == "success"]
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", newline="", dir=path.parent, delete=False) as handle:
        writer = csv.DictWriter(handle, fieldnames=columns, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)
        temporary = Path(handle.name)
    temporary.replace(path)

def append_state(path: Path, record: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=False) + "\n")

async def extract_one(url: str, config: Config, gate: asyncio.Semaphore) -> dict[str, Any]:
    from browser_use import Agent
    prompt = (f"Open {url}. Extract {', '.join(config.fields)}. Return one JSON object only, "
              "using null for unavailable values and never inventing data.")
    async with gate:
        last = "unknown error"
        for attempt in range(config.retries + 1):
            try:
                result = await Agent(task=prompt, llm=config.model).run()
                return {**normalize(url, result.final_result(), config.fields), "status": "success",
                        "retrieved_at": datetime.now(UTC).isoformat(), "attempts": attempt + 1}
            except Exception as error:  # noqa: BLE001
                last = f"{type(error).__name__}: {error}"
                if attempt < config.retries:
                    await asyncio.sleep(2 ** attempt)
        return {"url": url, "status": "error", "error": last, "attempts": config.retries + 1}

async def run_batch(urls: list[str], output: Path, state_path: Path, config: Config) -> dict[str, dict[str, Any]]:
    state = load_state(state_path)
    pending = [url for url in urls if state.get(url, {}).get("status") != "success"]
    gate = asyncio.Semaphore(config.concurrency)
    for start in range(0, len(pending), config.concurrency):
        batch = pending[start:start + config.concurrency]
        for record in await asyncio.gather(*(extract_one(url, config, gate) for url in batch)):
            state[record["url"]] = record
            append_state(state_path, record)
            save_csv(output, state, config.fields)
    return state

def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("--fields", required=True, help="comma-separated field names")
    parser.add_argument("--output", type=Path, default=Path("results.csv"))
    parser.add_argument("--state", type=Path)
    parser.add_argument("--model", default=os.getenv("BROWSER_USE_MODEL", "openai:gpt-4o-mini"))
    parser.add_argument("--max-concurrency", type=int, default=3)
    parser.add_argument("--retries", type=int, default=2)
    args = parser.parse_args()
    if args.max_concurrency < 1 or args.retries < 0:
        parser.error("--max-concurrency must be positive and --retries non-negative")
    fields = tuple(field.strip() for field in args.fields.split(",") if field.strip())
    if not fields:
        parser.error("--fields must contain at least one field")
    state = args.state or args.output.with_name(args.output.name + ".state.jsonl")
    config = Config(fields, args.model, args.max_concurrency, args.retries)
    records = asyncio.run(run_batch(load_urls(args.input), args.output, state, config))
    print(f"completed={sum(r.get('status') == 'success' for r in records.values())} errors={sum(r.get('status') == 'error' for r in records.values())}")

if __name__ == "__main__":
    main()
