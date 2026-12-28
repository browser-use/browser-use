
## Batch structured extraction

The `examples/batch_structured_extraction.py` example processes a URL list with bounded concurrency, retries transient failures with exponential backoff, and writes a CSV after every result. A JSONL state file records each URL, so interrupted runs resume without repeating successful rows.

```bash
python examples/batch_structured_extraction.py urls.txt \
  --fields name,price,availability \
  --output products.csv --model bu-4.0 --max-concurrency 3 --retries 2
```

The default state file is `products.csv.state.jsonl`. Use `--state` to place it elsewhere. Use `--model bu-4.0` for the Browser Use gateway. OpenAI-compatible models require `OPENAI_API_KEY`.

## Citation
