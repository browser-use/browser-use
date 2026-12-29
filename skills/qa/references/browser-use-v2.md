# Browser Use v2 agent backend (recommended for QA)

Run the QA test as an autonomous **Browser Use cloud agent** instead of driving `browser-use`
step by step. It's purpose-built for QA: a **judge** evaluates pass/fail against expected
behavior, and **structured output** forces the 1–5 score. It runs server-side, parallelizes, and
returns step-by-step evidence (screenshots + actions).

**Cost / credits:** the v2 agent spends Browser Use credits — about **$0.01 per task + ~$0.006 per
step (LLM) + $0.06/hr browser**, drawn from the account's monthly allowance. (The Claude-subagent
backend in `methodology.md` spends no Browser Use *task* credits.) Recommend v2 for real QA; fall
back to the Claude subagent to avoid credits.

> Note: the docs label the v2 API "legacy" and steer new projects to v3 — but the **`judge` +
> structured-output** evaluation features QA needs live on v2 (`POST /api/v2/tasks`), so that's
> what this backend uses.

## The endpoints

- **Create:** `POST https://api.browser-use.com/api/v2/tasks` → `202 {id, sessionId}`
- **Poll:** `GET https://api.browser-use.com/api/v2/tasks/{id}` → `status` ∈ `created → started →
  finished | failed | stopped`, plus `output`, `judgeVerdict`, `judgement`, `steps[]`, `cost`.
- Auth header on both: `X-Browser-Use-API-Key`.

## Key resolution — via browser-use (it stores the key)

The v2 API authenticates with the same Browser Use API key `methodology.md` step 0 resolves
(`BROWSER_USE_API_KEY` in the process env, else the key `browser-use login` stored). Run the script
with the **Python of the `browser-use` install** (`"$(uv tool dir)/browser-use/bin/python"` for
`uv tool install browser-use`), so `browser_use.auth.browser_use_api_key()` resolves the key the
same way the CLI does — no re-exporting, and the key is never printed. Don't run it as a
`browser-use <<'PY'` heredoc: that attaches a browser before your code runs, and the v2 task
needs none (it runs on a Browser Use cloud browser).

## Flow: create → poll → report

Fill in `task`, `startUrl` (the public URL — tunnel a localhost target first), and
`judgeGroundTruth` (what success looks like), then run:

```bash
"$(uv tool dir)/browser-use/bin/python" - <<'PY'
import os, json, time, urllib.request, urllib.error, subprocess, sys
from browser_use.auth import browser_use_api_key
KEY = browser_use_api_key()  # BROWSER_USE_API_KEY, else the `browser-use login` key; raises how to get one
BASE = "https://api.browser-use.com/api/v2"

def open_local(url):
    """Open a URL in the user's LOCAL browser (Chrome first) so they can watch the cloud agent run.
    This views the dashboard thread — it does NOT run the test locally; the task still runs in the cloud."""
    cmds = ([["open", "-a", "Google Chrome", url], ["open", url]] if sys.platform == "darwin"
            else [["google-chrome", url], ["xdg-open", url]])
    for c in cmds:
        try:
            subprocess.Popen(c, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return
        except OSError:
            continue

def call(method, path, body=None):
    req = urllib.request.Request(
        BASE + path,
        data=json.dumps(body).encode() if body is not None else None,
        method=method,
        headers={"X-Browser-Use-API-Key": KEY, "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)

# 1-5 score schema (structuredOutput must be a *stringified* JSON schema)
SCORE_SCHEMA = json.dumps({
    "type": "object",
    "properties": {
        "score":   {"type": "integer", "minimum": 1, "maximum": 5},
        "verdict": {"type": "string"},
        "worked":  {"type": "array", "items": {"type": "string"}},
        "issues":  {"type": "array", "items": {"type": "string"}},
    },
    "required": ["score", "verdict"],
})

# Single task
def single_call(method, path, body=None):
    try:
        return call(method, path, body)
    except urllib.error.HTTPError as exc:
        raise SystemExit(f"v2 API {method} {path}: HTTP {exc.code}") from None
    except (OSError, ValueError) as exc:
        raise SystemExit(f"v2 API {method} {path}: {type(exc).__name__}") from None

created = single_call("POST", "/tasks", {
    "task": "QA TASK HERE — e.g. 'Add an item to the cart, go to checkout, and report whether "
            "it completes. Score 1-5 (5=flawless, 1=broken) with what worked and any issues.'",
    "startUrl": "https://PUBLIC-URL-UNDER-TEST",          # tunnel localhost first; pass the public URL
    "judge": True,
    "judgeGroundTruth": "SUCCESS LOOKS LIKE — e.g. 'An order-confirmation / thank-you page is shown.'",
    "structuredOutput": SCORE_SCHEMA,
    "maxSteps": 50,   # a CEILING, not a target — the agent stops when done, so this doesn't inflate cost;
                      # 50 gives room for a multi-step flow. Raise for long flows; cost = steps actually taken.
    # optional: "llm": "browser-use-2.0", "vision": True,
    #           "sessionSettings": {"proxyCountryCode": "us", "enableRecording": True}
})
tid = created["id"]
sid = created["sessionId"]
watch_url = f"https://cloud.browser-use.com/thread/{sid}"  # dashboard thread = the SESSION (not the task id)
print("created task", tid, "session", sid, flush=True)
print("watch:", watch_url, flush=True)
open_local(watch_url)                                     # pop it open in the user's local Chrome to watch

while True:                                               # poll to a terminal state
    t = single_call("GET", "/tasks/" + tid)
    if t["status"] in ("finished", "failed", "stopped"):
        break
    time.sleep(5)

print(json.dumps({
    "status":       t["status"],
    "score_output": t.get("output"),       # the structuredOutput JSON → the 1-5 score object
    "judgeVerdict": t.get("judgeVerdict"),  # True = passed the ground-truth check, False = failed
    "judgement":    t.get("judgement"),     # judge's reasoning (stringified JSON report)
    "cost_usd":     t.get("cost"),          # what this run spent
    "num_steps":    len(t.get("steps") or []),
}, indent=2))
PY
```

