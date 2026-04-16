import os
from dotenv import load_dotenv

load_dotenv()

ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY", "")

# ── Wallet ──────────────────────────────────────────────────────────────────
# OKX Agentic Wallet (TEE-backed) is the primary wallet.
# Authenticate with: onchainos wallet login <email>
#
# Optional OKX API key for higher rate limits on onchainos CLI calls.
OKX_API_KEY = os.getenv("OKX_API_KEY", "")

# Legacy: raw private key fallback (not recommended).
PRIVATE_KEY = os.getenv("PRIVATE_KEY", "")

ENABLE_TRADING = os.getenv("ENABLE_TRADING", "false").lower() == "true"
BET_AMOUNT_USDC = float(os.getenv("BET_AMOUNT_USDC", "2.0"))

# Polymarket API endpoints
GAMMA_API = "https://gamma-api.polymarket.com"
CLOB_API = "https://clob.polymarket.com"

# Exchange APIs
BINANCE_API = "https://api.binance.com/api/v3"
COINBASE_API = "https://api.coinbase.com/v2/prices"
KRAKEN_API = "https://api.kraken.com/0/public/Ticker"

# How many 5m candles to fetch for analysis
CANDLE_LOOKBACK = 50

# Polygon RPC for Chainlink oracle queries
POLYGON_RPC = "https://polygon-bor-rpc.publicnode.com"

# Per-asset configuration
ASSETS = {
    "BTC": {
        "binance_symbol": "BTCUSDT",
        "coinbase_pair": "BTC-USD",
        "kraken_pair": "XBTUSD",
        "chainlink_contract": "0xc907E116054Ad103354f2D350FD2514433D57F6F",
        "market_prefix": "btc",
        "decimals": 8,
    },
    "ETH": {
        "binance_symbol": "ETHUSDT",
        "coinbase_pair": "ETH-USD",
        "kraken_pair": "XETHZUSD",
        "chainlink_contract": "0xF9680D99D6C9589e2a93a78A04A279e509205945",
        "market_prefix": "eth",
        "decimals": 8,
    },
    "SOL": {
        "binance_symbol": "SOLUSDT",
        "coinbase_pair": "SOL-USD",
        "kraken_pair": "SOLUSD",
        "chainlink_contract": "0x10C8264C0935b3B9870013e057f330Ff3e9C56dC",
        "market_prefix": "sol",
        "decimals": 8,
    },
}
