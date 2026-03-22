"""
Polymarket BTC 5-Minute Up/Down Prediction Bot
----------------------------------------------
Usage:
    python main.py                      # single prediction, dry run
    python main.py --live               # single prediction, live trade
    python main.py --loop               # loop every 5m, dry run
    python main.py --loop --live        # loop every 5m, live trade
    python main.py --dashboard          # rich live dashboard, dry run
    python main.py --dashboard --live   # rich live dashboard, live trade
    python main.py --ts 1234567890      # predict for specific resolution timestamp
"""
import anyio
import argparse
import json
import time
import math
import datetime

import agent
import polymarket as pm
from config import ENABLE_TRADING, BET_AMOUNT_USDC


def print_banner(dry_run: bool):
    mode = "DRY RUN (--live to enable trading)" if dry_run else "⚠️  LIVE TRADING"
    print("=" * 60)
    print("  Polymarket BTC 5m Up/Down Prediction Bot")
    print("  Powered by Claude Agent SDK (claude-opus-4-6)")
    print(f"  Mode: {mode}")
    print("=" * 60)


def print_prediction(prediction: dict):
    direction = prediction.get("direction", "?")
    arrow = "▲" if direction == "UP" else "▼"
    print(f"\n{'─'*50}")
    print(f"  {arrow} PREDICTION: {direction}")
    print(f"  Confidence:  {prediction.get('confidence', 0):.0%}")
    print(f"  Suggested:   {prediction.get('suggested_bet', 'N/A')}")
    print(f"  Time:        {prediction.get('timestamp', '')}")
    print(f"{'─'*50}")
    print(f"  Reasoning:   {prediction.get('reasoning', '')}")
    print(f"  Edge:        {prediction.get('market_edge', '')}")
    print(f"{'─'*50}\n")


def save_prediction(prediction: dict):
    log_file = "predictions.jsonl"
    with open(log_file, "a") as f:
        f.write(json.dumps(prediction) + "\n")


async def execute_trade(prediction: dict, dry_run: bool):
    """Place a bet based on the prediction (or simulate if dry_run)."""
    bet = prediction.get("suggested_bet", "NO_BET")
    if bet == "NO_BET":
        print("[trade] No bet suggested — skipping")
        return

    resolution_ts = prediction.get("resolution_ts")
    market_info = await anyio.to_thread.run_sync(
        lambda: pm.find_btc5m_market(resolution_ts)
    )

    if not market_info:
        print("[trade] Could not find active market — skipping")
        return

    direction = bet  # "UP" or "DOWN"
    result = await anyio.to_thread.run_sync(
        lambda: pm.bet_direction(market_info, direction, dry_run=dry_run)
    )

    status = result.get("status", "unknown")
    if dry_run:
        print(f"[trade] DRY RUN — Would buy {direction} YES @ ${result.get('price')} "
              f"for ${result.get('size')} USDC")
    else:
        print(f"[trade] {status} | order_id={result.get('order_id', 'N/A')}")

    # Attach trade result to prediction for logging
    prediction["trade"] = result


async def run_once(ts: int | None = None, dry_run: bool = True):
    print(f"\n[{datetime.datetime.now().strftime('%H:%M:%S')}] Running prediction...")
    try:
        prediction = await agent.run_prediction()
        print_prediction(prediction)
        await execute_trade(prediction, dry_run=dry_run)
        save_prediction(prediction)
    except Exception as e:
        print(f"[error] {e}")
        import traceback
        traceback.print_exc()


def seconds_until_next_5m() -> float:
    now = time.time()
    next_boundary = math.ceil(now / 300) * 300
    return max(0, next_boundary - now - 10)  # 10s early for data freshness


async def run_loop(dry_run: bool = True):
    print_banner(dry_run)
    print("Running in LOOP mode — predicting every 5 minutes\n")
    while True:
        await run_once(dry_run=dry_run)
        wait = seconds_until_next_5m()
        print(f"[scheduler] Next prediction in {wait:.0f}s...")
        await anyio.sleep(wait)


async def run_dashboard_mode(dry_run: bool = True):
    from dashboard import run_dashboard
    await run_dashboard(
        prediction_callback=agent.run_prediction,
        dry_run=dry_run,
    )


async def main():
    parser = argparse.ArgumentParser(description="Polymarket BTC 5m Prediction Bot")
    parser.add_argument("--loop", action="store_true", help="Run on 5-minute schedule")
    parser.add_argument("--dashboard", action="store_true", help="Show rich live dashboard")
    parser.add_argument("--live", action="store_true", help="Enable actual trading (default: dry run)")
    parser.add_argument("--ts", type=int, default=None, help="Resolution unix timestamp")
    args = parser.parse_args()

    dry_run = not args.live

    if args.dashboard:
        await run_dashboard_mode(dry_run=dry_run)
    elif args.loop:
        await run_loop(dry_run=dry_run)
    else:
        print_banner(dry_run)
        await run_once(ts=args.ts, dry_run=dry_run)


if __name__ == "__main__":
    anyio.run(main)
