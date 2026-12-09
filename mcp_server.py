import os
import json
import base64
import httpx
from typing import Optional, Literal, Any
from mcp.server.fastmcp import FastMCP
from web3 import Web3

# Optional: load .env when present. Inspector/Claude often pass env via -e / config instead.
try:
    from dotenv import load_dotenv
    load_dotenv(".env")
except ImportError:
    pass

# Import x402 SDK components
from x402 import x402Client
from x402.http.clients import x402HttpxClient
from x402.mechanisms.evm import EthAccountSigner
from x402.mechanisms.evm.exact.register import register_exact_evm_client

mcp = FastMCP("Data4Agents")

# Configuration
# Strip accidental shell quotes and trailing slashes
raw_url = os.environ.get("TARGET_API_BASE_URL", "http://127.0.0.1:8000")
if not raw_url:
    raw_url = "http://127.0.0.1:8000"
API_BASE_URL = raw_url.strip("\"'").rstrip("/")
if not API_BASE_URL.startswith("http"):
    API_BASE_URL = f"http://{API_BASE_URL}"
API_KEY = os.environ.get("DATA4AGENTS_API_KEY", "").strip("\"'")
PRIVATE_KEY = os.environ.get("WALLET_PRIVATE_KEY", "").strip("\"'")
NETWORK = os.environ.get("NETWORK", "").strip("\"'")

# Match server settle timeout (30s). Bare httpx default (5s) can turn a paid settle into a client exception.
HTTP_TIMEOUT = httpx.Timeout(30.0, connect=10.0)

# Published x402 prices on api.data4agents.dev (atomic USDC, 6 decimals).
# Keep in sync with ai-trade-api/endpoints/api.py require_x402_payment amounts.
USDC_DECIMALS = 1_000_000
ENDPOINT_PRICE_ATOMIC = {
    "/prices/realtime": 1000,    # $0.001
    "/models/recommend": 5000,   # $0.005
    "/latency/global": 2000,     # $0.002
}

def _parse_usdc_limit(raw: str, default: float = 0.05) -> int:
    try:
        return max(0, int(round(float(raw) * USDC_DECIMALS)))
    except (TypeError, ValueError):
        return int(round(default * USDC_DECIMALS))

# Per-process (MCP session) spend cap for autonomous x402 calls.
SESSION_SPEND_LIMIT_ATOMIC = _parse_usdc_limit(
    os.environ.get("X402_SESSION_SPEND_LIMIT_USDC", "0.05")
)
_session_spend_atomic = 0

# Reusable Literal Types for Dropdowns
RegionType = Literal["us-east", "us-west", "ap-southeast", "ap-northeast", "eu-central", "eu-west"]
ProviderType = Literal["Qwen", "Volcano Ark", "Zhipu", "DeepSeek", "MiniMax", "Moonshot"]
CategoryType = Literal["general", "image", "video"]

# Initialize x402 client if a private key is provided
x402_http = None
if PRIVATE_KEY:
    pk_bytes = bytes.fromhex(PRIVATE_KEY.removeprefix("0x"))
    w3 = Web3()
    account = w3.eth.account.from_key(pk_bytes)
    evm_signer = EthAccountSigner(account=account)

    client = x402Client()
    register_exact_evm_client(client, signer=evm_signer, networks=[NETWORK])
    x402_http = x402HttpxClient(x402_client=client, timeout=HTTP_TIMEOUT)


def _atomic_to_usdc(atomic: int) -> str:
    return f"{atomic / USDC_DECIMALS:.6f}".rstrip("0").rstrip(".") or "0"


def _session_spend_summary() -> str:
    return (
        f"session spend {_atomic_to_usdc(_session_spend_atomic)} / "
        f"{_atomic_to_usdc(SESSION_SPEND_LIMIT_ATOMIC)} USDC"
    )


def _price_for(endpoint: str) -> int:
    return ENDPOINT_PRICE_ATOMIC.get(endpoint, 0)


def _check_session_budget(endpoint: str) -> Optional[str]:
    """Return an error string if this call would exceed the session spend cap."""
    cost = _price_for(endpoint)
    if cost <= 0:
        return None
    if _session_spend_atomic + cost > SESSION_SPEND_LIMIT_ATOMIC:
        return (
            f"x402 session spend limit reached ({_session_spend_summary()}). "
            f"Next call to {endpoint} would cost about {_atomic_to_usdc(cost)} USDC. "
            "Do not retry until the MCP process is restarted or "
            "X402_SESSION_SPEND_LIMIT_USDC is raised."
        )
    return None


def _record_session_spend(endpoint: str) -> None:
    global _session_spend_atomic
    _session_spend_atomic += _price_for(endpoint)


def _decode_payment_response(headers: Any) -> tuple[Optional[str], bool]:
    """Parse API PAYMENT-RESPONSE header → (tx_hash, settled_flag)."""
    raw = None
    try:
        raw = headers.get("PAYMENT-RESPONSE") or headers.get("payment-response")
    except Exception:
        raw = None
    if not raw:
        return None, False
    try:
        decoded = base64.b64decode(raw).decode("utf-8")
        data = json.loads(decoded)
    except Exception:
        try:
            data = json.loads(raw)
        except Exception:
            return None, False
    if not isinstance(data, dict):
        return None, False
    tx = data.get("transaction") or data.get("tx_hash") or data.get("txHash")
    settled = bool(data.get("settled")) or bool(tx)
    return (str(tx) if tx else None), settled


