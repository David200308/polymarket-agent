"""
FastAPI backend — serves live data to the Next.js dashboard.
Runs on http://localhost:8000

Endpoints:
  GET  /api/assets                    — list of supported assets
  GET  /api/models                    — list of available Claude models
  GET  /api/market/{asset}            — current Polymarket market for asset
  GET  /api/price/{asset}             — price + candles + indicators for asset
  GET  /api/signals/{asset}           — alpha signals for asset
  GET  /api/predictions?asset=BTC&limit=20
  POST /api/predict?asset=BTC&dry_run=true&model=claude-opus-4-6
  GET  /api/status                    — bot status + per-asset latest predictions
"""
import anyio
import asyncio
import json
import os
from contextlib import asynccontextmanager
from fastapi import FastAPI, BackgroundTasks
from fastapi.middleware.cors import CORSMiddleware

import price_data
import polymarket as pm
import signals as sig_mod
import okx_wallet
from agent import AVAILABLE_MODELS, DEFAULT_MODEL, run_prediction
from config import ENABLE_TRADING, BET_AMOUNT_USDC, ASSETS

# ──────────────────────────────────────────────
# Shared state — keyed by asset
# ──────────────────────────────────────────────

_ASSET_KEYS = list(ASSETS.keys())  # ["BTC", "ETH", "SOL"]

def _empty_asset_state():
    return {
        "market": None,
        "price": None,
        "indicators": {},
        "candles": [],
        "chainlink_signal": None,
        "clob_signal": None,
        "latest_prediction": None,
    }

_state = {
    "assets": {a: _empty_asset_state() for a in _ASSET_KEYS},
    "prediction_running": {},   # {asset: bool}
    "last_data_refresh": None,
    "last_signal_refresh": None,
    "selected_model": DEFAULT_MODEL,
    "llm_enabled": True,        # enable/disable LLM predictions entirely
    "refresh_interval": 5,      # seconds between market/price refresh cycles
    "auto_predict": False,      # fire predictions automatically each window
    "auto_predict_offset": 90,  # seconds before window close to trigger (default 90s)
    "auto_predict_dry_run": True,  # dry_run mode for auto-predictions
    "bet_amount_usdc": BET_AMOUNT_USDC,  # USDC per bet (runtime-configurable)
    "min_trade_confidence": 0.65,       # minimum confidence to place a real bet
    "_last_auto_window": {},    # {asset: last window ts triggered}
    "asset_config": {},         # {asset: {predict: bool, trade: bool}}
}
for a in _ASSET_KEYS:
    _state["prediction_running"][a] = False
    _state["_last_auto_window"][a] = 0
    _state["asset_config"][a] = {"predict": True, "trade": True}

PREDICTIONS_FILE = "predictions.jsonl"
OUTCOMES_FILE = "outcomes.json"

# In-memory outcomes: key = "{asset}_{resolution_ts}", value = outcome dict
_outcomes: dict = {}

def _load_outcomes():
    if os.path.exists(OUTCOMES_FILE):
        try:
            with open(OUTCOMES_FILE) as f:
                _outcomes.update(json.load(f))
        except Exception:
            pass

_load_outcomes()


def _save_outcomes():
    with open(OUTCOMES_FILE, "w") as f:
        json.dump(_outcomes, f)


# ──────────────────────────────────────────────
# Background data refresh
# ──────────────────────────────────────────────

async def _refresh_prices_one(asset: str):
    """Refresh candles + spot price (every 5 s)."""
    try:
        candles, price = await asyncio.gather(
            price_data.get_candles(asset, "5m", 50),
            price_data.get_current_price(asset),
        )
        _state["assets"][asset]["candles"] = candles
        _state["assets"][asset]["price"] = price
        _state["assets"][asset]["indicators"] = price_data.compute_indicators(candles)
    except Exception as e:
        print(f"[refresh/price/{asset}] {e}")