## Watch it live: open the agent session in local Chrome

As soon as a task is created, **open its dashboard thread in the user's local Chrome so they can watch the agent work** — that's the `open_local(...)` call above. The watch URL is built from the **session id**:

```
https://cloud.browser-use.com/thread/{sessionId}
```

That `/thread/<uuid>` page is the v2 agent's run: the live browser plus the agent's step-by-step reasoning, screenshots, and (when finished) the judge verdict. Notes:

- The `{id}` is the **`sessionId`** from `POST /tasks` — **not** the task `id`. (Verified: `GET /tasks/{sessionId}` 404s; the dashboard groups a run by its session.) Always print the URL too, so the user has it even if the browser doesn't auto-open.
- This is a **viewing** convenience only — it opens a webpage in local Chrome. It does **not** violate the "tests run on a cloud browser" rule; the task still executes server-side. (Don't confuse it with `liveUrl`, the raw single-session CDP viewer on `live.browser-use.com` that dies when the session stops — the dashboard thread persists after the run, so it's the better link to hand the user.)
- `open_local` targets the user's local Chrome (`open -a "Google Chrome"` on macOS, `google-chrome`/`xdg-open` on Linux), falling back to the default browser.

## Mapping the result to the verdict

Report exactly as `methodology.md`'s output format, sourced from the agent's result:

- **`Score: N/5`** ← the `score` field of the structured `output` — **but `judgeVerdict` overrides it.**
  The structured `score` is the agent's *self-report* and can be wrong (an agent will happily score a
  blank page 5/5). **If `judgeVerdict` is `False`, the flow FAILED regardless of the self-score** — cap
  it at ≤2 and lead with the judge's `failure_reason`. (Real example: an agent self-scored x.ai/pricing
  5/5 "fully functional"; the judge saw the page rendered blank and returned `false`. Trust the judge.)
