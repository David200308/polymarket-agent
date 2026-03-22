"""
Generic multi-asset price data from Binance public API.
Supports BTC, ETH, SOL (any symbol with a USDT pair on Binance).
"""
import aiohttp
from config import BINANCE_API, CANDLE_LOOKBACK, ASSETS


def _binance_symbol(asset: str) -> str:
    return ASSETS[asset]["binance_symbol"]


async def get_candles(asset: str, interval: str = "5m", limit: int = CANDLE_LOOKBACK) -> list[dict]:
    """Fetch OHLCV candles from Binance. asset: 'BTC', 'ETH', 'SOL'"""
    url = f"{BINANCE_API}/klines"
    params = {"symbol": _binance_symbol(asset), "interval": interval, "limit": limit}

    async with aiohttp.ClientSession() as session:
        async with session.get(url, params=params) as resp:
            resp.raise_for_status()
            raw = await resp.json()

    return [
        {
            "open_time": c[0],
            "open": float(c[1]),
            "high": float(c[2]),
            "low": float(c[3]),
            "close": float(c[4]),
            "volume": float(c[5]),
            "close_time": c[6],
        }
        for c in raw
    ]


async def get_current_price(asset: str) -> float:
    """Fetch the latest spot price from Binance."""
    url = f"{BINANCE_API}/ticker/price"
    params = {"symbol": _binance_symbol(asset)}

    async with aiohttp.ClientSession() as session:
        async with session.get(url, params=params) as resp:
            resp.raise_for_status()
            data = await resp.json()

    return float(data["price"])


def compute_indicators(candles: list[dict]) -> dict:
    """Compute RSI14, SMA5/10/20, volume ratio, body/range for any asset."""
    closes = [c["close"] for c in candles]
    volumes = [c["volume"] for c in candles]

    def sma(data, period):
        if len(data) < period:
            return None
        return sum(data[-period:]) / period

    def rsi(data, period=14):
        if len(data) < period + 1:
            return None
        gains, losses = [], []
        for i in range(1, period + 1):
            diff = data[-period - 1 + i] - data[-period - 2 + i]
            (gains if diff > 0 else losses).append(abs(diff))
        avg_gain = sum(gains) / period if gains else 0
        avg_loss = sum(losses) / period if losses else 1e-9
        rs = avg_gain / avg_loss
        return 100 - (100 / (1 + rs))

    current = closes[-1]
    prev_close = closes[-2] if len(closes) >= 2 else closes[-1]
    change_pct = ((current - prev_close) / prev_close) * 100

    last = candles[-1]
    candle_body = last["close"] - last["open"]
    candle_range = last["high"] - last["low"]

    return {
        "current_price": current,
        "prev_close": prev_close,
        "change_pct_last_candle": round(change_pct, 4),
        "sma_5": sma(closes, 5),
        "sma_10": sma(closes, 10),
        "sma_20": sma(closes, 20),
        "rsi_14": rsi(closes, 14),
        "volume_last": volumes[-1],
        "volume_avg_10": sma(volumes, 10),
        "candle_body": round(candle_body, 4),
        "candle_range": round(candle_range, 4),
        "above_sma5": current > (sma(closes, 5) or 0),
        "above_sma10": current > (sma(closes, 10) or 0),
    }


def format_candles_for_prompt(candles: list[dict]) -> str:
    import datetime
    lines = ["time_open | open | high | low | close | volume"]
    for c in candles[-20:]:
        ts = datetime.datetime.fromtimestamp(c["open_time"] / 1000).strftime("%H:%M")
        lines.append(
            f"{ts} | {c['open']:.4f} | {c['high']:.4f} | {c['low']:.4f} | {c['close']:.4f} | {c['volume']:.2f}"
        )
    return "\n".join(lines)


