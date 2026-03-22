"""
Alpha signal computation for 5m direction prediction.
Supports BTC, ETH, SOL.

Signals:
  1. Chainlink vs CEX price discrepancy — detects oracle lag vs momentum.
  2. CLOB order book imbalance — near-mid bid/ask volume pressure.
"""
import asyncio
import aiohttp
import anyio
from typing import Optional
from config import ASSETS, POLYGON_RPC, BINANCE_API, COINBASE_API, KRAKEN_API

CHAINLINK_SELECTOR = "0xfeaf968c"  # latestRoundData()


async def _get_chainlink_price(asset: str) -> Optional[float]:
    """Query the Chainlink aggregator for the given asset on Polygon."""
    contract = ASSETS[asset]["chainlink_contract"]
    decimals = ASSETS[asset]["decimals"]
    payload = {
        "jsonrpc": "2.0",
        "method": "eth_call",
        "params": [{"to": contract, "data": CHAINLINK_SELECTOR}, "latest"],
        "id": 1,
    }
    try:
        async with aiohttp.ClientSession() as session:
            async with session.post(
                POLYGON_RPC, json=payload, timeout=aiohttp.ClientTimeout(total=6)
            ) as resp:
                data = await resp.json()

        hex_result = data.get("result", "")
        if not hex_result or hex_result == "0x":
            return None

        raw = hex_result[2:] if hex_result.startswith("0x") else hex_result
        if len(raw) < 128:
            return None

        # answer is the second 32-byte slot
        answer_int = int(raw[64:128], 16)
        return answer_int / (10 ** decimals)
    except Exception:
        return None


async def _get_multi_exchange_price(asset: str) -> dict:
    """Fetch price from Binance, Coinbase, and Kraken simultaneously."""
    cfg = ASSETS[asset]
    prices: dict[str, Optional[float]] = {"binance": None, "coinbase": None, "kraken": None}

    async def fetch_binance(session: aiohttp.ClientSession) -> None:
        try:
            url = f"{BINANCE_API}/ticker/price"
            async with session.get(url, params={"symbol": cfg["binance_symbol"]},
                                   timeout=aiohttp.ClientTimeout(total=5)) as r:
                prices["binance"] = float((await r.json())["price"])
        except Exception:
            pass

    async def fetch_coinbase(session: aiohttp.ClientSession) -> None:
        try:
            url = f"{COINBASE_API}/{cfg['coinbase_pair']}/spot"
            async with session.get(url, timeout=aiohttp.ClientTimeout(total=5)) as r:
                prices["coinbase"] = float((await r.json())["data"]["amount"])
        except Exception:
            pass

    async def fetch_kraken(session: aiohttp.ClientSession) -> None:
        try:
            async with session.get(KRAKEN_API, params={"pair": cfg["kraken_pair"]},
                                   timeout=aiohttp.ClientTimeout(total=5)) as r:
                d = await r.json()
                pair = list(d["result"].values())[0]
                prices["kraken"] = float(pair["c"][0])
        except Exception:
            pass

    async with aiohttp.ClientSession() as session:
        async with anyio.create_task_group() as tg:
            tg.start_soon(fetch_binance, session)
            tg.start_soon(fetch_coinbase, session)
            tg.start_soon(fetch_kraken, session)

    valid = {k: v for k, v in prices.items() if v is not None}
    avg = sum(valid.values()) / len(valid) if valid else None
    return {**prices, "average": avg, "sources": len(valid)}


