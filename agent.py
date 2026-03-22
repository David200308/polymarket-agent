"""
Claude Agent SDK — Multi-asset 5m Up/Down Prediction Agent.
Supports BTC, ETH, SOL markets on Polymarket.
Model is selectable at runtime.
"""
import anyio
import asyncio
import json
import datetime

from claude_agent_sdk import (
    tool,
    create_sdk_mcp_server,
    ClaudeSDKClient,
    ClaudeAgentOptions,
    AssistantMessage,
    ResultMessage,
    TextBlock,
)

import price_data
import polymarket as pm
import signals as sig_mod
from config import ASSETS

# Available models (displayed in dashboard)
AVAILABLE_MODELS = [
    "claude-opus-4-6",
    "claude-sonnet-4-6",
    "claude-haiku-4-5",
]
DEFAULT_MODEL = "claude-sonnet-4-6"


# ──────────────────────────────────────────────
# MCP Tool factory — creates asset-scoped tools
# ──────────────────────────────────────────────

def make_tools(asset: str):
    """Return a list of MCP tools scoped to the given asset."""

    @tool(
        f"get_{asset.lower()}_price",
        f"Get the current {asset}/USDT spot price from Binance.",
        {},
    )
    async def tool_price(_args: dict) -> dict:
        p = await price_data.get_current_price(asset)
        return {"content": [{"type": "text", "text": f"Current {asset}/USDT: ${p:,.4f}"}]}

    @tool(
        f"get_{asset.lower()}_candles",
        f"Fetch the last N {asset}/USDT 5-minute OHLCV candles plus RSI14, SMA5/10/20.",
        {"limit": int},
    )
    async def tool_candles(args: dict) -> dict:
        limit = min(int(args.get("limit", 50)), 100)
        candles = await price_data.get_candles(asset, "5m", limit)
        indicators = price_data.compute_indicators(candles)
        table = price_data.format_candles_for_prompt(candles)
        return {
            "content": [{
                "type": "text",
                "text": json.dumps({"candles_table": table, "indicators": indicators,
                                    "candle_count": len(candles)}, indent=2)
            }]
        }

    @tool(
        f"get_{asset.lower()}_market",
        f"Find the active Polymarket {asset} 5-minute up/down market and return implied probabilities.",
        {"resolution_ts": int},
    )
    async def tool_market(args: dict) -> dict:
        ts = args.get("resolution_ts") or None
        market_info = await anyio.to_thread.run_sync(lambda: pm.find_market(asset, ts))
        return {"content": [{"type": "text", "text": pm.format_market_info(market_info)}]}

    @tool(
        f"get_{asset.lower()}_chainlink",
        (
            f"Compare the Chainlink on-chain {asset}/USD oracle (Polygon) vs live CEX aggregate "
            f"(Binance + Coinbase + Kraken). Positive gap = CEX leading up = momentum UP signal. "
            f"Returns discrepancy_pct, signal (UP/DOWN/NEUTRAL), signal_strength (0–1)."
        ),
        {},
    )
    async def tool_chainlink(_args: dict) -> dict:
        result = await sig_mod.get_chainlink_discrepancy_signal(asset)
        return {"content": [{"type": "text", "text": json.dumps(result, indent=2)}]}

    @tool(
        f"get_{asset.lower()}_clob_imbalance",
        (
            f"Compute CLOB order book imbalance for both {asset} UP and DOWN tokens. "
            f"Measures bid vs ask volume within 5% of mid. Returns combined_signal (UP/DOWN/NEUTRAL) "
            f"and combined_strength (0–1). Call get_{asset.lower()}_market first."
        ),
        {"resolution_ts": int},
    )
    async def tool_clob(args: dict) -> dict:
        ts = args.get("resolution_ts") or None
        market_info = await anyio.to_thread.run_sync(lambda: pm.find_market(asset, ts))
        if not market_info:
            return {"content": [{"type": "text", "text": '{"error": "No active market"}'}]}
        result = await sig_mod.get_clob_imbalance_signal(market_info, asset)
        return {"content": [{"type": "text", "text": json.dumps(result, indent=2)}]}

    return [tool_price, tool_candles, tool_market, tool_chainlink, tool_clob]


# ──────────────────────────────────────────────
# System prompt
# ──────────────────────────────────────────────

