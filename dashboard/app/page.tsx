"use client";

import { useEffect, useState, useCallback } from "react";
import Link from "next/link";

const API = "http://localhost:8000/api";
const ASSETS = ["BTC", "ETH", "SOL"] as const;
type Asset = typeof ASSETS[number];

// ──────────────────────────────────────────────
// Types
// ──────────────────────────────────────────────

type Market = {
  title: string;
  slug: string;
  end_date: string;
  up_yes_price: number | null;
  down_yes_price: number | null;
  best_bid: number | null;
  best_ask: number | null;
  spread: number | null;
  liquidity: number;
  volume: number;
};

type PriceData = {
  asset: string;
  price: number | null;
  indicators: {
    change_pct_last_candle?: number;
    sma_5?: number;
    sma_10?: number;
    sma_20?: number;
    rsi_14?: number;
    volume_last?: number;
    volume_avg_10?: number;
    above_sma5?: boolean;
    above_sma10?: boolean;
    candle_body?: number;
  };
  candles: Array<{
    open_time: number;
    open: number;
    high: number;
    low: number;
    close: number;
    volume: number;
  }>;
};

type Prediction = {
  asset: string;
  model?: string;
  direction: "UP" | "DOWN";
  confidence: number;
  reasoning: string;
  market_edge: string;
  suggested_bet: "UP" | "DOWN" | "NO_BET";
  signals_used?: string[];
  timestamp: string;
  resolution_ts: number;
  outcome?: "WIN" | "LOSS" | "NO_BET" | "PENDING";
  actual_direction?: "UP" | "DOWN";
  exit_price?: number;
  trade?: { status: string; price?: number; size?: number };
};

type ChainlinkSignal = {
  chainlink_price: number | null;
  cex_prices: Record<string, number | null>;
  cex_average: number | null;
  discrepancy_pct: number | null;
  signal: "UP" | "DOWN" | "NEUTRAL";
  signal_strength: number;
  note: string;
};

type ClobSignal = {
  up_imbalance: { bids_vol: number; asks_vol: number; imbalance: number; signal: string; signal_strength: number } | null;
  down_imbalance: { bids_vol: number; asks_vol: number; imbalance: number; signal: string; signal_strength: number } | null;
  combined_signal: "UP" | "DOWN" | "NEUTRAL";
  combined_strength: number;
  note: string;
};

type Signals = {
  chainlink_discrepancy: ChainlinkSignal | null;
  clob_imbalance: ClobSignal | null;
  last_refresh: string | null;
};

type AssetConfig = { predict: boolean; trade: boolean };

type Status = {
  prediction_running: Record<Asset, boolean>;
  latest_predictions: Record<Asset, Prediction | null>;
  last_data_refresh: string | null;
  last_signal_refresh: string | null;
  trading_enabled: boolean;
  bet_amount_usdc: number;
  selected_model: string;
  refresh_interval: number;
  auto_predict: boolean;
  auto_predict_offset: number;
  auto_predict_dry_run: boolean;
  llm_enabled: boolean;
  min_trade_confidence: number;
  asset_config: Record<Asset, AssetConfig>;
};

type Models = { available: string[]; selected: string };

type PnlPoint = { ts: string; asset: string; outcome: string; pnl: number };

type Portfolio = {
  stats: {
    total: number;
    wins: number;
    losses: number;
    no_bet: number;
    pending: number;
    win_rate: number | null;
    real_pnl: number;
    bet_amount: number;
  };
  by_asset: Record<string, {
    wins: number; losses: number; no_bet: number; pending: number;
    real_pnl: number; dry_run_wins: number; dry_run_losses: number;
  }>;
  pnl_series: PnlPoint[];
};

// ──────────────────────────────────────────────
// UI primitives
// ──────────────────────────────────────────────

function Card({ title, children, className = "" }: { title: string; children: React.ReactNode; className?: string }) {
  return (
    <div className={`bg-zinc-900 border border-zinc-800 rounded-lg p-4 ${className}`}>
      <div className="text-xs text-zinc-500 uppercase tracking-widest mb-3">{title}</div>
      {children}
    </div>
  );
}

function Badge({ color, children }: { color: "green" | "red" | "yellow" | "blue" | "zinc" | "purple"; children: React.ReactNode }) {
  const cls: Record<string, string> = {
    green: "bg-green-900/40 text-green-400 border-green-800",
    red: "bg-red-900/40 text-red-400 border-red-800",
    yellow: "bg-yellow-900/40 text-yellow-400 border-yellow-800",
    blue: "bg-blue-900/40 text-blue-400 border-blue-800",
    zinc: "bg-zinc-800 text-zinc-400 border-zinc-700",
    purple: "bg-purple-900/40 text-purple-400 border-purple-800",
  };
  return (
    <span className={`inline-flex items-center px-2 py-0.5 rounded border text-xs font-medium ${cls[color]}`}>
      {children}
    </span>
  );
}

function Stat({ label, value, sub, color }: { label: string; value: string; sub?: string; color?: string }) {
  return (
    <div>
      <div className="text-xs text-zinc-500">{label}</div>
      <div className={`text-lg font-bold ${color ?? "text-zinc-100"}`}>{value}</div>
      {sub && <div className="text-xs text-zinc-500">{sub}</div>}
    </div>
  );
}

function StrengthBar({ strength, signal }: { strength: number; signal: string }) {
  const pct = Math.round(strength * 100);
  const color = signal === "UP" ? "bg-green-500" : signal === "DOWN" ? "bg-red-500" : "bg-zinc-600";
  return (
    <div className="flex items-center gap-2">
      <div className="flex-1 bg-zinc-800 rounded-full h-1.5">
        <div className={`${color} h-1.5 rounded-full transition-all`} style={{ width: `${pct}%` }} />
      </div>
      <span className="text-xs text-zinc-500 w-8 text-right">{pct}%</span>
    </div>
  );
}

function MiniCandle({ candle, maxRange }: { candle: PriceData["candles"][0]; maxRange: number }) {
  const isUp = candle.close >= candle.open;
  const height = Math.max(2, Math.round(((candle.high - candle.low) / maxRange) * 40));
  return (
    <div
      className={`w-1.5 rounded-sm ${isUp ? "bg-green-500" : "bg-red-500"}`}
      style={{ height: `${height}px` }}
      title={`O:${candle.open} H:${candle.high} L:${candle.low} C:${candle.close}`}
    />
  );
}

// ──────────────────────────────────────────────
// Asset color scheme
// ──────────────────────────────────────────────

