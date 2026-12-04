<div align="center">

# 🐝 Imperal SDK (`imperal-sdk`)

### Part of Imperal - The Ecosystem for AI, Agents, and People

**Build apps and extensions for Imperal Cloud in plain, typed Python: your function signatures become the tool schema, your return values become the UI, and the same app works in the terminal, the web workspace, and Telegram.**

[![PyPI](https://img.shields.io/pypi/v/imperal-sdk?color=FFB800&label=PyPI&logo=pypi&logoColor=white)](https://pypi.org/project/imperal-sdk/)
[![Python](https://img.shields.io/badge/python-3.6%20%7C%203.7%20%7C%203.8%20%7C%203.9%20%7C%203.10%20%7C%203.11%20%7C%203.12%20%7C%203.13%20%7C%203.14-3776ab?logo=python&logoColor=white)](https://pypi.org/project/imperal-sdk/)
[![License: AGPL-3.0](https://img.shields.io/badge/license-AGPL--3.0-blue.svg)](LICENSE)
[![Protocol: ICNLI](https://img.shields.io/badge/protocol-ICNLI-ff6b00)](https://icnli.org)
[![Imperal Ecosystem](https://img.shields.io/badge/Imperal-Ecosystem-FFB800)](https://imperal.io)

[Documentation](https://docs.imperal.io) · [ICNLI Protocol](https://icnli.org) · [Imperal Panel](https://panel.imperal.io) · [Marketplace](https://panel.imperal.io/marketplace)

</div>

---

## 🌐 One ecosystem, one SDK

Imperal is one ecosystem that unites AI, agents, and people. An app you write with `imperal-sdk` is one more piece of it: people reach it from the [web workspace](https://github.com/imperalcloud/imperal-panel), from [Webbee Code](https://github.com/imperalcloud/webbee-code) in the terminal, from Telegram, and AI agents call it through [imperal-mcp](https://github.com/imperalcloud/imperal-mcp). Its results render with [`@imperal/ui-kit`](https://github.com/imperalcloud/imperal-ui-kit) on every surface. [ICNLI](https://icnli.org) is the open protocol that ties these parts together.

What the SDK takes off your hands:

- **No hand-written manifest.** Tool names, parameter schemas, descriptions and scopes come from your Python signatures, type hints and docstrings.
- **No frontend code for results.** Return a dict or a list of dicts and it renders as a metric card or a table. Need more control? Return declarative UI.
- **Platform services in one argument.** `ctx: Context` gives your tool identity, storage, AI completion, notifications, billing and more, and it never appears in the tool schema the model sees.
- **One app, every surface.** The same tool works in the terminal, the panel and Telegram; `ctx.surface` tells you where it runs.
- **Runs almost anywhere.** `requires-python >= 3.6`, tested on 3.6 through 3.14.

---

## 🚀 Quick start

### 1. Install

```bash
pip install imperal-sdk
```

### 2. Your first app (`server_pulse.py`)

```python
from imperal_sdk import App, Context

app = App("server-pulse", name="Server Pulse", category="devops")

@app.tool(pricing=5, destructive=False)
def check_host(host: str, port: int = 443, ctx: Context = None) -> dict:
    """Check server availability and SSL certificate expiration."""
    is_online = True   # your real check goes here
    ssl_days = 89

    return {
        "status": "online" if is_online else "down",
        "host": host,
        "ssl_days": ssl_days,
        "metric": f"{ssl_days} days left",
    }
```

### What you get from those lines

- ✅ **A manifest** - `app.to_manifest()` returns it, built from the code.
- ✅ **A typed schema** - `host` (required string) and `port` (integer, default `443`).
- ✅ **A description** - the docstring becomes the tool description.
- ✅ **A scope** - `server-pulse:check_host` is registered for the tool.
- ✅ **A hidden context** - `ctx` is injected at run time and left out of the schema.
- ✅ **A UI** - the returned dict carries a `metric_card` projection under `_ui`, which the panel renders as a card.

### 3. The CLI

```bash
imperal init my-app          # scaffold a project (--template chat|tool)
imperal validate .           # check the extension against the SDK rules (--fix fills boilerplate)
imperal dev                  # local development server with hot reload
imperal test                 # run the extension tests
imperal build .              # generate the imperal.json manifest
imperal deploy               # deploy to your Imperal Cloud account
imperal logs                 # recent deploy history and how to read the logs
imperal schedules            # your scheduled jobs and their next runs
```

---

## 💎 Core features

### 1. ⚡ Schemas from type hints

```python
from typing import List, Optional

@app.tool()
async def deploy_services(
    environment: str,
    replicas: int = 3,
    tags: Optional[List[str]] = None,
    dry_run: bool = False,
) -> dict:
    """Deploy service instances to the given environment."""
    ...
```

Becomes:

```json
{
  "name": "deploy_services",
  "description": "Deploy service instances to the given environment.",
  "parameters": {
    "type": "object",
    "properties": {
      "environment": { "type": "string" },
      "replicas": { "type": "integer", "default": 3 },
      "tags": { "type": "array", "items": { "type": "string" } },
      "dry_run": { "type": "boolean", "default": false }
    },
    "required": ["environment"]
  }
}
```

### 2. 🎨 UI as data

| Your return value | What people see |
| :--- | :--- |
| A dict with `status`, `metric`, `count`, `value` or `state` | 🎴 **Metric card** with a badge, a headline metric and details |
| A list of dicts | 📊 **Table** with columns taken from the first row |
| A dict with `_ui` (or `declarative_ui`) | 🧩 **Your own declarative UI**, built from [`@imperal/ui-kit`](https://github.com/imperalcloud/imperal-ui-kit) components |

### 3. 🔮 The context

```python
@app.tool()
async def analyze_cluster(cluster_id: str, ctx: Context = None) -> dict:
    last_run = await ctx.store.get(f"scan:{cluster_id}")          # per-app storage
    verdict = await ctx.ai.complete(f"Diagnose cluster {cluster_id}")  # AI completion
    return {
        "status": "analyzed",
        "verdict": verdict.text,
        "initiated_by": ctx.user.email,
        "metric": "clean",
    }
```

`Context` also carries `ctx.notify`, `ctx.billing`, `ctx.storage`, `ctx.http`, `ctx.config`, `ctx.cache`, `ctx.secrets`, `ctx.extensions`, `ctx.time` and `ctx.progress()`. See the [documentation](https://docs.imperal.io) for each.

### 4. 🔀 Every surface

`ctx.surface` is `"terminal"`, `"panel"`, `"telegram"` or `"ambient"`, so a tool can shape its answer for the place it is used. Declarative UI renders in the panel; the terminal and Telegram get a compact form of the same result.

### 5. 🔗 Tools that work together

Tools are chain-callable by default (`chain_callable=True`): a request in plain language can use tools from different apps one after another, each with typed inputs and outputs.

```text
"Fetch my domains from the DNS checker, pass them to the SSL auditor, and tell me on Telegram if one expires soon."
```

### 6. 🧱 Classic extensions still work

`App` is a subclass of `imperal_sdk.Extension`, so existing extensions built on `Extension` keep working next to new `App` code.

---

## 🧪 Local testing, no network

```python
from imperal_sdk.testing import MockContext
from server_pulse import check_host

def test_check_host_locally():
    ctx = MockContext(user_id="test_user", role="admin")
    result = check_host(host="imperal.io", port=443, ctx=ctx)

    assert result["status"] == "online"
    assert result["_ui"]["type"] == "metric_card"
    assert result["_ui"]["badge"] == "online"
```

```bash
pytest -v
```

`MockContext` stands in for the platform: store, AI, billing, notifications, storage, HTTP and config are in-memory mocks.

---

## 🏗️ Where your app lives

```
                 People and AI agents
   (web workspace · Webbee Code · Telegram · imperal-mcp)
                          │  plain-language requests, tool calls
                          ▼
                ┌───────────────────┐
                │   Imperal Cloud   │   accounts, memory, permissions, billing
                └─────────┬─────────┘
                          │  typed calls with a Context
                          ▼
                ┌───────────────────┐
                │   your App        │   imperal_sdk.App / Extension
                └─────────┬─────────┘
                          │  data + declarative UI
                          ▼
            rendered by @imperal/ui-kit on every surface
```

---

## 🌐 The Imperal Ecosystem

| Part | What it is | License |
| :--- | :--- | :--- |
| [Imperal Cloud](https://imperal.io) | The platform: accounts, memory, apps and the marketplace | Service |
| [imperal-panel](https://github.com/imperalcloud/imperal-panel) | The open web workspace for people and agents | AGPL-3.0 |
| [Webbee Code](https://github.com/imperalcloud/webbee-code) | The open-source terminal coding agent | GPL-3.0-or-later |
| [imperal-mcp](https://github.com/imperalcloud/imperal-mcp) | Memory, a code map, undo and a fact check for Claude Code, Cursor, Codex, Gemini CLI and other MCP clients | GPL-3.0-only |
| **[imperal-sdk](https://github.com/imperalcloud/imperal-sdk)** 📍 you are here | The Python SDK for apps and extensions | AGPL-3.0-only |
| [@imperal/ui-kit](https://github.com/imperalcloud/imperal-ui-kit) | The React renderer for declarative UI | Apache-2.0 |
| [@imperal/design-tokens](https://github.com/imperalcloud/imperal-design-tokens) | Shared design tokens and theme presets | Apache-2.0 |
| [ICNLI](https://icnli.org) | The open protocol of the ecosystem | CC BY-SA 4.0 |

---

## 📜 Compatibility & license

- **Python:** 3.6, 3.7, 3.8, 3.9, 3.10, 3.11, 3.12, 3.13 and 3.14.
- **Protocol:** [ICNLI](https://icnli.org), an open specification under CC BY-SA 4.0.
- **License:** [AGPL-3.0-only](LICENSE).
- **Security:** report vulnerabilities to support@imperal.io.

---

<div align="center">

**Imperal - The Ecosystem for AI, Agents, and People.**
*Created by Valentin Scerbacov and built at [Imperal](https://imperal.io) with the open-source community.* 🐝

</div>