- **Result / pass-fail** ← `judgeVerdict` (true = met the ground truth, false = didn't). The agent's
  `score`/`isSuccess` are self-reports and are less reliable — **`judgeVerdict` is authoritative.**
- **What worked / issues** ← the structured `worked` / `issues` arrays, cross-checked against
  `judgement` (the judge's reasoning).
- **Evidence** ← `steps[]`: each has `url`, `screenshotUrl`, `actions` (and sometimes `nextGoal` —
  may be empty). Cite the `screenshotUrl`s of the key moments.
- **Cost** ← surface `cost` so the user sees what the run spent.

Report it in this format (the same one the Claude backend uses — self-contained here so you don't
need to open `methodology.md`):

```
Score: N/5
Task: <what you asked the agent to verify>
Result: <pass/fail from judgeVerdict + one line>
What worked:
- <from the structured `worked` array / judgement>
Issues:
- [tag] <from `issues` / judgement; empty if none>
Evidence: <key steps[].screenshotUrl links>
Cost: $X.XX (Browser Use v2 agent, <n> steps)
```

## Fan out: many flows in parallel

Keep the imports, key, helpers and schema above. Replace the single-task code starting at
`# Single task` with this block. Set `URL` to the public target and choose a positive
`CAP` within your account limit. Other sessions may already occupy slots.

```python
flows = [
    {"task": "Test signup: …", "startUrl": URL, "judgeGroundTruth": "Account created, lands on dashboard."},
    {"task": "Test checkout: …", "startUrl": URL, "judgeGroundTruth": "Order confirmation shown."},
    {"task": "Test search + filters: …", "startUrl": URL, "judgeGroundTruth": "Filtered results update."},
]
CAP = 3  # example local concurrency budget
pending, running, results, errors = list(flows), {}, {}, []
poll_failures, poll_errors = {}, {}
idle_retries = 0
while pending or running:
    # An unreachable job may still occupy a session.
    if len(poll_errors) >= CAP:
        errors.extend((f["task"], "reconcile sessions first") for f in pending)
        break
    while pending and len(running) + len(poll_errors) < CAP:
        flow = pending[0]
        label = flow["task"]
        try:
            c = call("POST", "/tasks", {**flow, "judge": True, "structuredOutput": SCORE_SCHEMA, "maxSteps": 50})
        except (OSError, ValueError) as exc:
            if isinstance(exc, urllib.error.HTTPError) and exc.code == 429:
                if running:
                    break  # poll before retrying the same flow
                if idle_retries < 12:
                    idle_retries += 1
                    break
                errors.extend((f["task"], "no slot available") for f in pending)
                pending.clear()
                break
            # A lost response can hide a successful create. Never blindly repeat it.
            errors.append((label, getattr(exc, "code", "creation unconfirmed")))
            pending.pop(0)
            continue
        idle_retries = 0
        pending.pop(0)
        tid = c["id"]
        running[tid] = label
        watch = f"https://cloud.browser-use.com/thread/{c['sessionId']}"
        print("created task", tid, "session", c["sessionId"], watch, flush=True)
        open_local(watch)

    for tid in list(running):
        try:
            t = call("GET", "/tasks/" + tid)
            if not isinstance(t, dict) or not isinstance(t.get("status"), str):
                raise ValueError("invalid task response")
        except (OSError, ValueError) as exc:
            poll_failures[tid] = poll_failures.get(tid, 0) + 1
            if poll_failures[tid] >= 3:
                poll_errors[tid] = {"label": running.pop(tid), "status": "poll_failed",
                                    "reason": getattr(exc, "code", type(exc).__name__)}
                print("poll_failed: reconcile task", tid, flush=True)
            continue
        if t["status"] not in ("finished", "failed", "stopped"):
            continue
        try:
            self_score = json.loads(t.get("output") or "{}").get("score")
        except (ValueError, TypeError, AttributeError):
            self_score = None
        passed = t.get("judgeVerdict") is True
        results[tid] = {"label": running.pop(tid), "passed": passed, "self_score": self_score,
                        "score": self_score if passed else min(self_score or 2, 2), "cost": t.get("cost")}
    if pending or running:
        time.sleep(5)

print(json.dumps({"results": results, "errors": errors, "poll_errors": poll_errors}, indent=2))
if poll_errors:
    raise SystemExit(1)
```

Report creation errors separately as untested flows. Check unconfirmed creates in the dashboard
before resubmitting. After three failed polls per task, the script reserves its slot, drains
the remaining active tasks and exits nonzero. A `poll_failed` task may still be running.
Use the IDs in `poll_errors` to reconcile those tasks before
closing a shared tunnel. Score completed flows by the weakest judge-corrected score and flag
incomplete coverage.

## Gotchas

- **`structuredOutput` is a *string*** — pass `json.dumps(schema)`, not the schema object.
- **localhost isn't reachable** by the cloud agent — tunnel it (ngrok, per `methodology.md`) and
  pass the public `startUrl`; for a free-ngrok host, tell the agent in the `task` to click through
  any "You are about to visit" interstitial.
- **`429 TooManyConcurrentActiveSessionsError`** — the account hit its concurrent-session cap
  or another rate limit. Wait for capacity.
- **`maxSteps` is a safety ceiling, not a cost lever** — the agent stops when the task is complete, so the cap doesn't drive cost (this run capped at 15 but used 5 steps). Keep ~50 for headroom; raise for long flows.
- **Teardown is a no-op for the v2 path on a public URL** — the one-off session auto-closes and there's no tunnel to kill. For localhost the owner closes the tunnel after all tasks finish.
- **Verify the key resolves before the billable create** — the snippet's `assert KEY` does this; if it's missing, resolve it per `methodology.md` step 0 *before* calling `POST /tasks`.
