> 本文是 [CLOUD.md](CLOUD.md) 的简体中文翻译。

# Browser Use Cloud

Browser Use Cloud 是 Browser Use 提供的托管产品，包含两部分：

- **云浏览器：** 由我们托管的 Chromium，你可以通过 CDP 用 Playwright、Puppeteer 或任何 CDP 客户端来控制它。
- **Agents API：** 发送一个任务，托管智能体会在云浏览器中完成它并返回结果。

Browser Use Cloud 由我们托管；企业版也可以本地部署（on-prem）。Cloud 本身并不开源。开源的部分是这个仓库：[browser-use](README.md) Python 库和 CLI（MIT 许可）。该库默认在云浏览器上运行：`Browser()`。

最新文档：[docs.browser-use.com/llms.txt](https://docs.browser-use.com/llms.txt)。最新价格：[browser-use.com/pricing.md](https://browser-use.com/pricing.md)。

## 云浏览器

| | |
|---|---|
| 价格 | 每浏览器·小时 $0.06，按分钟计费，最低 1 分钟。无需订阅。[价格](https://browser-use.com/pricing.md) |
| 代理 | 默认开启美国住宅代理，其他国家通过 `proxyCountryCode` 指定。托管住宅代理 $5/GB；关闭代理或使用自己的代理（企业版）时为 $0.20/GB。[代理](https://docs.browser-use.com/cloud/browser/proxies) · [价格](https://browser-use.com/pricing.md) |
| CAPTCHA | 默认自动解决。设置 `"solveCaptchas": false` 可自行处理。不保证能通过每一种挑战。[CAPTCHA 处理](https://docs.browser-use.com/cloud/browser/captcha-handling) |
| 配置文件 | 保存 Cookie、本地存储和登录状态，之后启动的新浏览器会直接处于已登录状态。[配置文件](https://docs.browser-use.com/cloud/browser/sticky-identity) |
| 实时视图 | `liveUrl` 显示正在运行的浏览器。[实时预览](https://docs.browser-use.com/cloud/browser/live-preview) |
| 录制 | 默认关闭。使用 `enable_recording=True` / `enableRecording: true` 开启。[录制](https://docs.browser-use.com/cloud/browser/live-preview) |
| 超时 | 默认 60 分钟，可通过 `timeout` 设置，最长 240 分钟（4 小时）。额度按所请求的超时时长预留，未使用的部分会退还。[创建浏览器](https://docs.browser-use.com/cloud/api-v4/browsers/create-browser-session) |
| 并发 | 智能体和浏览器共享同一个项目的并发会话上限，范围从 10 到 1,000，随累计付款金额提高；企业版可超过 1,000。[并发](https://docs.browser-use.com/cloud/guides/concurrency) |
| 注册 | 符合条件的 Google、GitHub、Microsoft 或 Apple 注册可获得一次性 $1 额度。[价格](https://browser-use.com/pricing.md) |

[企业版提供更低价格，通过用量承诺可享优惠。](https://browser-use.com/enterprise#talk-to-sales)

Stealth 能力：在 Browser Use 自家的 [Stealth Bench V2](https://browser-use.com/benchmarks/browsers)（100 个受机器人防护的网站，每个访问 2 次，2026 年 9 月 25 日）上，Browser Use Cloud 的访问通过率为 90.5%，Anchor 为 82%，Kernel 为 80.5%，Browserbase 为 78.5%。所有提供商都开启了自己的代理、隐身和 CAPTCHA 求解器；Browserbase 以标准模式运行，其 Verified 模式未测试。需要注意：这些网站是按“Browser Use Cloud 过去能通过、而使用美国代理的原版 Chrome 无法通过”挑选的，因此它们故意偏难，并不是对全网或反机器人厂商的均衡抽样。运行器与访问日志：[github.com/browser-use/browser-infra-stealth-bench](https://github.com/browser-use/browser-infra-stealth-bench)。

### 使用 Playwright 连接

在 [cloud.browser-use.com](https://cloud.browser-use.com/settings?tab=api-keys&new=1) 获取 API 密钥，然后：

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

将返回的 `cdp_url` 原样传给客户端，并对其保密：它的查询参数中包含访问令牌，任何拿到它的人都能控制该浏览器。

关闭 Playwright 或 CDP 连接并不会停止云浏览器。使用 `client.browsers.stop(id)` 或 `PATCH /api/v4/browsers/{id}` 并附带 `{"action": "stop"}` 来停止它。Selenium 无法连接到远程的 WebSocket CDP URL；请使用 Playwright 或 Puppeteer。TypeScript、Puppeteer 和 curl 版本：[浏览器快速入门](https://docs.browser-use.com/cloud/browser/quickstart)。

## Agents API（V4）

用自然语言给出任务，即可得到结果。每次运行都会获得一个云浏览器、一个用于后续追问的会话，以及一个用于存放文件的工作区。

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

SDK 在 PyPI 和 npm 上名为 `browser-use-sdk`（`import { BrowserUse } from "browser-use-sdk/v4"`）。它与开源的 `browser-use` 库是不同的 API。npm 包 `browser-use` 是非官方移植版，并非我们提供。文档：[运行任务](https://docs.browser-use.com/cloud/agent/quickstart) · [API V4 参考](https://docs.browser-use.com/cloud/api-v4-overview)。

API V2 和 V3 仍可供现有集成使用：[V2](https://docs.browser-use.com/cloud/api-v2-overview)、[V3](https://docs.browser-use.com/cloud/api-reference)。

## MCP 服务器

托管 MCP 服务器在旧版 API V3 上运行智能体会话。地址为 `https://api.browser-use.com/v3/mcp`，使用 `x-browser-use-api-key` 请求头进行认证：

```bash
claude mcp add -t http browser-use https://api.browser-use.com/v3/mcp -H "x-browser-use-api-key: YOUR_API_KEY"
```

如果要让自己的智能体驱动浏览器，请改用本地服务器：[`browser-use --cli-mcp`](https://docs.browser-use.com/open-source/mcp)。[托管 MCP 服务器文档](https://docs.browser-use.com/cloud/guides/mcp-server)