async def get_chainlink_discrepancy_signal(asset: str = "BTC") -> dict:
    """
    Compare Chainlink on-chain oracle vs multi-exchange CEX average.
    Positive discrepancy → CEX leading upward (momentum UP signal).
    """
    chainlink_price, cex_data = await asyncio.gather(
        _get_chainlink_price(asset),
        _get_multi_exchange_price(asset),
    )
    cex_avg = cex_data.get("average")

    result: dict = {
        "asset": asset,
        "chainlink_price": chainlink_price,
        "cex_prices": {k: cex_data.get(k) for k in ("binance", "coinbase", "kraken")},
        "cex_average": cex_avg,
        "discrepancy_usd": None,
        "discrepancy_pct": None,
        "signal": "NEUTRAL",
        "signal_strength": 0.0,
        "note": "",
    }

    if chainlink_price is None:
        result["note"] = "Chainlink unavailable"
        return result

    if cex_avg is None:
        result["note"] = "CEX data unavailable"
        return result

    disc = cex_avg - chainlink_price
    disc_pct = disc / chainlink_price * 100

    result["discrepancy_usd"] = round(disc, 4)
    result["discrepancy_pct"] = round(disc_pct, 4)

    abs_pct = abs(disc_pct)
    if abs_pct < 0.03:
        signal, strength = "NEUTRAL", 0.0
    elif abs_pct < 0.10:
        signal = "UP" if disc > 0 else "DOWN"
        strength = min(abs_pct / 0.10, 1.0) * 0.4
    else:
        signal = "UP" if disc > 0 else "DOWN"
        strength = min(abs_pct / 0.20, 1.0) * 0.8

    result["signal"] = signal
    result["signal_strength"] = round(strength, 3)
    result["note"] = (
        f"CEX {cex_avg:,.4f} vs CL {chainlink_price:,.4f} → {disc_pct:+.4f}% ({signal})"
    )
    return result


# ── CLOB Order Book Imbalance ─────────────────────────────────────────────────


def compute_orderbook_imbalance(orderbook: dict, mid_price: float, window_pct: float = 5.0) -> dict:
    """
    Compute bid/ask volume imbalance from a raw orderbook dict.

    Filter levels within `window_pct`% of the mid price and compute:
        imbalance = (bid_vol - ask_vol) / (bid_vol + ask_vol)

    Positive → more buy pressure (UP signal).
    Negative → more sell pressure (DOWN signal).

    Args:
        orderbook: raw dict returned by `polymarket clob book <token_id>` (JSON output)
        mid_price: theoretical mid = (best_bid + best_ask) / 2 or implied probability
        window_pct: how many % from mid to include (e.g., 5 means ±5 cents on a $1 market)

    Returns:
        dict with bids_vol, asks_vol, imbalance, signal, signal_strength
    """
    # The CLI returns a structure like:
    # {"bids": [{"price": "0.52", "size": "100"}, ...], "asks": [...]}
    bids = orderbook.get("bids") or orderbook.get("bid") or []
    asks = orderbook.get("asks") or orderbook.get("ask") or []

    # Convert to (price, size) tuples
    def parse_levels(levels):
        result = []
        for lv in levels:
            if isinstance(lv, dict):
                p = float(lv.get("price", 0))
                s = float(lv.get("size", lv.get("amount", 0)))
            elif isinstance(lv, (list, tuple)) and len(lv) >= 2:
                p, s = float(lv[0]), float(lv[1])
            else:
                continue
            if p > 0 and s > 0:
                result.append((p, s))
        return result

    bid_levels = parse_levels(bids)
    ask_levels = parse_levels(asks)

    # Filter near mid
    window = mid_price * window_pct / 100.0
    low = mid_price - window
    high = mid_price + window

    near_bids = [(p, s) for p, s in bid_levels if low <= p <= high]
    near_asks = [(p, s) for p, s in ask_levels if low <= p <= high]

    bid_vol = sum(s for _, s in near_bids)
    ask_vol = sum(s for _, s in near_asks)
    total_vol = bid_vol + ask_vol

    if total_vol < 1.0:
        return {
            "bids_vol": 0.0,
            "asks_vol": 0.0,
            "imbalance": 0.0,
            "signal": "NEUTRAL",
            "signal_strength": 0.0,
            "note": "Insufficient near-mid liquidity",
        }

    imbalance = (bid_vol - ask_vol) / total_vol  # -1 to +1

    abs_imb = abs(imbalance)
    if abs_imb < 0.05:
        signal = "NEUTRAL"
        strength = 0.0
    elif abs_imb < 0.20:
        signal = "UP" if imbalance > 0 else "DOWN"
        strength = min(abs_imb / 0.20, 1.0) * 0.4
    else:
        signal = "UP" if imbalance > 0 else "DOWN"
        strength = min(abs_imb / 0.40, 1.0) * 0.8

    return {
        "bids_vol": round(bid_vol, 1),
        "asks_vol": round(ask_vol, 1),
        "imbalance": round(imbalance, 4),
        "signal": signal,
        "signal_strength": round(strength, 3),
        "note": (
            f"Near-mid ({mid_price:.3f}±{window_pct}%): "
            f"bids={bid_vol:.0f} asks={ask_vol:.0f} imbalance={imbalance:+.3f} ({signal})"
        ),
    }


