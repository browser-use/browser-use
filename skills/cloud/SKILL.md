---
name: cloud
description: >
  Build on Browser Use Cloud, the hosted API and SDK (V4): stealth cloud browsers for Playwright or Puppeteer
  over CDP, and hosted agents that do a task. Use for browser-use-sdk (Python or TypeScript), the Cloud REST API,
  X-Browser-Use-API-Key, cdpUrl, liveUrl, Selenium, profile sync, CAPTCHAs, proxies, recordings, workspaces,
  structured output, webhooks, 1Password, n8n, Make, Zapier, Cloud MCP, chat UIs, subagents, browser tools for
  an agent, EU, HIPAA, zero data retention, pricing, limits, or moving from V2 or V3. Not for the open-source
  library (use open-source) or driving a browser from the shell (use browser-use).
allowed-tools: Read, WebFetch(domain:docs.browser-use.com), WebFetch(domain:browser-use.com)
---

# Browser Use Cloud (API V4)

- **Cloud browser:** your code or agent decides each step. Create, connect over CDP, stop.
- **Agent run:** a hosted agent does your task and returns the result.

## Setup

- `pip install browser-use-sdk playwright` or `npm i browser-use-sdk playwright-core`. No `playwright install`. The npm package `browser-use` is not ours.
- Import from `browser_use_sdk.v4` or `browser-use-sdk/v4`, never the package root. TypeScript uses camelCase and one object: `client.browsers.create({ timeout: 15 })`, `client.runs.create({ task, maxCostUsd: 1 })`. Its wait is in milliseconds, Python's in seconds: `client.runs.waitForCompletion(id, { timeout: 600_000 })`.
- The SDK reads `BROWSER_USE_API_KEY`. Reuse the project's key or create one: https://cloud.browser-use.com/settings?tab=api-keys&new=1. Keep it on the server, out of prompts, logs and git.
- EU: a key from https://cloud.eu.browser-use.com and `base_url="https://api.eu.browser-use.com/api/v4"` (`baseUrl`).
- REST: `https://api.browser-use.com/api/v4`, header `X-Browser-Use-API-Key` (raw key).

## Cloud browser

```python
from browser_use_sdk.v4 import BrowserUse
from playwright.sync_api import sync_playwright

with BrowserUse() as client:
    session = client.browsers.create(timeout=15)  # minutes, then it stops
    try:
        if not session.cdp_url:
            raise RuntimeError("No CDP URL: a restricted key needs a ticket")
        with sync_playwright() as p:
            try:
                browser = p.chromium.connect_over_cdp(session.cdp_url)
            except Exception:  # Playwright's error prints the secret URL
                raise RuntimeError("Connection failed") from None
            page = browser.contexts[0].new_page()
            page.goto("https://example.com")
            print(page.title())
    finally:
        client.browsers.stop(session.id)
```

- **Always stop it.** Closing Playwright or CDP does not stop it or its billing. The reply must say `stopped`. REST: `PATCH /browsers/{id}` with `{"action":"stop"}`.
- **Use the CDP URL unchanged and treat it as a secret.** Never build it from the ID, cut its query or log it. The live URL gives full control.
- Puppeteer: `connect({ browserWSEndpoint: cdpUrl })`. In v24 `browserURL` drops the query: 401. Selenium cannot attach.
- Use `contexts[0]`: a new context has no profile cookies.
- `create` also takes `proxy_country_code="de"` (default US) and `profile_id`.
- If Chrome freezes, this sync script hangs until `timeout`. For a deadline use `AsyncBrowserUse` and `asyncio.wait_for`.

## Agent run

```python
from browser_use_sdk.v4 import BrowserUse

with BrowserUse() as client:
    run = client.runs.create("Return the page title of https://example.com", max_cost_usd=1)
    try:
        done = client.runs.wait_for_completion(run.id, timeout=600)
    except BaseException:
        client.runs.cancel(run.id)  # a timeout does not stop it
        raise
    if done.status.value != "completed":
        raise RuntimeError(done.error or done.status.value)
    print(done.result)
```

- `completed` is not success: check the result. For JSON pass `output_schema` and read `done.output`.
- `max_cost_usd` covers model and search, not browser time or proxy. New API sessions default to $25.
- Omit `model` for the project default. Follow up with `session_id=run.session_id`. The browser closes about 2 minutes after the last run.
- After an unclear create error, list runs or browsers before a retry.

## Read the page you need

Paths are under `https://docs.browser-use.com/cloud/`. Index: https://docs.browser-use.com/llms.txt

| Need | Page |
|---|---|
| Browser scripts, Puppeteer, TypeScript | `browser/quickstart.md` |
| All browser fields | `browser/settings.md` |
| Logins, profile sync, 2FA | `browser/sticky-identity.md` |
| Proxy country, new IP, own proxy | `browser/proxies.md` |
| CAPTCHAs | `browser/captcha-handling.md` |
| Live view, recording | `browser/live-preview.md` |
| Allow or block domains | `browser/network-policies.md` |
| Agent scripts, TypeScript, chat UI | `agent/quickstart.md` |
| Models | `agent/models.md` |
| JSON output, judge | `agent/structured-output.md` |
| Follow-ups, human takeover | `agent/sessions.md` |
| Files, saved scripts | `agent/workspaces.md` |
| Progress events (V4 has no webhooks) | `agent/observability.md` |
| Passwords, 1Password | `guides/secrets.md`, `guides/1password.md` |
| Restricted keys, CDP tickets | `guides/restricted-api-keys.md` |
| Prices, signup credit | https://browser-use.com/pricing.md, `guides/billing.md` |
| Parallel browsers, 429 | `guides/concurrency.md` |
| Browser over MCP, one-URL connect | `tutorials/integrations/playwright-mcp.md` |
| Hosted agent over MCP (V3 sessions) | `guides/mcp-server.md` |
| n8n, Make, Zapier | `tutorials/integrations/n8n.md` |
| EU, HIPAA, zero retention | `eu-deployment.md`, `hipaa.md`, `zero-data-retention.md` |
| Errors | `faq.md` |
| V2 or V3 code, webhooks | `legacy/migrate-v2-to-v4.md`, `openapi/v2.json`, `openapi/v3.json`, `guides/webhooks.md` |

## Feedback

After an integration works or fails, send one report without user data, keys or signed URLs: `guides/feedback.md`. If your user must approve it, show the command.
