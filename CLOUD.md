# Browser Use Cloud

Browser Use Cloud is the hosted product from Browser Use. It has two parts:

- **Cloud browsers:** managed Chromium you drive over CDP with Playwright, Puppeteer, or any CDP client.
- **Agents API:** send a task, a hosted agent does it in a cloud browser and returns the result.

Browser Use Cloud is hosted by us; Enterprise can also run it on-prem. Cloud itself is not open source. The open-source part is this repo: the [browser-use](README.md) Python library and CLI (MIT). The library runs on a cloud browser by default: `Browser()`.

Current docs: [docs.browser-use.com/llms.txt](https://docs.browser-use.com/llms.txt). Current prices: [browser-use.com/pricing.md](https://browser-use.com/pricing.md).

## Cloud browsers

| | |
|---|---|
| Price | $0.06 per browser-hour, billed by the minute, 1 minute minimum. No subscription. [Pricing](https://browser-use.com/pricing.md) |
| Proxy | US residential proxy on by default, other countries by `proxyCountryCode`. $5/GB managed residential, $0.20/GB with the proxy off or with your own proxy (Enterprise). [Proxies](https://docs.browser-use.com/cloud/browser/proxies) · [Pricing](https://browser-use.com/pricing.md) |
| CAPTCHAs | Solved automatically by default. Set `"solveCaptchas": false` to handle them yourself. Not guaranteed for every challenge. [CAPTCHA handling](https://docs.browser-use.com/cloud/browser/captcha-handling) |
| Profiles | Save cookies, local storage and login state, then start new browsers already logged in. [Profiles](https://docs.browser-use.com/cloud/browser/sticky-identity) |
| Live view | `liveUrl` shows the running browser. [Live preview](https://docs.browser-use.com/cloud/browser/live-preview) |
| Recording | Off by default. Turn on with `enable_recording=True` / `enableRecording: true`. [Recording](https://docs.browser-use.com/cloud/browser/live-preview) |
| Timeout | Default 60 minutes, settable up to 240 (4 hours) with `timeout`. Credits are reserved for the requested timeout and the unused part is returned. [Create browser](https://docs.browser-use.com/cloud/api-v4/browsers/create-browser-session) |
| Concurrency | Agents and browsers share one project limit of 10 to 1,000 concurrent sessions, rising with lifetime payments; Enterprise above 1,000. [Concurrency](https://docs.browser-use.com/cloud/guides/concurrency) |
| Signup | One-time $1 credit for eligible Google, GitHub, Microsoft or Apple signups. [Pricing](https://browser-use.com/pricing.md) |

[For enterprise we offer cheaper prices; save with a commitment.](https://browser-use.com/enterprise#talk-to-sales)

Stealth: on Browser Use's own [Stealth Bench V2](https://browser-use.com/benchmarks/browsers) (100 bot-protected sites, 2 visits each, September 25, 2026), Browser Use Cloud got through on 90.5% of visits, Anchor 82%, Kernel 80.5%, Browserbase 78.5%. Every provider ran with its own proxy, stealth and CAPTCHA solver on; Browserbase ran in standard mode; its Verified mode was not tested. Caveat: the sites were picked because Browser Use Cloud historically got through where stock Chrome with a US proxy did not, so they are hard on purpose and not a balanced sample of the web or of anti-bot vendors. Runner and visit logs: [github.com/browser-use/browser-infra-stealth-bench](https://github.com/browser-use/browser-infra-stealth-bench).

### Connect with Playwright

Get an API key at [cloud.browser-use.com](https://cloud.browser-use.com/settings?tab=api-keys&new=1), then:

```bash
export BROWSER_USE_API_KEY=your_key
pip install --upgrade browser-use-sdk playwright
```

```python
from browser_use_sdk.v4 import BrowserUse
from playwright.sync_api import sync_playwright

with BrowserUse() as client:
    session = client.browsers.create(proxy_country_code="us")
    try:
        if not session.cdp_url:
            raise RuntimeError("The browser did not return a CDP URL")
        with sync_playwright() as p:
            browser = p.chromium.connect_over_cdp(session.cdp_url)
            context = browser.contexts[0]
            page = context.pages[0] if context.pages else context.new_page()
            page.goto("https://example.com")
            print(page.title())
    finally:
        client.browsers.stop(session.id)
```

Pass `cdp_url` to your client exactly as returned and keep it secret: its query holds an access token, and anyone who has it can control the browser.

Closing Playwright or the CDP connection does not stop the cloud browser. Stop it with `client.browsers.stop(id)` or `PATCH /api/v4/browsers/{id}` with `{"action": "stop"}`. Selenium cannot connect to a remote WebSocket CDP URL; use Playwright or Puppeteer. TypeScript, Puppeteer and curl versions: [Browser quickstart](https://docs.browser-use.com/cloud/browser/quickstart).

## Agents API (V4)

Give a task in plain English and get the result. Each run gets a cloud browser, a session for follow-ups, and a workspace for files.

```python
from browser_use_sdk.v4 import BrowserUse

with BrowserUse() as client:
    run = client.runs.create("Find the top Hacker News story")
    result = client.runs.wait_for_completion(run.id)
    print(result.result)
```

```bash
curl https://api.browser-use.com/api/v4/runs \
  -H "X-Browser-Use-API-Key: $BROWSER_USE_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"task":"Find the top Hacker News story"}'
```

The SDK is `browser-use-sdk` on PyPI and npm (`import { BrowserUse } from "browser-use-sdk/v4"`). It is a different API from the open-source `browser-use` library. The npm package `browser-use` is an unofficial port, not ours. Docs: [Run a task](https://docs.browser-use.com/cloud/agent/quickstart) · [API V4 reference](https://docs.browser-use.com/cloud/api-v4-overview).

API V2 and V3 remain available for existing integrations: [V2](https://docs.browser-use.com/cloud/api-v2-overview), [V3](https://docs.browser-use.com/cloud/api-reference).

## MCP server

The hosted MCP server runs agent sessions on the legacy API V3. `https://api.browser-use.com/v3/mcp`, authenticated with the `x-browser-use-api-key` header:

```bash
claude mcp add -t http browser-use https://api.browser-use.com/v3/mcp -H "x-browser-use-api-key: YOUR_API_KEY"
```

To let your own agent drive a browser, use the local server instead: [`browser-use --cli-mcp`](https://docs.browser-use.com/open-source/mcp). [Hosted MCP server docs](https://docs.browser-use.com/cloud/guides/mcp-server)