async def _refresh_market_one(asset: str):
    """
    Refresh Polymarket CLOB prices for a single asset (every 5 s).
    Uses live CLOB spread for real-time bid/ask mid, not stale Gamma outcomePrices.
    Re-discovers the market slug only when the resolution timestamp has passed.
    """
    try:
        current_market = _state["assets"][asset]["market"]
        now_ts = int(__import__("time").time())

        # Re-discover when: no market cached, or cached market has already resolved,
        # or cached market is further ahead than the nearest expected window
        # (e.g., server cached a future market before the correct one was available).
        res_ts = current_market.get("resolution_ts") if current_market else None
        expected_next = pm.next_5m_window_ts()
        cached_too_far = res_ts and res_ts > pm.next_5m_window_ts()
        needs_rediscovery = not current_market or not res_ts or now_ts >= res_ts or cached_too_far
        if needs_rediscovery:
            market = await anyio.to_thread.run_sync(lambda: pm.find_market(asset))
            # If re-discovery still returns an expired market (API lag), discard it
            if market and market.get("resolution_ts", 0) < now_ts:
                market = None
        else:
            market = current_market

        if market:
            # Always enrich with live CLOB prices — this is the real-time part
            market = await anyio.to_thread.run_sync(
                lambda: pm.enrich_market_with_clob_prices(market)
            )

        _state["assets"][asset]["market"] = market
    except Exception as e:
        print(f"[refresh/market/{asset}] {e}")


async def _refresh_signals_one(asset: str):
    """Refresh Chainlink + CLOB signals for a single asset."""
    try:
        chainlink_sig = await sig_mod.get_chainlink_discrepancy_signal(asset)
        _state["assets"][asset]["chainlink_signal"] = chainlink_sig
    except Exception as e:
        print(f"[signals/chainlink/{asset}] {e}")

    market = _state["assets"][asset]["market"]
    if market:
        try:
            clob_sig = await sig_mod.get_clob_imbalance_signal(market, asset)
            _state["assets"][asset]["clob_signal"] = clob_sig
        except Exception as e:
            print(f"[signals/clob/{asset}] {e}")


async def _resolve_pending_outcomes():
    """After a prediction window closes, fetch exit price and mark WIN/LOSS."""
    import time as _time
    now_ts = int(_time.time())

    if not os.path.exists(PREDICTIONS_FILE):
        return

    changed = False
    predictions = []
    with open(PREDICTIONS_FILE) as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                predictions.append(json.loads(line))
            except json.JSONDecodeError:
                pass

    for p in predictions:
        res_ts = p.get("resolution_ts", 0)
        asset = p.get("asset", "BTC")
        key = f"{asset}_{res_ts}"

        # Already resolved
        if key in _outcomes:
            continue
        # Window not closed yet (give 10s buffer after resolution)
        if now_ts < res_ts + 10:
            continue

        entry_price = p.get("entry_price")
        if not entry_price:
            continue

        # Fetch current price as exit price
        try:
            exit_price = _state["assets"][asset]["price"] or await price_data.get_current_price(asset)
        except Exception:
            continue

        if not exit_price:
            continue

        actual = "UP" if exit_price > entry_price else "DOWN"
        direction = p.get("direction")
        suggested_bet = p.get("suggested_bet", "NO_BET")

        if suggested_bet == "NO_BET":
            outcome = "NO_BET"
        elif actual == direction:
            outcome = "WIN"
        else:
            outcome = "LOSS"

        _outcomes[key] = {
            "outcome": outcome,
            "actual_direction": actual,
            "entry_price": entry_price,
            "exit_price": exit_price,
        }
        changed = True
        print(f"[outcome/{asset}] res_ts={res_ts} entry={entry_price:.4f} exit={exit_price:.4f} actual={actual} predicted={direction} → {outcome}")

    if changed:
        _save_outcomes()