def make_system_prompt(asset: str) -> str:
    a = asset
    al = asset.lower()
    return f"""You are an expert quantitative trader specializing in short-term {a} price prediction on Polymarket.

Your job: predict whether {a} will be HIGHER or LOWER at the close of the next 5-minute candle.

## Data Collection (call all tools):
1. get_{al}_price — current Binance spot price.
2. get_{al}_candles (limit=50) — recent 5m OHLCV + RSI14, SMA5/10/20, volume.
3. get_{al}_market — implied UP/DOWN probabilities from the Polymarket CLOB.
4. get_{al}_chainlink — Chainlink on-chain oracle vs CEX price gap (lag/momentum signal).
5. get_{al}_clob_imbalance — order book bid/ask volume pressure near mid (flow signal).

## Alpha Signals:
- **Chainlink discrepancy**: Oracle updates ~27s on Polygon; CEX is real-time.
  If CEX is up ≥0.05% vs Chainlink → upward momentum, lean UP.
  If CEX is down ≥0.05% vs Chainlink → downward momentum, lean DOWN.

- **CLOB imbalance**: More near-mid bids than asks on UP token → buy pressure.
  combined_signal UP with strength >0.4 → meaningful bullish flow.
  combined_signal DOWN with strength >0.4 → meaningful bearish flow.

## Decision Framework:
- {a} 5m is near-50/50. Only bet when MULTIPLE signals confirm same direction.
- Single weak signal → NO_BET.
- Two signals same direction → lean that direction.
- Three+ confirming → high conviction.
- Never bet against a strong Chainlink discrepancy (cleanest momentum signal).

## Output — ONLY this JSON, no other text:
{{
  "direction": "UP" or "DOWN",
  "confidence": 0.50 to 1.00,
  "reasoning": "concise multi-signal synthesis",
  "market_edge": "your probability vs market implied probability",
  "suggested_bet": "UP" or "DOWN" or "NO_BET",
  "signals_used": ["chainlink", "clob_imbalance", "momentum", ...]
}}

Rules: NO_BET if edge <10% or signals conflict or confidence <0.65. confidence 0.55=slight edge (NO_BET), 0.65=minimum to bet, 0.75+=high conviction.
"""


# ──────────────────────────────────────────────
# Prediction runner
# ──────────────────────────────────────────────

async def run_prediction(asset: str = "BTC", model: str = DEFAULT_MODEL) -> dict:
    """
    Run one prediction cycle for the given asset.
    Returns a dict: direction, confidence, reasoning, market_edge, suggested_bet, etc.
    """
    tools = make_tools(asset)
    server = create_sdk_mcp_server(f"polymarket-{asset.lower()}", tools=tools)

    now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    next_ts = pm.next_5m_window_ts()
    next_window = datetime.datetime.fromtimestamp(next_ts).strftime("%H:%M:%S")

    prompt = (
        f"Current time: {now}\n"
        f"Asset: {asset}\n"
        f"Next 5m window resolves at: {next_window} (unix: {next_ts})\n\n"
        f"Predict: will {asset} be UP or DOWN at the close of the next 5-minute candle?\n"
        f"Use your tools to gather data, then output your JSON prediction."
    )

    options = ClaudeAgentOptions(
        mcp_servers={f"polymarket-{asset.lower()}": server},
        system_prompt=make_system_prompt(asset),
        model=model,
        max_turns=12,
        permission_mode="bypassPermissions",
    )

    result_text = ""
    async with ClaudeSDKClient(options=options) as client:
        await client.query(prompt)
        async for message in client.receive_response():
            if isinstance(message, AssistantMessage):
                for block in message.content:
                    if isinstance(block, TextBlock):
                        result_text += block.text
            elif isinstance(message, ResultMessage):
                if message.result and not result_text:
                    result_text = message.result

    prediction = _extract_json(result_text)
    prediction["asset"] = asset
    prediction["model"] = model
    prediction["raw_response"] = result_text
    prediction["resolution_ts"] = next_ts
    prediction["timestamp"] = now
    return prediction


async def run_all_predictions(
    assets: list[str] | None = None,
    model: str = DEFAULT_MODEL,
) -> dict[str, dict]:
    """
    Run predictions for all given assets in parallel.
    Returns {asset: prediction_dict}.
    """
    if assets is None:
        assets = list(ASSETS.keys())

    tasks = [run_prediction(asset, model) for asset in assets]
    results = await asyncio.gather(*tasks, return_exceptions=True)

    output = {}
    for asset, result in zip(assets, results):
        if isinstance(result, Exception):
            output[asset] = {
                "asset": asset,
                "error": str(result),
                "direction": None,
                "suggested_bet": "NO_BET",
            }
        else:
            output[asset] = result
    return output


def _extract_json(text: str) -> dict:
    """Parse the JSON prediction from Claude's response."""
    import re
    text = re.sub(r"```(?:json)?", "", text).strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    match = re.search(r'\{[^{}]*"direction"[^{}]*\}', text, re.DOTALL)
    if match:
        try:
            return json.loads(match.group())
        except json.JSONDecodeError:
            pass
    direction = "UP" if "UP" in text.upper() else "DOWN"
    return {
        "direction": direction,
        "confidence": 0.5,
        "reasoning": text[:300],
        "market_edge": "JSON parse failed",
        "suggested_bet": "NO_BET",
        "signals_used": [],
    }


if __name__ == "__main__":
    import sys
    asset = sys.argv[1].upper() if len(sys.argv) > 1 else "BTC"
    model = sys.argv[2] if len(sys.argv) > 2 else DEFAULT_MODEL
    result = anyio.run(run_prediction, asset, model)
    print(json.dumps(result, indent=2))
