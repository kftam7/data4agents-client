# Data4Agents MCP Server

This repository contains the Model Context Protocol (MCP) server for the [Data4Agents](https://data4agents.dev) API. 

Data4Agents provides real-time LLM market pricing, model routing, and provider latency analytics designed natively for autonomous agents.

This MCP server acts as a client wrapper around the Data4Agents API, allowing developer-run agents (like Claude Desktop) to natively discover and call the API as built-in tools. It features an automated machine-to-machine payment loop that handles the API's x402 cryptographic micropayment protocol.

## Features

*   **Real-time Pricing (`get_realtime_prices`):** Fetch real-time LLM market pricing, 30-day trends, and caching tiers.
*   **Model Routing (`recommend_fastest_model`):** Get ranked model recommendations based on live latency and cost metrics across global regions.
*   **Live Latency Probes (`get_live_status`):** Check real-time provider latency metrics (TTFT, tokens/sec) from global edge probes.
*   **API Health (`get_health`):** Verify API health, network configurations, protocol versions, and accepted asset contracts.
*   **Autonomous x402 Payments:** Automatically intercepts `402 Payment Required` challenges, executes on-chain USDC transfers, and retries requests with cryptographic proof via the official x402 SDK.
*   **Hybrid Authentication:** Supports both Web3 micropayments and traditional Web2 fiat API keys.

## Prerequisites

*   Python 3.10+
*   A funded EVM wallet (for x402 micropayments) OR a traditional Data4Agents API Key.

## Installation

1.  Clone this repository:
    ```bash
    git clone [https://github.com/your-org/data4agents-client.git](https://github.com/your-org/data4agents-client.git)
    cd data4agents-client
    ```

2.  Install dependencies:
    ```bash
    pip install -r requirements.txt
    ```
    This pins `mcp` to **1.x** (`mcp>=1.2,<2`). `mcp_server.py` uses `FastMCP`, which was removed in mcp 2.x. If you already installed mcp 2 into the venv, reinstall with:
    ```bash
    pip install -U 'mcp>=1.2,<2'
    ```

## Configuration (Claude Desktop)

To use this MCP server with Claude Desktop, configure the `claude_desktop_config.json` file. 

### Option A: Web3 Autonomous Payments (x402)
This configuration allows your agent to autonomously pay for data using USDC on an EVM network.

**⚠️ SECURITY WARNING:** The `WALLET_PRIVATE_KEY` executes live EVM transactions. Strictly use a dedicated **burner wallet** funded with only a small amount of USDC and native gas tokens. **Never use your main wallet's private key.**

Add the following to your `claude_desktop_config.json` (located at `~/Library/Application Support/Claude/claude_desktop_config.json` on Mac or `%APPDATA%\Claude\claude_desktop_config.json` on Windows):

```json
{
  "mcpServers": {
    "data4agents": {
      "command": "python3",
      "args": [
        "/absolute/path/to/data4agents-client/mcp_server.py"
      ],
      "env": {
        "TARGET_API_BASE_URL": "[https://api.data4agents.dev](https://api.data4agents.dev)",
        "NETWORK": "eip155:8453",
        "WALLET_PRIVATE_KEY": "0xYourBurnerKeyWithFunds"
      }
    }
  }
}
```
*(Note: To test on Base Sepolia, change NETWORK to `eip155:84532`)*

### Option B: Traditional API Key (Web2)
If you prefer a traditional fiat subscription, omit the Web3 variables and provide your API key.

```json
{
  "mcpServers": {
    "data4agents": {
      "command": "python3",
      "args": [
        "/absolute/path/to/data4agents-client/mcp_server.py"
      ],
      "env": {
        "TARGET_API_BASE_URL": "[https://api.data4agents.dev](https://api.data4agents.dev)",
        "DATA4AGENTS_API_KEY": "sk_live_yourTraditionalApiKey"
      }
    }
  }
}
```

## Testing with MCP Inspector

This server exposes MCP over **stdio** via `python3 mcp_server.py` (the same launch path used by Claude Desktop). There is no separate SSE/HTTP MCP listener in this repo. You can test tools interactively with the official [MCP Inspector](https://modelcontextprotocol.io/docs/tools/inspector) without configuring Claude Desktop.

### Prerequisites

* Dependencies from [Installation](#installation) (`pip install -r requirements.txt`)
* Node.js available so you can run the Inspector with `npx`

### Launch Inspector (stdio)

From your machine, start the Inspector and point it at this server:

```bash
npx @modelcontextprotocol/inspector \
  python3 /absolute/path/to/data4agents-client/mcp_server.py
```

The Inspector opens a local UI and spawns `mcp_server.py` as a stdio subprocess.

You can also launch an empty Inspector and fill in the connection form manually:

* **Transport:** STDIO
* **Command:** `python3`
* **Arguments:** `/absolute/path/to/data4agents-client/mcp_server.py`

### Environment variables

Pass the same env vars used in [Configuration (Claude Desktop)](#configuration-claude-desktop). In the UI, add them under the connection’s environment fields. On the command line, use repeated `-e KEY=VALUE` flags.

**Option A — Web3 / x402:**

```bash
# Prefer the venv python that has requirements installed (not bare system python3)
npx @modelcontextprotocol/inspector \
  -e TARGET_API_BASE_URL=https://api.data4agents.dev \
  -e NETWORK=eip155:8453 \
  -e WALLET_PRIVATE_KEY=0xYourBurnerKeyWithFunds \
  "$(pwd)/.venv/bin/python" "$(pwd)/mcp_server.py"
```

**Option B — API key:**

```bash
npx @modelcontextprotocol/inspector \
  -e TARGET_API_BASE_URL=https://api.data4agents.dev \
  -e DATA4AGENTS_API_KEY=sk_live_yourTraditionalApiKey \
  python3 /absolute/path/to/data4agents-client/mcp_server.py
```

Supported env vars:

* `TARGET_API_BASE_URL` — API base URL (defaults to `http://127.0.0.1:8000` if unset)
* `DATA4AGENTS_API_KEY` — traditional API key auth
* `WALLET_PRIVATE_KEY` — burner wallet private key for x402 payments
* `NETWORK` — EVM network id for x402 (for example `eip155:8453`)
* `X402_SESSION_SPEND_LIMIT_USDC` — optional per-process USDC cap for autonomous x402 calls (default `0.05`). When reached, paid tools refuse further wallet spend until the MCP process restarts.

### x402 payment safeguards (MCP)

When using `WALLET_PRIVATE_KEY` (no API key):

* HTTP client timeout is **30s** (aligned with API settle), not httpx’s 5s default.
* Successful and failed paid responses append a `[x402] paid … tx … do not retry` note from the API `PAYMENT-RESPONSE` header when present.
* A per-session spend counter blocks further x402 calls once `X402_SESSION_SPEND_LIMIT_USDC` would be exceeded.

These reduce accidental double-charges when a model retries after a post-payment error. They do **not** make the Data4Agents API return a cached body for a reused payment nonce.

### Connect and call a tool

1. Click **Connect** in the Inspector.
2. Open **Tools** and list tools. You should see `get_health`, `get_realtime_prices`, `recommend_fastest_model`, and `get_live_status`.
3. Run `get_health` with no arguments. It calls the unauthenticated `/health` endpoint and is a good first smoke test of the MCP wiring before exercising paid tools.

CLI equivalent (no UI):

```bash
npx @modelcontextprotocol/inspector --cli \
  -e TARGET_API_BASE_URL=https://api.data4agents.dev \
  python3 /absolute/path/to/data4agents-client/mcp_server.py \
  --method tools/call --tool-name get_health
```

To list tools only:

```bash
npx @modelcontextprotocol/inspector --cli \
  -e TARGET_API_BASE_URL=https://api.data4agents.dev \
  python3 /absolute/path/to/data4agents-client/mcp_server.py \
  --method tools/list
```


## Demo for the Data4Agents Website

Registration and payment flow (sign-up → checkout → API key):

https://github.com/user-attachments/assets/f0cb9757-93b1-4e0c-9e6e-18917bd73f11