async def _refresh_loop():
    """
    Tight refresh loop:
      Every 5 s  — spot price + CLOB market prices (real-time odds)
      Every 30 s — candles + alpha signals (less time-sensitive)
    """
    from datetime import datetime, timezone
    tick = 0
    while True:
        # Always: live CLOB market prices + spot price
        await asyncio.gather(
            *[_refresh_prices_one(a) for a in _ASSET_KEYS],
            *[_refresh_market_one(a) for a in _ASSET_KEYS],
        )
        _state["last_data_refresh"] = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")

        # Every 6 ticks (30 s): alpha signals
        if tick % 6 == 0:
            await asyncio.gather(*[_refresh_signals_one(a) for a in _ASSET_KEYS])
            _state["last_signal_refresh"] = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")

        # Outcome resolution: check PENDING predictions whose window has closed
        await _resolve_pending_outcomes()

        # Auto-predict: fire when within `auto_predict_offset` seconds of window close
        if _state["auto_predict"]:
            import time as _time
            now_ts = int(_time.time())
            offset = _state["auto_predict_offset"]
            for a in _ASSET_KEYS:
                market = _state["assets"][a]["market"]
                if not market:
                    print(f"[auto-predict/{a}] no market available")
                    continue
                res_ts = market.get("resolution_ts", 0)
                secs_left = res_ts - now_ts
                print(f"[auto-predict/{a}] secs_left={secs_left:.0f} offset={offset} last_window={_state['_last_auto_window'][a]} res_ts={res_ts} llm={_state['llm_enabled']} running={_state['prediction_running'].get(a)}")
                # Trigger once per window when secs_left crosses the offset threshold
                if 0 < secs_left <= offset and _state["_last_auto_window"][a] != res_ts:
                    if not _state["asset_config"][a]["predict"]:
                        print(f"[auto-predict/{a}] skipped — predict disabled for asset")
                        continue
                    if not _state["prediction_running"].get(a) and _state["llm_enabled"]:
                        _state["_last_auto_window"][a] = res_ts
                        model = _state["selected_model"]
                        dry = _state["auto_predict_dry_run"]
                        asyncio.create_task(_run_prediction_bg(a, dry, model))
                        print(f"[auto-predict/{a}] TRIGGERED at {secs_left:.0f}s before close, dry={dry}, model={model}")
                    elif _state["prediction_running"].get(a):
                        print(f"[auto-predict/{a}] skipped — prediction already running")
                    elif not _state["llm_enabled"]:
                        print(f"[auto-predict/{a}] skipped — LLM disabled")

        tick += 1
        await asyncio.sleep(_state["refresh_interval"])


@asynccontextmanager
async def lifespan(app: FastAPI):
    task = asyncio.create_task(_refresh_loop())
    yield
    task.cancel()


# ──────────────────────────────────────────────
# App
# ──────────────────────────────────────────────

app = FastAPI(title="Polymarket Multi-Asset Bot API", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:3000"],
    allow_methods=["*"],
    allow_headers=["*"],
)


# ──────────────────────────────────────────────
# Routes
# ──────────────────────────────────────────────

