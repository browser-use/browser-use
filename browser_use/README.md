# Codebase Structure

> The code structure is inspired by [Netflix/dispatch](https://github.com/Netflix/dispatch) *(archived)*.

A great reference on how to organize a scalable FastAPI codebase is also available in [fastapi-best-practices](https://github.com/zhanymkanov/fastapi-best-practices).

This is a brief guide on how we structure our backend codebase.

## Code Structure

```text
src/
└── <service_name>/
    ├── models.py
    ├── services.py
    ├── prompts.py
    ├── views.py
    ├── utils.py
    ├── routers.py
    └── _<subservice_name>/
```

### `services.py`

Always keep as a single file, unless it becomes too long (more than ~500 lines) — in that case, split it into `_subservices`.

### `views.py`

Always split the views into logical sections:

```python
# All
...

# Requests
...

# Responses
...
```

If it becomes too long, split it into multiple files.

### `prompts.py`

Keep as a single file; if it becomes too long, split it into multiple files (e.g., one prompt per file).

### `routers.py`

Never split into more than one file.