def _payment_note(endpoint: str, tx_hash: Optional[str], settled: bool) -> str:
    cost = _price_for(endpoint)
    amount = _atomic_to_usdc(cost) if cost else "unknown"
    if tx_hash:
        paid = f"paid {amount} USDC, tx {tx_hash}"
    elif settled:
        paid = f"paid {amount} USDC (settled; tx not in receipt)"
    else:
        paid = f"payment receipt present for ~{amount} USDC"
    return (
        f"[x402] {paid}. Do not retry this tool call — a retry signs a new "
        f"authorization and charges again. ({_session_spend_summary()})"
    )


def _with_payment_context(
    body: str,
    endpoint: str,
    *,
    tx_hash: Optional[str] = None,
    settled: bool = False,
    paid: bool = False,
    maybe_paid: bool = False,
) -> str:
    notes: list[str] = []
    if paid or settled or tx_hash:
        _record_session_spend(endpoint)
        notes.append(_payment_note(endpoint, tx_hash, settled or bool(tx_hash)))
    elif maybe_paid:
        notes.append(
            "[x402] Request failed after the payment client ran. A settlement may "
            "already have occurred. Do not blindly retry this tool call — a retry "
            f"can charge again. ({_session_spend_summary()})"
        )
    if not notes:
        return body
    return f"{body}\n\n" + "\n".join(notes)


async def make_authed_request(endpoint: str, params: dict) -> str:
    """Routes requests through standard HTTP (if API Key) or the x402 SDK (if Web3)."""
    url = f"{API_BASE_URL}/v1{endpoint}"

    # 1. Strict Priority: API Key Mode (no on-chain spend counter)
    if API_KEY and API_KEY.strip() != "":
        headers = {
            "Authorization": f"Bearer {API_KEY}",
            "X-API-Key": API_KEY,
        }
        async with httpx.AsyncClient(timeout=HTTP_TIMEOUT) as std_client:
            try:
                response = await std_client.get(url, params=params, headers=headers)

                if response.status_code == 402:
                    return (
                        "HTTP 402 Error: API Key was provided but rejected "
                        "(invalid or zero credits). Web3 fallback disabled to prevent "
                        f"accidental spend. Raw Response: {response.text}"
                    )

                if response.status_code != 200:
                    return f"HTTP {response.status_code} Error: {response.text}"

                return response.text
            except Exception as e:
                return f"Request Failed: {str(e)}"

    # 2. Autonomous Micropayment Mode (x402 SDK)
    if not x402_http:
        return "Configuration Error: No DATA4AGENTS_API_KEY or WALLET_PRIVATE_KEY provided."

    budget_err = _check_session_budget(endpoint)
    if budget_err:
        return budget_err

    try:
        # SDK handles 402 intercept, payment, and retry for this HTTP attempt.
        response = await x402_http.get(url, params=params)
        tx_hash, settled = _decode_payment_response(response.headers)
        paid = bool(tx_hash or settled)

        if response.status_code != 200:
            return _with_payment_context(
                f"HTTP {response.status_code} Error: {response.text}",
                endpoint,
                tx_hash=tx_hash,
                settled=settled,
                paid=paid,
            )

        return _with_payment_context(
            response.text,
            endpoint,
            tx_hash=tx_hash,
            settled=settled,
            paid=paid,
        )
    except Exception as e:
        # Timeout / transport errors after settle are the double-charge risk.
        return _with_payment_context(
            f"x402 Autonomous Payment Failed: {str(e)}",
            endpoint,
            maybe_paid=True,
        )


@mcp.tool()
async def get_health() -> str:
    """Verify API health, network configurations, protocol versions, and accepted asset contracts."""
    try:
        url = f"{API_BASE_URL}/health"
        async with httpx.AsyncClient(timeout=HTTP_TIMEOUT) as client:
            response = await client.get(url)

            if response.status_code != 200:
                return f"HTTP {response.status_code} Error: {response.text}"

            return response.text
    except Exception as e:
        return f"Health Check Request Failed: {str(e)}"


@mcp.tool()
async def get_realtime_prices(
    provider: Optional[ProviderType] = None,
    model_type: Optional[CategoryType] = None,
    model: Optional[str] = None,
) -> str:
    """Fetch real-time LLM market pricing, 30-day trends, and caching tiers."""
    params = {k: v for k, v in {"provider": provider, "model_type": model_type, "model": model}.items() if v}
    return await make_authed_request("/prices/realtime", params)


@mcp.tool()
async def recommend_fastest_model(category: CategoryType, region: RegionType = "us-east") -> str:
    """Get ranked model recommendations based on live latency and cost metrics."""
    params = {"category": category, "region": region}
    return await make_authed_request("/models/recommend", params)


@mcp.tool()
async def get_live_status(region: RegionType = "us-east", provider: Optional[ProviderType] = None) -> str:
    """Check real-time provider latency metrics (TTFT, tokens/sec)."""
    params = {k: v for k, v in {"region": region, "provider": provider}.items() if v}
    return await make_authed_request("/latency/global", params)


if __name__ == "__main__":
    mcp.run()