@app.get("/api/setup")
async def get_setup():
    """
    Return the status of every setup prerequisite so the UI can show
    an onboarding checklist.
    """
    import shutil as _shutil

    steps: list[dict] = []

    # ── 1. onchainos CLI installed ──────────────────────────
    cli_path = _shutil.which("onchainos")
    if not cli_path:
        import os as _os
        candidate = _os.path.expanduser("~/.local/bin/onchainos")
        cli_path = candidate if _os.path.isfile(candidate) else None

    steps.append({
        "id": "onchainos_cli",
        "label": "onchainos CLI installed",
        "ok": bool(cli_path),
        "detail": cli_path or "Not found — install from github.com/okx/onchainos-skills",
        "fix": "curl -sSL https://raw.githubusercontent.com/okx/onchainos-skills/main/install.sh | bash",
    })

    # ── 2. Wallet logged in ─────────────────────────────────
    wallet_ok = False
    wallet_detail = "Not logged in"
    wallet_address = None
    if cli_path:
        try:
            info = await anyio.to_thread.run_sync(okx_wallet.get_wallet_info)
            wallet_ok = bool(info.get("logged_in"))
            if wallet_ok:
                wallet_address = info.get("evm_address") or info.get("address")
                wallet_detail = f"{info.get('account_name') or 'Logged in'}  ·  {wallet_address or ''}"
            else:
                wallet_detail = "Not logged in — run: onchainos wallet login <email>"
        except Exception as e:
            wallet_detail = str(e)

    steps.append({
        "id": "wallet_login",
        "label": "OKX Agentic Wallet logged in",
        "ok": wallet_ok,
        "detail": wallet_detail,
        "fix": "onchainos wallet login <your-email>",
    })

    # ── 3. Claude authentication (API key OR Claude Code CLI) ──
    from config import ANTHROPIC_API_KEY as _AKEY
    akey_ok = bool(_AKEY and _AKEY != "your_anthropic_api_key_here")

    # Claude Code SDK path — check if `claude` binary is present and reachable
    claude_cli_path = _shutil.which("claude")
    claude_cli_ok = False
    claude_cli_detail = ""
    if claude_cli_path:
        try:
            r = await anyio.to_thread.run_sync(
                lambda: __import__("subprocess").run(
                    [claude_cli_path, "--version"],
                    capture_output=True, text=True, timeout=5,
                )
            )
            claude_cli_ok = r.returncode == 0
            claude_cli_detail = r.stdout.strip().splitlines()[0] if r.stdout.strip() else "claude CLI found"
        except Exception:
            pass

    auth_ok = akey_ok or claude_cli_ok
    if claude_cli_ok:
        auth_detail = f"Claude Code CLI  ·  {claude_cli_detail}"
    elif akey_ok:
        auth_detail = "Anthropic API key  ·  sk-ant-…" + _AKEY[-4:]
    else:
        auth_detail = "Neither ANTHROPIC_API_KEY (.env) nor claude CLI found"

    steps.append({
        "id": "claude_auth",
        "label": "Claude authentication",
        "ok": auth_ok,
        "detail": auth_detail,
        "mode": "claude_code" if claude_cli_ok else ("api_key" if akey_ok else "none"),
        "fix": "Option A (Claude Code): install Claude Code CLI and log in — claude login\nOption B (API key): add ANTHROPIC_API_KEY=sk-ant-... to .env",
    })

    # ── 4. USDC balance on Polygon ──────────────────────────
    usdc_balance: float | None = None
    usdc_ok = False
    usdc_detail = "Wallet not connected"
    if wallet_ok:
        try:
            usdc_balance = await anyio.to_thread.run_sync(okx_wallet.get_polygon_usdc_balance)
            usdc_ok = usdc_balance is not None and usdc_balance > 0
            usdc_detail = f"${usdc_balance:.2f} USDC on Polygon" if usdc_balance is not None else "Could not fetch balance"
        except Exception as e:
            usdc_detail = str(e)

    steps.append({
        "id": "usdc_balance",
        "label": "USDC balance on Polygon",
        "ok": usdc_ok,
        "detail": usdc_detail,
        "fix": "Bridge USDC to Polygon via app.polygon.technology or OKX",
    })

    # ── 5. Polymarket CLOB reachable ───────────────────────
    clob_ok = False
    clob_detail = "Unreachable"
    try:
        import httpx
        async with httpx.AsyncClient(timeout=5) as client:
            resp = await client.get("https://clob.polymarket.com/")
            clob_ok = resp.status_code < 500
            clob_detail = f"HTTP {resp.status_code}" if clob_ok else f"Error {resp.status_code}"
    except Exception as e:
        clob_detail = f"Connection failed: {e}"

    steps.append({
        "id": "clob_reachable",
        "label": "Polymarket CLOB reachable",
        "ok": clob_ok,
        "detail": clob_detail,
        "fix": "Check internet connection or VPN — Polymarket may be geo-blocked",
    })

    # ── 6. Trading mode ─────────────────────────────────────
    from config import ENABLE_TRADING as _ET
    steps.append({
        "id": "trading_mode",
        "label": "Trading mode",
        "ok": True,   # always informational
        "detail": f"{'LIVE — real bets will be placed' if _ET else 'DRY RUN — no real bets'}  ·  ${_state['bet_amount_usdc']}/bet",
        "fix": 'Set ENABLE_TRADING=true in .env and restart server',
        "info": True,   # just informational, not a blocker
    })

    all_critical = all(s["ok"] for s in steps if not s.get("info"))

    return {
        "ready": all_critical,
        "steps": steps,
        "wallet_address": wallet_address,
        "usdc_balance": usdc_balance,
    }


@app.get("/api/assets")
async def get_assets():
    return _ASSET_KEYS


@app.get("/api/wallet")
async def get_wallet():
    """
    Return OKX Agentic Wallet status: login state, EVM/Solana addresses,
    account info, and USDC balance on Polygon.
    Keys are TEE-secured — no private key is ever exposed.
    """
    info = await anyio.to_thread.run_sync(okx_wallet.get_wallet_info)

    # Optionally enrich with Polygon USDC balance (non-blocking — skip on error)
    usdc_balance: float | None = None
    if info.get("logged_in"):
        try:
            usdc_balance = await anyio.to_thread.run_sync(
                okx_wallet.get_polygon_usdc_balance
            )
        except Exception:
            pass

    return {
        **info,
        "usdc_balance_polygon": usdc_balance,
    }