async def get_clob_imbalance_signal(market_info: dict, asset: str = "BTC") -> dict:
    """
    Compute order book imbalance for both UP and DOWN tokens.

    Fetches both orderbooks via the polymarket CLI and computes:
    - UP token imbalance (bid pressure on UP = bullish)
    - DOWN token imbalance (bid pressure on DOWN = bearish for price)
    - combined_signal: weighted combo of the two

    Returns a single summary dict.
    """
    import polymarket as pm

    up_token = market_info.get("up_token_id")
    down_token = market_info.get("down_token_id")

    up_price = float(market_info.get("up_yes_price") or 0.5)
    down_price = float(market_info.get("down_yes_price") or 0.5)
    mid_up = up_price
    mid_down = down_price

    result = {
        "up_imbalance": None,
        "down_imbalance": None,
        "combined_signal": "NEUTRAL",
        "combined_strength": 0.0,
        "note": "",
    }

    async def fetch_up():
        if not up_token:
            return
        ob = await anyio.to_thread.run_sync(lambda: pm.get_orderbook(up_token))
        if ob:
            result["up_imbalance"] = compute_orderbook_imbalance(ob, mid_up)

    async def fetch_down():
        if not down_token:
            return
        ob = await anyio.to_thread.run_sync(lambda: pm.get_orderbook(down_token))
        if ob:
            result["down_imbalance"] = compute_orderbook_imbalance(ob, mid_down)

    async with anyio.create_task_group() as tg:
        tg.start_soon(fetch_up)
        tg.start_soon(fetch_down)

    up_imb = result.get("up_imbalance") or {}
    down_imb = result.get("down_imbalance") or {}

    up_score = up_imb.get("imbalance", 0.0)   # positive = more bids on UP → bullish
    down_score = down_imb.get("imbalance", 0.0)  # positive = more bids on DOWN → bearish

    # Combined: upward pressure - downward pressure
    combined = up_score - down_score  # range -2 to +2, normalize to -1 to +1
    combined_norm = max(-1.0, min(1.0, combined / 2.0))

    abs_c = abs(combined_norm)
    if abs_c < 0.05:
        sig = "NEUTRAL"
        strength = 0.0
    elif abs_c < 0.25:
        sig = "UP" if combined_norm > 0 else "DOWN"
        strength = min(abs_c / 0.25, 1.0) * 0.4
    else:
        sig = "UP" if combined_norm > 0 else "DOWN"
        strength = min(abs_c / 0.50, 1.0) * 0.8

    result["combined_signal"] = sig
    result["combined_strength"] = round(strength, 3)
    result["note"] = (
        f"UP token imb={up_score:+.3f}, DOWN token imb={down_score:+.3f} → {sig}"
    )

    return result


async def get_all_signals(market_info: dict, asset: str = "BTC") -> dict:
    """Compute all alpha signals in parallel for the given asset."""
    chainlink_sig, clob_sig = await asyncio.gather(
        get_chainlink_discrepancy_signal(asset),
        get_clob_imbalance_signal(market_info, asset),
    )
    return {
        "chainlink_discrepancy": chainlink_sig,
        "clob_imbalance": clob_sig,
    }