const ASSET_COLORS: Record<Asset, { tab: string; accent: string }> = {
  BTC: { tab: "border-orange-500 text-orange-400", accent: "text-orange-400" },
  ETH: { tab: "border-blue-500 text-blue-400",   accent: "text-blue-400" },
  SOL: { tab: "border-purple-500 text-purple-400", accent: "text-purple-400" },
};

// ──────────────────────────────────────────────
// Panels
// ──────────────────────────────────────────────

function PricePanel({ data, asset }: { data: PriceData | null; asset: Asset }) {
  if (!data?.price) return <Card title={`${asset} Price`}><div className="text-zinc-500 text-sm">Loading...</div></Card>;
  const { price, indicators, candles } = data;
  const change = indicators.change_pct_last_candle ?? 0;
  const rsi = indicators.rsi_14;
  const maxRange = Math.max(...candles.map(c => c.high - c.low), 1);
  const accent = ASSET_COLORS[asset].accent;

  return (
    <Card title={`${asset} / USDT  ·  Binance`}>
      <div className="flex items-end gap-3 mb-3">
        <span className={`text-2xl font-bold ${accent}`}>
          ${price.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: asset === "BTC" ? 2 : 4 })}
        </span>
        <Badge color={change >= 0 ? "green" : "red"}>{change >= 0 ? "+" : ""}{change.toFixed(3)}%</Badge>
      </div>
      <div className="flex items-end gap-0.5 h-10 mb-3 overflow-hidden">
        {candles.slice(-40).map((c, i) => <MiniCandle key={i} candle={c} maxRange={maxRange} />)}
      </div>
      <div className="grid grid-cols-3 gap-2 text-sm">
        <Stat label="RSI 14" value={rsi ? rsi.toFixed(1) : "N/A"}
          color={rsi && rsi > 70 ? "text-red-400" : rsi && rsi < 30 ? "text-green-400" : "text-zinc-100"} />
        <Stat label="SMA 5" value={indicators.sma_5 ? indicators.sma_5.toFixed(2) : "N/A"}
          color={indicators.above_sma5 ? "text-green-400" : "text-red-400"}
          sub={indicators.above_sma5 ? "↑ above" : "↓ below"} />
        <Stat label="SMA 10" value={indicators.sma_10 ? indicators.sma_10.toFixed(2) : "N/A"}
          color={indicators.above_sma10 ? "text-green-400" : "text-red-400"}
          sub={indicators.above_sma10 ? "↑ above" : "↓ below"} />
      </div>
    </Card>
  );
}

function MarketPanel({ market, asset }: { market: Market | null; asset: Asset }) {
  if (!market) return <Card title="Polymarket"><div className="text-zinc-500 text-sm">No active market</div></Card>;
  const up = market.up_yes_price;
  const down = market.down_yes_price;

  return (
    <Card title={`Polymarket  ·  ${asset} 5m`}>
      <div className="grid grid-cols-2 gap-2 mb-3">
        <div className="bg-green-900/20 border border-green-800/40 rounded p-2 text-center">
          <div className="text-xs text-zinc-500">UP</div>
          <div className="text-xl font-bold text-green-400">{up !== null ? `${(up * 100).toFixed(1)}%` : "N/A"}</div>
        </div>
        <div className="bg-red-900/20 border border-red-800/40 rounded p-2 text-center">
          <div className="text-xs text-zinc-500">DOWN</div>
          <div className="text-xl font-bold text-red-400">{down !== null ? `${(down * 100).toFixed(1)}%` : "N/A"}</div>
        </div>
      </div>
      <div className="grid grid-cols-3 gap-2 text-sm">
        <Stat label="Spread" value={market.spread !== null ? String(market.spread) : "N/A"} />
        <Stat label="Liquidity" value={`$${(market.liquidity / 1000).toFixed(1)}K`} />
        <Stat label="Volume" value={`$${(market.volume / 1000).toFixed(1)}K`} />
        <Stat label="Best Bid" value={market.best_bid !== null ? String(market.best_bid) : "N/A"} color="text-green-400" />
        <Stat label="Best Ask" value={market.best_ask !== null ? String(market.best_ask) : "N/A"} color="text-red-400" />
        <Stat label="Resolves" value={market.end_date ? new Date(market.end_date).toLocaleTimeString() : "N/A"} />
      </div>
    </Card>
  );
}

function SignalsPanel({ signals }: { signals: Signals | null }) {
  const cl = signals?.chainlink_discrepancy;
  const clob = signals?.clob_imbalance;
  const sigColor = (s: string): "green" | "red" | "zinc" =>
    s === "UP" ? "green" : s === "DOWN" ? "red" : "zinc";

  return (
    <Card title="Alpha Signals">
      <div className="mb-3">
        <div className="flex justify-between items-center mb-1.5">
          <span className="text-xs text-zinc-400">Chainlink vs CEX</span>
          {cl ? <Badge color={sigColor(cl.signal)}>{cl.signal} {(cl.signal_strength * 100).toFixed(0)}%</Badge>
               : <Badge color="zinc">—</Badge>}
        </div>
        {cl ? (
          <div className="space-y-1">
            <StrengthBar strength={cl.signal_strength} signal={cl.signal} />
            <div className="grid grid-cols-3 gap-1 text-xs">
              <div><span className="text-zinc-500">Oracle</span>
                <div className="text-zinc-200">{cl.chainlink_price?.toLocaleString("en-US", { maximumFractionDigits: 2 }) ?? "N/A"}</div>
              </div>
              <div><span className="text-zinc-500">CEX avg</span>
                <div className="text-zinc-200">{cl.cex_average?.toLocaleString("en-US", { maximumFractionDigits: 2 }) ?? "N/A"}</div>
              </div>
              <div><span className="text-zinc-500">Gap</span>
                <div className={cl.signal === "UP" ? "text-green-400" : cl.signal === "DOWN" ? "text-red-400" : "text-zinc-400"}>
                  {cl.discrepancy_pct !== null ? `${cl.discrepancy_pct >= 0 ? "+" : ""}${cl.discrepancy_pct.toFixed(4)}%` : "N/A"}
                </div>
              </div>
            </div>
          </div>
        ) : <div className="text-xs text-zinc-600">Querying Chainlink...</div>}
      </div>

      <div className="border-t border-zinc-800 my-2" />

      <div>
        <div className="flex justify-between items-center mb-1.5">
          <span className="text-xs text-zinc-400">CLOB Order Book</span>
          {clob ? <Badge color={sigColor(clob.combined_signal)}>{clob.combined_signal} {(clob.combined_strength * 100).toFixed(0)}%</Badge>
                : <Badge color="zinc">—</Badge>}
        </div>
        {clob ? (
          <div className="space-y-1">
            <StrengthBar strength={clob.combined_strength} signal={clob.combined_signal} />
            <div className="grid grid-cols-2 gap-2 text-xs">
              {clob.up_imbalance && (
                <div>
                  <span className="text-zinc-500">UP token</span>
                  <div className={clob.up_imbalance.signal === "UP" ? "text-green-400" : clob.up_imbalance.signal === "DOWN" ? "text-red-400" : "text-zinc-400"}>
                    {clob.up_imbalance.imbalance >= 0 ? "+" : ""}{clob.up_imbalance.imbalance.toFixed(3)}
                  </div>
                  <div className="text-zinc-600">b{clob.up_imbalance.bids_vol.toFixed(0)} / a{clob.up_imbalance.asks_vol.toFixed(0)}</div>
                </div>
              )}
              {clob.down_imbalance && (
                <div>
                  <span className="text-zinc-500">DOWN token</span>
                  <div className={clob.down_imbalance.signal === "UP" ? "text-green-400" : clob.down_imbalance.signal === "DOWN" ? "text-red-400" : "text-zinc-400"}>
                    {clob.down_imbalance.imbalance >= 0 ? "+" : ""}{clob.down_imbalance.imbalance.toFixed(3)}
                  </div>
                  <div className="text-zinc-600">b{clob.down_imbalance.bids_vol.toFixed(0)} / a{clob.down_imbalance.asks_vol.toFixed(0)}</div>
                </div>
              )}
            </div>
          </div>
        ) : <div className="text-xs text-zinc-600">Fetching order books...</div>}
      </div>

      {signals?.last_refresh && (
        <div className="text-xs text-zinc-700 mt-2">Updated {signals.last_refresh.slice(11, 19)} UTC</div>
      )}
    </Card>
  );
}