@app.post("/api/config/auto_predict")
async def set_auto_predict(enabled: bool, offset: int = 90, dry_run: bool = True):
    _state["auto_predict"] = enabled
    if offset > 0:
        _state["auto_predict_offset"] = min(offset, 280)  # max 280s (full window)
    _state["auto_predict_dry_run"] = dry_run
    return {
        "auto_predict": _state["auto_predict"],
        "auto_predict_offset": _state["auto_predict_offset"],
        "auto_predict_dry_run": _state["auto_predict_dry_run"],
    }


@app.get("/api/models")
async def get_models():
    return {
        "available": AVAILABLE_MODELS,
        "selected": _state["selected_model"],
    }


@app.post("/api/models/{model_id}")
async def set_model(model_id: str):
    if model_id not in AVAILABLE_MODELS:
        return {"error": f"Unknown model: {model_id}"}
    _state["selected_model"] = model_id
    return {"selected": model_id}


@app.post("/api/config/llm_enabled")
async def set_llm_enabled(enabled: bool):
    _state["llm_enabled"] = enabled
    return {"llm_enabled": enabled}


VALID_REFRESH_INTERVALS = {1, 2, 3, 5, 10, 15, 30}

@app.post("/api/config/refresh_interval/{seconds}")
async def set_refresh_interval(seconds: int):
    if seconds not in VALID_REFRESH_INTERVALS:
        return {"error": f"Must be one of {sorted(VALID_REFRESH_INTERVALS)}"}
    _state["refresh_interval"] = seconds
    return {"refresh_interval": seconds}


@app.post("/api/config/bet_amount/{amount}")
async def set_bet_amount(amount: float):
    if amount <= 0 or amount > 1000:
        return {"error": "Bet amount must be between 0 and 1000 USDC"}
    _state["bet_amount_usdc"] = round(amount, 2)
    return {"bet_amount_usdc": _state["bet_amount_usdc"]}


@app.post("/api/config/min_confidence/{value}")
async def set_min_confidence(value: float):
    if value < 0.50 or value > 0.99:
        return {"error": "Must be between 0.50 and 0.99"}
    _state["min_trade_confidence"] = round(value, 2)
    return {"min_trade_confidence": _state["min_trade_confidence"]}


@app.post("/api/config/assets/{asset}")
async def set_asset_config(asset: str, predict: bool = True, trade: bool = True):
    asset = asset.upper()
    if asset not in _ASSET_KEYS:
        return {"error": f"Unknown asset: {asset}"}
    _state["asset_config"][asset]["predict"] = predict
    _state["asset_config"][asset]["trade"] = trade
    return {"asset": asset, **_state["asset_config"][asset]}


@app.get("/api/market/{asset}")
async def get_market(asset: str):
    asset = asset.upper()
    if asset not in _ASSET_KEYS:
        return {"error": f"Unknown asset: {asset}"}
    market = _state["assets"][asset]["market"]
    if not market:
        market = await anyio.to_thread.run_sync(lambda: pm.find_market(asset))
        if market:
            market = await anyio.to_thread.run_sync(
                lambda: pm.enrich_market_with_clob_prices(market)
            )
        _state["assets"][asset]["market"] = market
    return market or {"error": f"No active {asset} market found"}


@app.get("/api/price/{asset}")
async def get_price(asset: str):
    asset = asset.upper()
    if asset not in _ASSET_KEYS:
        return {"error": f"Unknown asset: {asset}"}
    s = _state["assets"][asset]
    return {
        "asset": asset,
        "price": s["price"],
        "indicators": s["indicators"],
        "candles": s["candles"][-20:],
    }


@app.get("/api/signals/{asset}")
async def get_signals(asset: str):
    asset = asset.upper()
    if asset not in _ASSET_KEYS:
        return {"error": f"Unknown asset: {asset}"}
    s = _state["assets"][asset]
    return {
        "asset": asset,
        "chainlink_discrepancy": s["chainlink_signal"],
        "clob_imbalance": s["clob_signal"],
        "last_refresh": _state["last_signal_refresh"],
    }


@app.get("/api/predictions")
async def get_predictions(asset: str = "BTC", limit: int = 20):
    asset = asset.upper()
    if not os.path.exists(PREDICTIONS_FILE):
        return []
    predictions = []
    with open(PREDICTIONS_FILE) as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                p = json.loads(line)
                if p.get("asset", "BTC") == asset:
                    # Merge outcome data if available
                    key = f"{asset}_{p.get('resolution_ts', 0)}"
                    outcome_data = _outcomes.get(key)
                    if outcome_data:
                        p["outcome"] = outcome_data["outcome"]
                        p["actual_direction"] = outcome_data.get("actual_direction")
                        p["exit_price"] = outcome_data.get("exit_price")
                    else:
                        p.setdefault("outcome", "PENDING")
                    predictions.append(p)
            except json.JSONDecodeError:
                pass
    return list(reversed(predictions))[:limit]


@app.post("/api/predict")
async def trigger_prediction(
    background_tasks: BackgroundTasks,
    asset: str = "BTC",
    dry_run: bool = True,
    model: str | None = None,
):
    asset = asset.upper()
    if asset not in _ASSET_KEYS:
        return {"error": f"Unknown asset: {asset}"}
    if not _state["llm_enabled"]:
        return {"status": "llm_disabled", "asset": asset}
    if not _state["asset_config"][asset]["predict"]:
        return {"status": "predict_disabled", "asset": asset}
    if _state["prediction_running"].get(asset):
        return {"status": "already_running", "asset": asset}

    effective_model = model or _state["selected_model"]
    background_tasks.add_task(_run_prediction_bg, asset, dry_run, effective_model)
    return {"status": "started", "asset": asset, "dry_run": dry_run, "model": effective_model}


async def _run_prediction_bg(asset: str, dry_run: bool, model: str):
    _state["prediction_running"][asset] = True
    try:
        # Capture entry price before prediction runs
        entry_price = _state["assets"][asset]["price"]

        prediction = await run_prediction(asset, model)
        prediction["entry_price"] = entry_price
        prediction["outcome"] = "PENDING"
        prediction["dry_run"] = dry_run
        _state["assets"][asset]["latest_prediction"] = prediction

        with open(PREDICTIONS_FILE, "a") as f:
            f.write(json.dumps(prediction) + "\n")

        trade_enabled = _state["asset_config"][asset]["trade"]
        confidence = float(prediction.get("confidence", 0))
        min_conf = _state["min_trade_confidence"]
        if not dry_run and trade_enabled:
            market = _state["assets"][asset]["market"] or await anyio.to_thread.run_sync(
                lambda: pm.find_market(asset)
            )
            if market and prediction.get("suggested_bet") not in (None, "NO_BET") and confidence >= min_conf:
                direction = prediction["suggested_bet"]
                result = await anyio.to_thread.run_sync(
                    lambda: pm.bet_direction(market, direction, _state["bet_amount_usdc"], dry_run=False)
                )
                prediction["trade"] = result

    except Exception as e:
        print(f"[predict/{asset}] {e}")
    finally:
        _state["prediction_running"][asset] = False


@app.get("/api/debug/auto_predict")
async def debug_auto_predict():
    import time as _time
    now_ts = int(_time.time())
    result = {
        "auto_predict": _state["auto_predict"],
        "auto_predict_offset": _state["auto_predict_offset"],
        "auto_predict_dry_run": _state["auto_predict_dry_run"],
        "llm_enabled": _state["llm_enabled"],
        "assets": {}
    }
    for a in _ASSET_KEYS:
        market = _state["assets"][a]["market"]
        res_ts = market.get("resolution_ts", 0) if market else 0
        secs_left = res_ts - now_ts
        result["assets"][a] = {
            "has_market": market is not None,
            "resolution_ts": res_ts,
            "secs_left": round(secs_left),
            "will_trigger": 0 < secs_left <= _state["auto_predict_offset"],
            "already_triggered_this_window": _state["_last_auto_window"][a] == res_ts,
            "prediction_running": _state["prediction_running"].get(a, False),
        }
    return result