function PredictionPanel({ prediction, running, asset }: { prediction: Prediction | null; running: boolean; asset: Asset }) {
  if (running) return (
    <Card title="Prediction">
      <div className="flex items-center gap-2 text-yellow-400 text-sm">
        <span className="animate-spin inline-block">⟳</span> Claude is analyzing {asset}...
      </div>
    </Card>
  );

  if (!prediction) return (
    <Card title="Prediction"><div className="text-zinc-500 text-sm">No prediction yet.</div></Card>
  );

  const isUp = prediction.direction === "UP";
  const bet = prediction.suggested_bet;

  return (
    <Card title="Prediction" className={isUp ? "border-green-800/50" : "border-red-800/50"}>
      <div className="flex items-center justify-between mb-3">
        <div className={`text-3xl font-bold ${isUp ? "text-green-400" : "text-red-400"}`}>
          {isUp ? "▲ UP" : "▼ DOWN"}
        </div>
        <div className="text-right space-y-1">
          <div><Badge color={bet === "NO_BET" ? "zinc" : isUp ? "green" : "red"}>BET: {bet}</Badge></div>
          {prediction.model && <div className="text-xs text-zinc-600">{prediction.model.replace("claude-", "").replace("-4-6", " 4.6").replace("-4-5", " 4.5")}</div>}
          <div className="text-xs text-zinc-500">{prediction.timestamp?.slice(11, 19)}</div>
        </div>
      </div>

      <div className="mb-2">
        <div className="text-xs text-zinc-500 mb-1">Confidence</div>
        <div className="flex items-center gap-2">
          <div className="flex-1 bg-zinc-800 rounded-full h-2">
            <div
              className={`h-2 rounded-full transition-all ${prediction.confidence >= 0.70 ? "bg-green-500" : prediction.confidence >= 0.55 ? "bg-yellow-500" : "bg-red-500"}`}
              style={{ width: `${Math.round(prediction.confidence * 100)}%` }}
            />
          </div>
          <span className="text-sm text-zinc-300 w-10 text-right">{Math.round(prediction.confidence * 100)}%</span>
        </div>
      </div>

      {prediction.signals_used && prediction.signals_used.length > 0 && (
        <div className="flex flex-wrap gap-1 mb-2">
          {prediction.signals_used.map((s, i) => <Badge key={i} color="blue">{s}</Badge>)}
        </div>
      )}

      <div className="mb-2">
        <div className="text-xs text-zinc-500 mb-1">Reasoning</div>
        <div className="text-xs text-zinc-300 leading-relaxed line-clamp-3">{prediction.reasoning}</div>
      </div>

      <div>
        <div className="text-xs text-zinc-500 mb-1">Edge</div>
        <div className="text-xs text-zinc-400">{prediction.market_edge}</div>
      </div>
    </Card>
  );
}