@app.get("/api/portfolio")
async def get_portfolio():
    """Aggregate PnL stats across all assets from all resolved predictions."""
    all_predictions = []
    if os.path.exists(PREDICTIONS_FILE):
        with open(PREDICTIONS_FILE) as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    p = json.loads(line)
                    asset = p.get("asset", "BTC")
                    key = f"{asset}_{p.get('resolution_ts', 0)}"
                    outcome_data = _outcomes.get(key)
                    if outcome_data:
                        p["outcome"] = outcome_data["outcome"]
                        p["actual_direction"] = outcome_data.get("actual_direction")
                        p["exit_price"] = outcome_data.get("exit_price")
                    else:
                        p.setdefault("outcome", "PENDING")
                    all_predictions.append(p)
                except json.JSONDecodeError:
                    pass

    all_predictions.sort(key=lambda p: p.get("timestamp", ""))

    bet_amount = _state["bet_amount_usdc"]
    by_asset: dict = {}
    total_wins = total_losses = total_no_bet = total_pending = 0
    real_pnl = 0.0      # only live bets that were actually placed
    pnl_series = []     # real money trades only

    for p in all_predictions:
        asset = p.get("asset", "BTC")
        outcome = p.get("outcome", "PENDING")
        is_dry_run = p.get("dry_run", True)   # default True for old records without the field
        bet_was_placed = not is_dry_run and p.get("suggested_bet") not in (None, "NO_BET")

        if asset not in by_asset:
            by_asset[asset] = {
                "wins": 0, "losses": 0, "no_bet": 0, "pending": 0,
                "real_pnl": 0.0, "dry_run_wins": 0, "dry_run_losses": 0,
            }

        if outcome == "WIN":
            total_wins += 1
            by_asset[asset]["wins"] += 1
            if bet_was_placed:
                real_pnl += bet_amount
                by_asset[asset]["real_pnl"] += bet_amount
                pnl_series.append({
                    "ts": p.get("timestamp", ""), "asset": asset,
                    "outcome": outcome, "pnl": round(real_pnl, 2), "dry_run": False,
                })
            else:
                by_asset[asset]["dry_run_wins"] += 1
        elif outcome == "LOSS":
            total_losses += 1
            by_asset[asset]["losses"] += 1
            if bet_was_placed:
                real_pnl -= bet_amount
                by_asset[asset]["real_pnl"] -= bet_amount
                pnl_series.append({
                    "ts": p.get("timestamp", ""), "asset": asset,
                    "outcome": outcome, "pnl": round(real_pnl, 2), "dry_run": False,
                })
            else:
                by_asset[asset]["dry_run_losses"] += 1
        elif outcome == "NO_BET":
            total_no_bet += 1
            by_asset[asset]["no_bet"] += 1
        else:
            total_pending += 1
            by_asset[asset]["pending"] += 1

    decided = total_wins + total_losses
    win_rate = total_wins / decided if decided > 0 else None

    return {
        "stats": {
            "total": len(all_predictions),
            "wins": total_wins,
            "losses": total_losses,
            "no_bet": total_no_bet,
            "pending": total_pending,
            "win_rate": round(win_rate, 4) if win_rate is not None else None,
            "real_pnl": round(real_pnl, 2),
            "bet_amount": bet_amount,
        },
        "by_asset": by_asset,
        "pnl_series": pnl_series,
    }


@app.get("/api/status")
async def get_status():
    return {
        "prediction_running": _state["prediction_running"],
        "latest_predictions": {
            a: _state["assets"][a]["latest_prediction"] for a in _ASSET_KEYS
        },
        "last_data_refresh": _state["last_data_refresh"],
        "last_signal_refresh": _state["last_signal_refresh"],
        "trading_enabled": ENABLE_TRADING,
        "bet_amount_usdc": _state["bet_amount_usdc"],
        "selected_model": _state["selected_model"],
        "refresh_interval": _state["refresh_interval"],
        "auto_predict": _state["auto_predict"],
        "auto_predict_offset": _state["auto_predict_offset"],
        "auto_predict_dry_run": _state["auto_predict_dry_run"],
        "llm_enabled": _state["llm_enabled"],
        "min_trade_confidence": _state["min_trade_confidence"],
        "asset_config": _state["asset_config"],
    }


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8000, reload=False)