function HistoryPanel({ predictions, asset }: { predictions: Prediction[]; asset: Asset }) {
  return (
    <Card title={`${asset} History  ·  ${predictions.length} predictions`}>
      {predictions.length === 0 ? (
        <div className="text-zinc-500 text-sm">No {asset} predictions yet.</div>
      ) : (
        <div className="overflow-auto max-h-48">
          <table className="w-full text-xs">
            <thead>
              <tr className="text-zinc-500 border-b border-zinc-800">
                <th className="text-left pb-1.5">Time</th>
                <th className="text-left pb-1.5">Dir</th>
                <th className="text-left pb-1.5">Conf</th>
                <th className="text-left pb-1.5">Bet</th>
                <th className="text-left pb-1.5">Result</th>
                <th className="text-left pb-1.5">Model</th>
              </tr>
            </thead>
            <tbody>
              {predictions.slice(0, 20).map((p, i) => {
                const isUp = p.direction === "UP";
                const outcome = p.outcome;
                const outcomeColor =
                  outcome === "WIN" ? "text-green-400" :
                  outcome === "LOSS" ? "text-red-400" :
                  outcome === "NO_BET" ? "text-zinc-500" :
                  "text-yellow-500"; // PENDING
                const outcomeLabel =
                  outcome === "WIN" ? "WIN ✓" :
                  outcome === "LOSS" ? "LOSS ✗" :
                  outcome === "NO_BET" ? "—" :
                  "…";
                return (
                  <tr key={i} className="border-b border-zinc-800/40 hover:bg-zinc-800/30">
                    <td className="py-1 text-zinc-500">{p.timestamp?.slice(11, 19) ?? "?"}</td>
                    <td className={`py-1 font-bold ${isUp ? "text-green-400" : "text-red-400"}`}>{isUp ? "▲ UP" : "▼ DN"}</td>
                    <td className="py-1 text-zinc-300">{(p.confidence * 100).toFixed(0)}%</td>
                    <td className={`py-1 ${p.suggested_bet === "NO_BET" ? "text-zinc-500" : isUp ? "text-green-400" : "text-red-400"}`}>{p.suggested_bet}</td>
                    <td className={`py-1 font-semibold ${outcomeColor}`} title={p.actual_direction ? `Actual: ${p.actual_direction}` : undefined}>{outcomeLabel}</td>
                    <td className="py-1 text-zinc-600 truncate max-w-20">{p.model?.replace("claude-", "") ?? "—"}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </Card>
  );
}

// ──────────────────────────────────────────────
// Portfolio panel
// ──────────────────────────────────────────────

function PnlChart({ series }: { series: PnlPoint[] }) {
  if (series.length === 0) {
    return <div className="text-zinc-600 text-xs text-center py-8">No resolved bets yet — chart will appear here.</div>;
  }

  const W = 600;
  const H = 120;
  const PAD = { top: 12, right: 16, bottom: 24, left: 48 };
  const innerW = W - PAD.left - PAD.right;
  const innerH = H - PAD.top - PAD.bottom;

  // Include zero as starting point
  const allPnl = [0, ...series.map(p => p.pnl)];
  const minPnl = Math.min(...allPnl);
  const maxPnl = Math.max(...allPnl);
  const range = maxPnl - minPnl || 1;

  const toX = (i: number, total: number) => PAD.left + (i / Math.max(total - 1, 1)) * innerW;
  const toY = (v: number) => PAD.top + ((maxPnl - v) / range) * innerH;

  // Points including origin
  const points = [{ pnl: 0, ts: "", asset: "", outcome: "" }, ...series];
  const polyline = points
    .map((p, i) => `${toX(i, points.length)},${toY(p.pnl)}`)
    .join(" ");

  // Zero line y
  const zeroY = toY(0);
  const lastPnl = series[series.length - 1].pnl;
  const isPositive = lastPnl >= 0;

  // Grid lines: pick 3 horizontal ticks
  const ticks = [minPnl, (minPnl + maxPnl) / 2, maxPnl].map(v => Math.round(v * 100) / 100);

  return (
    <svg viewBox={`0 0 ${W} ${H}`} className="w-full h-auto" style={{ maxHeight: 140 }}>
      {/* Grid */}
      {ticks.map((v, i) => (
        <g key={i}>
          <line x1={PAD.left} x2={W - PAD.right} y1={toY(v)} y2={toY(v)} stroke="#27272a" strokeWidth="1" />
          <text x={PAD.left - 4} y={toY(v) + 4} textAnchor="end" fontSize="9" fill="#52525b">
            {v >= 0 ? `+$${v.toFixed(2)}` : `-$${Math.abs(v).toFixed(2)}`}
          </text>
        </g>
      ))}

      {/* Zero line */}
      {minPnl < 0 && maxPnl > 0 && (
        <line x1={PAD.left} x2={W - PAD.right} y1={zeroY} y2={zeroY} stroke="#52525b" strokeWidth="1" strokeDasharray="3,3" />
      )}

      {/* Fill area */}
      <defs>
        <linearGradient id="pnlGrad" x1="0" y1="0" x2="0" y2="1">
          <stop offset="0%" stopColor={isPositive ? "#22c55e" : "#ef4444"} stopOpacity="0.25" />
          <stop offset="100%" stopColor={isPositive ? "#22c55e" : "#ef4444"} stopOpacity="0.03" />
        </linearGradient>
      </defs>
      <polygon
        points={`${PAD.left},${toY(0)} ${polyline} ${toX(points.length - 1, points.length)},${toY(0)}`}
        fill="url(#pnlGrad)"
      />

      {/* Line */}
      <polyline points={polyline} fill="none" stroke={isPositive ? "#22c55e" : "#ef4444"} strokeWidth="1.5" strokeLinejoin="round" />

      {/* Dots for each resolved bet */}
      {series.map((p, i) => (
        <circle
          key={i}
          cx={toX(i + 1, points.length)}
          cy={toY(p.pnl)}
          r="2.5"
          fill={p.outcome === "WIN" ? "#22c55e" : "#ef4444"}
        >
          <title>{p.ts.slice(0, 19)} {p.asset} {p.outcome} → ${p.pnl.toFixed(2)}</title>
        </circle>
      ))}

      {/* X-axis label: first and last timestamp */}
      {series.length >= 1 && (
        <>
          <text x={toX(1, points.length)} y={H - 4} textAnchor="middle" fontSize="8" fill="#52525b">
            {series[0].ts.slice(11, 16)}
          </text>
          {series.length > 1 && (
            <text x={toX(points.length - 1, points.length)} y={H - 4} textAnchor="middle" fontSize="8" fill="#52525b">
              {series[series.length - 1].ts.slice(11, 16)}
            </text>
          )}
        </>
      )}
    </svg>
  );
}

function PortfolioPanel({ portfolio }: { portfolio: Portfolio | null }) {
  if (!portfolio?.stats) {
    return (
      <Card title="Portfolio · PnL Dashboard">
        <div className="text-zinc-500 text-sm">Loading portfolio data...</div>
      </Card>
    );
  }

  const { stats, by_asset, pnl_series } = portfolio;
  const realPnl = stats.real_pnl ?? 0;
  const decided = (stats.wins ?? 0) + (stats.losses ?? 0);
  const realPnlColor = realPnl > 0 ? "text-green-400" : realPnl < 0 ? "text-red-400" : "text-zinc-300";
  const winRatePct = stats.win_rate != null ? (stats.win_rate * 100).toFixed(1) : "—";
  const noLiveBets = pnl_series.length === 0;

  return (
    <div className="space-y-4">
      {/* Summary stats */}
      <Card title="Portfolio · PnL Summary">
        <div className="grid grid-cols-2 sm:grid-cols-4 gap-4 mb-4">
          {/* Real PnL — only live bets */}
          <div className="bg-zinc-800/60 rounded-lg p-3 text-center">
            <div className="text-xs text-zinc-500 mb-1">Real PnL</div>
            {noLiveBets ? (
              <>
                <div className="text-lg font-bold text-zinc-600">$0.00</div>
                <div className="text-xs text-yellow-600">dry run only</div>
              </>
            ) : (
              <>
                <div className={`text-2xl font-bold ${realPnlColor}`}>
                  {realPnl >= 0 ? "+" : ""}${realPnl.toFixed(2)}
                </div>
                <div className="text-xs text-zinc-600">${stats.bet_amount ?? 0}/bet · live</div>
              </>
            )}
          </div>

          {/* Prediction accuracy (all runs including dry run) */}
          <div className="bg-zinc-800/60 rounded-lg p-3 text-center">
            <div className="text-xs text-zinc-500 mb-1">Accuracy</div>
            <div className={`text-2xl font-bold ${stats.win_rate !== null && stats.win_rate >= 0.5 ? "text-green-400" : "text-red-400"}`}>
              {winRatePct}{stats.win_rate !== null ? "%" : ""}
            </div>
            <div className="text-xs text-zinc-600">{decided} decided</div>
          </div>

          <div className="bg-zinc-800/60 rounded-lg p-3 text-center">
            <div className="text-xs text-zinc-500 mb-1">Correct / Wrong</div>
            <div className="text-2xl font-bold">
              <span className="text-green-400">{stats.wins ?? 0}</span>
              <span className="text-zinc-600"> / </span>
              <span className="text-red-400">{stats.losses ?? 0}</span>
            </div>
            <div className="text-xs text-zinc-600">{stats.no_bet ?? 0} skipped</div>
          </div>

          <div className="bg-zinc-800/60 rounded-lg p-3 text-center">
            <div className="text-xs text-zinc-500 mb-1">Total Predictions</div>
            <div className="text-2xl font-bold text-zinc-200">{stats.total ?? 0}</div>
            <div className="text-xs text-zinc-600">{stats.pending ?? 0} pending</div>
          </div>
        </div>

        {/* Cumulative real PnL chart */}
        <div>
          <div className="text-xs text-zinc-500 mb-2">
            Cumulative real PnL over time
            {noLiveBets && <span className="ml-2 text-yellow-600">(no live bets yet — switch off DRY RUN to trade)</span>}
          </div>
          <PnlChart series={pnl_series} />
        </div>
      </Card>

      {/* Per-asset breakdown */}
      <Card title="Accuracy by Asset">
        {Object.keys(by_asset).length === 0 ? (
          <div className="text-zinc-600 text-sm">No data yet.</div>
        ) : (
          <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
            {ASSETS.map(asset => {
              const d = by_asset[asset];
              if (!d) return null;
              const dRealPnl = d.real_pnl ?? 0;
              const assetDecided = (d.wins ?? 0) + (d.losses ?? 0);
              const assetWinRate = assetDecided > 0 ? ((d.wins ?? 0) / assetDecided * 100).toFixed(0) : "—";
              const accent = ASSET_COLORS[asset].accent;
              const pColor = dRealPnl > 0 ? "text-green-400" : dRealPnl < 0 ? "text-red-400" : "text-zinc-400";
              return (
                <div key={asset} className="bg-zinc-800/50 border border-zinc-700/50 rounded-lg p-3">
                  <div className={`text-sm font-bold mb-2 ${accent}`}>{asset}</div>
                  <div className="space-y-1 text-xs">
                    <div className="flex justify-between">
                      <span className="text-zinc-500">Real PnL</span>
                      <span className={`font-bold ${pColor}`}>
                        {dRealPnl !== 0 ? `${dRealPnl >= 0 ? "+" : ""}$${dRealPnl.toFixed(2)}` : <span className="text-zinc-600">dry run</span>}
                      </span>
                    </div>
                    <div className="flex justify-between">
                      <span className="text-zinc-500">Accuracy</span>
                      <span className={assetDecided > 0 && d.wins / assetDecided >= 0.5 ? "text-green-400" : "text-red-400"}>
                        {assetWinRate}{assetDecided > 0 ? "%" : ""}
                      </span>
                    </div>
                    <div className="flex justify-between">
                      <span className="text-zinc-500">Correct / Wrong</span>
                      <span><span className="text-green-400">{d.wins}</span> / <span className="text-red-400">{d.losses}</span></span>
                    </div>
                    {(d.dry_run_wins + d.dry_run_losses) > 0 && (
                      <div className="flex justify-between">
                        <span className="text-zinc-500">Dry run W/L</span>
                        <span className="text-zinc-500">{d.dry_run_wins} / {d.dry_run_losses}</span>
                      </div>
                    )}
                    {d.pending > 0 && (
                      <div className="flex justify-between">
                        <span className="text-zinc-500">Pending</span>
                        <span className="text-yellow-500">{d.pending}</span>
                      </div>
                    )}
                    {assetDecided > 0 && (
                      <div className="mt-1.5 bg-zinc-700 rounded-full h-1.5 overflow-hidden">
                        <div
                          className="bg-green-500 h-1.5 rounded-full"
                          style={{ width: `${(d.wins / assetDecided) * 100}%` }}
                        />
                      </div>
                    )}
                  </div>
                </div>
              );
            })}
          </div>
        )}
      </Card>

      {/* Recent live bets */}
      {pnl_series.length > 0 && (
        <Card title="Live Bets · Real PnL">
          <div className="overflow-auto max-h-48">
            <table className="w-full text-xs">
              <thead>
                <tr className="text-zinc-500 border-b border-zinc-800">
                  <th className="text-left pb-1.5">Time</th>
                  <th className="text-left pb-1.5">Asset</th>
                  <th className="text-left pb-1.5">Result</th>
                  <th className="text-right pb-1.5">Cumul. PnL</th>
                </tr>
              </thead>
              <tbody>
                {[...pnl_series].reverse().slice(0, 30).map((p, i) => (
                  <tr key={i} className="border-b border-zinc-800/40 hover:bg-zinc-800/30">
                    <td className="py-1 text-zinc-500">{p.ts.slice(11, 19)}</td>
                    <td className={`py-1 font-bold ${ASSET_COLORS[p.asset as Asset]?.accent ?? "text-zinc-300"}`}>{p.asset}</td>
                    <td className={`py-1 font-semibold ${p.outcome === "WIN" ? "text-green-400" : "text-red-400"}`}>
                      {p.outcome === "WIN" ? "WIN ✓" : "LOSS ✗"}
                    </td>
                    <td className={`py-1 text-right font-mono ${p.pnl >= 0 ? "text-green-400" : "text-red-400"}`}>
                      {p.pnl >= 0 ? "+" : ""}${p.pnl.toFixed(2)}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </Card>
      )}
    </div>
  );
}

// ──────────────────────────────────────────────
// Main page
// ──────────────────────────────────────────────

export default function Dashboard() {
  const [activeTab, setActiveTab] = useState<Asset | "PORTFOLIO">("BTC");
  const activeAsset: Asset = activeTab === "PORTFOLIO" ? "BTC" : activeTab;
  const [portfolio, setPortfolio] = useState<Portfolio | null>(null);
  const [markets, setMarkets] = useState<Record<Asset, Market | null>>({ BTC: null, ETH: null, SOL: null });
  const [prices, setPrices] = useState<Record<Asset, PriceData | null>>({ BTC: null, ETH: null, SOL: null });
  const [signalsMap, setSignalsMap] = useState<Record<Asset, Signals | null>>({ BTC: null, ETH: null, SOL: null });
  const [predictions, setPredictions] = useState<Record<Asset, Prediction[]>>({ BTC: [], ETH: [], SOL: [] });
  const [status, setStatus] = useState<Status | null>(null);
  const [models, setModels] = useState<Models | null>(null);
  const [dryRun, setDryRun] = useState(true);
  const [setupReady, setSetupReady] = useState<boolean | null>(null);
  const [countdown, setCountdown] = useState(0);
  const [lastRefresh, setLastRefresh] = useState("—");
  const [apiError, setApiError] = useState(false);
  const [refreshInterval, setRefreshInterval] = useState(5);
  const [autoPredict, setAutoPredict] = useState(false);
  const [autoPredictOffset, setAutoPredictOffset] = useState(90);
  const [wallet, setWallet] = useState<{ address: string | null; evm_address: string | null; proxy_address: string | null; configured: boolean; logged_in?: boolean; account_name?: string | null; provider?: string } | null>(null);
  const [betAmount, setBetAmount] = useState(2);
  const [llmEnabled, setLlmEnabled] = useState(true);
  const [minConfidence, setMinConfidence] = useState(0.65);
  const [assetConfig, setAssetConfig] = useState<Record<Asset, AssetConfig>>({
    BTC: { predict: true, trade: true },
    ETH: { predict: true, trade: true },
    SOL: { predict: true, trade: true },
  });

  const fetchAll = useCallback(async () => {
    try {
      const [stat, mods, walletData, portfolioData, ...assetData] = await Promise.all([
        fetch(`${API}/status`).then(r => r.json()),
        fetch(`${API}/models`).then(r => r.json()),
        fetch(`${API}/wallet`).then(r => r.json()),
        fetch(`${API}/portfolio`).then(r => r.json()),
        // BTC
        fetch(`${API}/market/BTC`).then(r => r.json()),
        fetch(`${API}/price/BTC`).then(r => r.json()),
        fetch(`${API}/signals/BTC`).then(r => r.json()),
        fetch(`${API}/predictions?asset=BTC&limit=20`).then(r => r.json()),
        // ETH
        fetch(`${API}/market/ETH`).then(r => r.json()),
        fetch(`${API}/price/ETH`).then(r => r.json()),
        fetch(`${API}/signals/ETH`).then(r => r.json()),
        fetch(`${API}/predictions?asset=ETH&limit=20`).then(r => r.json()),
        // SOL
        fetch(`${API}/market/SOL`).then(r => r.json()),
        fetch(`${API}/price/SOL`).then(r => r.json()),
        fetch(`${API}/signals/SOL`).then(r => r.json()),
        fetch(`${API}/predictions?asset=SOL&limit=20`).then(r => r.json()),
      ]);

      setStatus(stat);
      setModels(mods);
      setWallet(walletData);
      setPortfolio(portfolioData);
      if (stat?.refresh_interval) setRefreshInterval(stat.refresh_interval);
      if (stat?.auto_predict !== undefined) setAutoPredict(stat.auto_predict);
      if (stat?.auto_predict_offset) setAutoPredictOffset(stat.auto_predict_offset);
      if (stat?.bet_amount_usdc) setBetAmount(stat.bet_amount_usdc);
      if (stat?.llm_enabled !== undefined) setLlmEnabled(stat.llm_enabled);
      if (stat?.min_trade_confidence) setMinConfidence(stat.min_trade_confidence);
      if (stat?.asset_config) setAssetConfig(stat.asset_config);

      const [btcMkt, btcPrice, btcSig, btcPreds,
             ethMkt, ethPrice, ethSig, ethPreds,
             solMkt, solPrice, solSig, solPreds] = assetData;

      setMarkets({ BTC: btcMkt.error ? null : btcMkt, ETH: ethMkt.error ? null : ethMkt, SOL: solMkt.error ? null : solMkt });
      setPrices({ BTC: btcPrice, ETH: ethPrice, SOL: solPrice });
      setSignalsMap({ BTC: btcSig, ETH: ethSig, SOL: solSig });
      setPredictions({ BTC: btcPreds, ETH: ethPreds, SOL: solPreds });
      setLastRefresh(new Date().toLocaleTimeString());
      setApiError(false);
    } catch {
      setApiError(true);
    }
  }, []);

  useEffect(() => {
    fetchAll();
    const t = setInterval(fetchAll, refreshInterval * 1000);
    return () => clearInterval(t);
  }, [fetchAll, refreshInterval]);

  // Check setup once on mount (slow endpoint — don't poll)
  useEffect(() => {
    fetch(`${API}/setup`).then(r => r.json()).then(d => setSetupReady(d?.ready ?? false)).catch(() => {});
  }, []);

  useEffect(() => {
    const tick = () => {
      const now = Date.now() / 1000;
      const next = Math.ceil(now / 300) * 300;
      setCountdown(Math.max(0, next - now));
    };
    tick();
    const t = setInterval(tick, 1000);
    return () => clearInterval(t);
  }, []);

  const runPrediction = async () => {
    const model = models?.selected ?? "claude-opus-4-6";
    await fetch(`${API}/predict?asset=${activeAsset}&dry_run=${dryRun}&model=${model}`, { method: "POST" });
    setTimeout(fetchAll, 1000);
  };

  const setModel = async (m: string) => {
    await fetch(`${API}/models/${m}`, { method: "POST" });
    setModels(prev => prev ? { ...prev, selected: m } : prev);
  };

  const changeRefreshInterval = async (s: number) => {
    await fetch(`${API}/config/refresh_interval/${s}`, { method: "POST" });
    setRefreshInterval(s);
  };

  const toggleAutoPredict = async (enabled: boolean) => {
    await fetch(`${API}/config/auto_predict?enabled=${enabled}&offset=${autoPredictOffset}&dry_run=${dryRun}`, { method: "POST" });
    setAutoPredict(enabled);
  };

  const changeAutoPredictOffset = async (offset: number) => {
    await fetch(`${API}/config/auto_predict?enabled=${autoPredict}&offset=${offset}&dry_run=${dryRun}`, { method: "POST" });
    setAutoPredictOffset(offset);
  };

  const changeBetAmount = async (amount: number) => {
    await fetch(`${API}/config/bet_amount/${amount}`, { method: "POST" });
    setBetAmount(amount);
  };

  const toggleLlm = async (enabled: boolean) => {
    await fetch(`${API}/config/llm_enabled?enabled=${enabled}`, { method: "POST" });
    setLlmEnabled(enabled);
  };

  const changeMinConfidence = async (v: number) => {
    await fetch(`${API}/config/min_confidence/${v}`, { method: "POST" });
    setMinConfidence(v);
  };

  const toggleAssetConfig = async (asset: Asset, key: "predict" | "trade", value: boolean) => {
    const next = { ...assetConfig[asset], [key]: value };
    await fetch(`${API}/config/assets/${asset}?predict=${next.predict}&trade=${next.trade}`, { method: "POST" });
    setAssetConfig(prev => ({ ...prev, [asset]: next }));
  };

  const mins = Math.floor(countdown / 60);
  const secs = Math.floor(countdown % 60);
  const running = status?.prediction_running?.[activeAsset] ?? false;
  const latestPred = status?.latest_predictions?.[activeAsset] ?? null;
  const showPortfolio = activeTab === "PORTFOLIO";

  return (
    <div className="min-h-screen p-4 max-w-7xl mx-auto">
      {/* Setup warning banner */}
      {setupReady === false && (
        <div className="flex items-center justify-between bg-yellow-900/20 border border-yellow-700/50 rounded-lg px-4 py-2.5 mb-4 text-xs">
          <span className="text-yellow-300">Setup incomplete — wallet, API key, or USDC balance missing.</span>
          <Link href="/setup" className="ml-4 px-2.5 py-1 bg-yellow-700/40 hover:bg-yellow-700/60 border border-yellow-600 rounded text-yellow-200 font-bold transition-colors whitespace-nowrap">
            Open Setup →
          </Link>
        </div>
      )}

      {/* Header */}
      <div className="flex items-center justify-between mb-4">
        <div>
          <h1 className="text-lg font-bold text-zinc-100">Polymarket 5m Bot</h1>
          <div className="text-xs text-zinc-500">Multi-asset · Claude Agent SDK</div>
        </div>

        <div className="flex items-center gap-3 flex-wrap justify-end">
          {apiError && <Badge color="red">API Offline</Badge>}

          {/* Setup link */}
          <Link
            href="/setup"
            className={`px-2 py-1 rounded text-xs font-bold border transition-colors ${
              setupReady === true
                ? "bg-green-900/30 border-green-700 text-green-400"
                : setupReady === false
                ? "bg-yellow-900/30 border-yellow-700 text-yellow-400"
                : "bg-zinc-800 border-zinc-700 text-zinc-500"
            }`}
            title="Setup & onboarding"
          >
            {setupReady === true ? "✓ Setup" : setupReady === false ? "⚠ Setup" : "Setup"}
          </Link>

          {/* LLM enable/disable toggle */}
          <button
            onClick={() => toggleLlm(!llmEnabled)}
            className={`px-2 py-1 rounded text-xs font-bold border transition-colors ${llmEnabled ? "bg-blue-900/40 border-blue-700 text-blue-400" : "bg-zinc-800 border-zinc-700 text-zinc-500 line-through"}`}
            title="Enable or disable LLM predictions"
          >
            LLM
          </button>

          {/* Model selector */}
          {models && (
            <select
              value={models.selected}
              onChange={e => setModel(e.target.value)}
              disabled={!llmEnabled}
              className="bg-zinc-800 border border-zinc-700 text-zinc-300 text-xs rounded px-2 py-1 focus:outline-none disabled:opacity-40"
            >
              {models.available.map(m => (
                <option key={m} value={m}>{m.replace("claude-", "").replace(/-(\d)/g, " $1")}</option>
              ))}
            </select>
          )}

          {/* Refresh interval selector */}
          <select
            value={refreshInterval}
            onChange={e => changeRefreshInterval(Number(e.target.value))}
            className="bg-zinc-800 border border-zinc-700 text-zinc-300 text-xs rounded px-2 py-1 focus:outline-none"
            title="Data refresh interval"
          >
            {[1, 2, 3, 5, 10, 15, 30].map(s => (
              <option key={s} value={s}>{s}s</option>
            ))}
          </select>

          {/* Bet amount selector */}
          <select
            value={betAmount}
            onChange={e => changeBetAmount(Number(e.target.value))}
            className="bg-zinc-800 border border-zinc-700 text-zinc-300 text-xs rounded px-2 py-1 focus:outline-none"
            title="USDC per bet"
          >
            {[1, 2, 5, 10, 20, 50].map(n => (
              <option key={n} value={n}>${n}</option>
            ))}
          </select>

          {/* Min confidence threshold */}
          <select
            value={minConfidence}
            onChange={e => changeMinConfidence(Number(e.target.value))}
            className="bg-zinc-800 border border-zinc-700 text-zinc-300 text-xs rounded px-2 py-1 focus:outline-none"
            title="Minimum confidence to place a real bet"
          >
            {[0.55, 0.60, 0.65, 0.70, 0.75, 0.80].map(v => (
              <option key={v} value={v}>≥{Math.round(v * 100)}% conf</option>
            ))}
          </select>

          <div className="text-xs text-zinc-500">
            Next: <span className="text-yellow-400 font-bold">{mins}:{secs.toString().padStart(2, "0")}</span>
            {autoPredict && (
              <span className={`ml-2 ${countdown <= autoPredictOffset ? "text-green-400 font-bold" : "text-zinc-600"}`}>
                {countdown <= autoPredictOffset ? "⚡firing" : `auto@${autoPredictOffset}s`}
              </span>
            )}
          </div>

          {/* Auto-predict offset */}
          <select
            value={autoPredictOffset}
            onChange={e => changeAutoPredictOffset(Number(e.target.value))}
            className="bg-zinc-800 border border-zinc-700 text-zinc-300 text-xs rounded px-2 py-1 focus:outline-none"
            title="Seconds before window close to auto-predict"
          >
            {[30, 60, 90, 120, 180].map(s => (
              <option key={s} value={s}>@{s}s</option>
            ))}
          </select>

          {/* Auto-predict toggle */}
          <button
            onClick={() => toggleAutoPredict(!autoPredict)}
            className={`px-2 py-1 rounded text-xs font-bold border transition-colors ${autoPredict ? "bg-green-900/40 border-green-700 text-green-400" : "bg-zinc-800 border-zinc-700 text-zinc-500"}`}
            title="Automatically run prediction before each window closes"
          >
            {autoPredict ? "AUTO ON" : "AUTO OFF"}
          </button>

          <button
            onClick={async () => {
              const next = !dryRun;
              setDryRun(next);
              if (autoPredict) {
                await fetch(`${API}/config/auto_predict?enabled=${autoPredict}&offset=${autoPredictOffset}&dry_run=${next}`, { method: "POST" });
              }
            }}
            className={`px-2 py-1 rounded text-xs font-bold border transition-colors ${dryRun ? "bg-yellow-900/30 border-yellow-700 text-yellow-400" : "bg-red-900/30 border-red-700 text-red-400"}`}
          >
            {dryRun ? "DRY RUN" : "LIVE"}
          </button>

          {!showPortfolio && (
            <button
              onClick={runPrediction}
              disabled={running || !llmEnabled || !assetConfig[activeAsset].predict}
              className="px-3 py-1.5 bg-blue-600 hover:bg-blue-500 disabled:bg-zinc-700 disabled:text-zinc-500 rounded text-sm font-bold transition-colors"
            >
              {running ? "Running..." : `Predict ${activeAsset}`}
            </button>
          )}

          <div className="text-xs text-zinc-600">{lastRefresh}</div>
        </div>
      </div>

      {/* Asset tabs */}
      <div className="flex gap-1 mb-4 border-b border-zinc-800">
        {ASSETS.map(asset => {
          const isActive = activeTab === asset;
          const { tab } = ASSET_COLORS[asset];
          return (
            <button
              key={asset}
              onClick={() => setActiveTab(asset)}
              className={`px-4 py-2 text-sm font-bold border-b-2 transition-colors ${
                isActive
                  ? tab
                  : "border-transparent text-zinc-500 hover:text-zinc-300"
              }`}
            >
              {asset}
              {status?.prediction_running?.[asset] && (
                <span className="ml-1.5 inline-block animate-spin text-xs">⟳</span>
              )}
            </button>
          );
        })}
        {/* Portfolio tab */}
        <button
          onClick={() => setActiveTab("PORTFOLIO")}
          className={`px-4 py-2 text-sm font-bold border-b-2 transition-colors ml-auto ${
            activeTab === "PORTFOLIO"
              ? "border-teal-500 text-teal-400"
              : "border-transparent text-zinc-500 hover:text-zinc-300"
          }`}
        >
          PORTFOLIO
          {portfolio?.stats?.real_pnl !== undefined && portfolio.stats.real_pnl !== 0 && (
            <span className={`ml-1.5 text-xs font-mono ${portfolio.stats.real_pnl > 0 ? "text-green-400" : "text-red-400"}`}>
              {portfolio.stats.real_pnl > 0 ? "+" : ""}${portfolio.stats.real_pnl.toFixed(2)}
            </span>
          )}
        </button>
      </div>

      {/* Per-asset config row (hidden on portfolio tab) */}
      {!showPortfolio && (
        <div className="flex gap-4 mb-4 px-1">
          {ASSETS.map(asset => {
            const cfg = assetConfig[asset];
            const accent = ASSET_COLORS[asset].accent;
            return (
              <div key={asset} className="flex items-center gap-1.5">
                <span className={`text-xs font-bold ${accent}`}>{asset}</span>
                <button
                  onClick={() => toggleAssetConfig(asset, "predict", !cfg.predict)}
                  className={`px-1.5 py-0.5 rounded text-xs font-medium border transition-colors ${cfg.predict ? "bg-blue-900/30 border-blue-700 text-blue-400" : "bg-zinc-800 border-zinc-700 text-zinc-600 line-through"}`}
                  title={`${asset} predictions ${cfg.predict ? "enabled" : "disabled"}`}
                >
                  PREDICT
                </button>
                <button
                  onClick={() => toggleAssetConfig(asset, "trade", !cfg.trade)}
                  className={`px-1.5 py-0.5 rounded text-xs font-medium border transition-colors ${cfg.trade ? "bg-green-900/30 border-green-700 text-green-400" : "bg-zinc-800 border-zinc-700 text-zinc-600 line-through"}`}
                  title={`${asset} trading ${cfg.trade ? "enabled" : "disabled"}`}
                >
                  TRADE
                </button>
              </div>
            );
          })}
        </div>
      )}

      {showPortfolio ? (
        <PortfolioPanel portfolio={portfolio} />
      ) : (
        <>
          {/* Grid for active asset */}
          <div className="grid grid-cols-2 gap-4 mb-4">
            <PricePanel data={prices[activeAsset]} asset={activeAsset} />
            <MarketPanel market={markets[activeAsset]} asset={activeAsset} />
          </div>

          <div className="grid grid-cols-2 gap-4 mb-4">
            <SignalsPanel signals={signalsMap[activeAsset]} />
            <PredictionPanel prediction={latestPred} running={running} asset={activeAsset} />
          </div>

          <HistoryPanel predictions={predictions[activeAsset]} asset={activeAsset} />
        </>
      )}

      {/* Footer */}
      <div className="mt-4 text-center text-xs text-zinc-700 space-y-1">
        <div>
          Data: {status?.last_data_refresh?.slice(11, 19) ?? "—"} UTC  ·
          Signals: {status?.last_signal_refresh?.slice(11, 19) ?? "—"} UTC  ·
          Trading: {status?.trading_enabled ? `enabled ($${status.bet_amount_usdc})` : "disabled"}  ·
          Model: {status?.selected_model?.replace("claude-", "") ?? "—"}
        </div>
        <div className="font-mono">
          {(() => {
            const addr = wallet?.evm_address ?? wallet?.proxy_address ?? wallet?.address;
            const short = addr ? `${addr.slice(0, 6)}…${addr.slice(-4)}` : null;
            if (wallet?.logged_in && addr) return (
              <>Wallet: <span className="text-zinc-400">{wallet.account_name}</span>{" · "}<span className="text-zinc-500" title={addr}>{short}</span></>
            );
            if (wallet?.configured) return <span className="text-yellow-600">Wallet: {wallet.account_name ?? "connected"}</span>;
            return <span className="text-zinc-700">Wallet: not configured</span>;
          })()}
        </div>
      </div>
    </div>
  );
}
