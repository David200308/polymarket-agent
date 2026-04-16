"use client";

import { useEffect, useState, useCallback } from "react";
import Link from "next/link";

const API = "http://localhost:8000/api";

type SetupStep = {
  id: string;
  label: string;
  ok: boolean;
  detail: string;
  fix: string;
  info?: boolean;
  mode?: string;
};

type SetupData = {
  ready: boolean;
  steps: SetupStep[];
  wallet_address: string | null;
  usdc_balance: number | null;
};

// ──────────────────────────────────────────────
// Step card
// ──────────────────────────────────────────────

function StepCard({
  step,
  index,
  expanded,
  onToggle,
}: {
  step: SetupStep;
  index: number;
  expanded: boolean;
  onToggle: () => void;
}) {
  const isInfo = step.info;
  const icon = isInfo ? "ℹ" : step.ok ? "✓" : "✗";
  const iconColor = isInfo
    ? "text-blue-400 bg-blue-900/30 border-blue-700"
    : step.ok
    ? "text-green-400 bg-green-900/30 border-green-700"
    : "text-red-400 bg-red-900/30 border-red-700";
  const cardBorder = isInfo
    ? "border-zinc-700"
    : step.ok
    ? "border-green-800/40"
    : "border-red-800/40";

  return (
    <div className={`border rounded-lg overflow-hidden ${cardBorder}`}>
      <button
        onClick={onToggle}
        className="w-full flex items-center gap-4 p-4 hover:bg-zinc-800/40 transition-colors text-left"
      >
        {/* Step number */}
        <div className="text-xs text-zinc-600 w-4 shrink-0">{index + 1}</div>

        {/* Status icon */}
        <div
          className={`w-7 h-7 rounded-full border flex items-center justify-center text-sm font-bold shrink-0 ${iconColor}`}
        >
          {icon}
        </div>

        {/* Label + detail */}
        <div className="flex-1 min-w-0">
          <div className={`text-sm font-semibold ${step.ok || isInfo ? "text-zinc-200" : "text-red-300"}`}>
            {step.label}
          </div>
          <div className="text-xs text-zinc-500 truncate mt-0.5">{step.detail}</div>
        </div>

        {/* Expand toggle */}
        {!step.ok && !isInfo && (
          <div className="text-xs text-zinc-600 shrink-0">{expanded ? "▲" : "▼ fix"}</div>
        )}
      </button>

      {/* Fix instructions */}
      {expanded && !step.ok && !isInfo && (
        <div className="px-4 pb-4 border-t border-zinc-800 pt-3">
          {step.id === "claude_auth" ? (
            <div className="space-y-3">
              <div>
                <div className="text-xs text-zinc-400 mb-1.5 font-semibold">Option A — Claude Code CLI <span className="text-zinc-600 font-normal">(recommended, no API key needed)</span></div>
                <code className="block bg-zinc-800 text-yellow-300 text-xs rounded px-3 py-2 font-mono">
                  claude login
                </code>
              </div>
              <div className="text-xs text-zinc-600 text-center">— or —</div>
              <div>
                <div className="text-xs text-zinc-400 mb-1.5 font-semibold">Option B — Anthropic API key</div>
                <code className="block bg-zinc-800 text-yellow-300 text-xs rounded px-3 py-2 font-mono break-all">
                  echo &quot;ANTHROPIC_API_KEY=sk-ant-...&quot; &gt;&gt; .env
                </code>
              </div>
            </div>
          ) : (
            <>
              <div className="text-xs text-zinc-500 mb-2">How to fix:</div>
              <code className="block bg-zinc-800 text-yellow-300 text-xs rounded px-3 py-2 font-mono break-all">
                {step.fix}
              </code>
            </>
          )}
        </div>
      )}
    </div>
  );
}

// ──────────────────────────────────────────────
// Architecture overview
// ──────────────────────────────────────────────

function ArchDiagram() {
  return (
    <div className="bg-zinc-900 border border-zinc-800 rounded-lg p-5">
      <div className="text-xs text-zinc-500 uppercase tracking-widest mb-4">How it works</div>
      <div className="flex flex-col gap-2 text-xs">
        {/* Row 1 */}
        <div className="flex items-center gap-2">
          <div className="bg-blue-900/40 border border-blue-700 rounded px-3 py-1.5 text-blue-300 font-semibold">
            Claude (Anthropic API)
          </div>
          <div className="text-zinc-600">analyzes price + signals</div>
        </div>

        <div className="ml-4 text-zinc-700">↓ prediction (UP/DOWN + confidence)</div>

        {/* Row 2 */}
        <div className="flex items-center gap-2">
          <div className="bg-purple-900/40 border border-purple-700 rounded px-3 py-1.5 text-purple-300 font-semibold">
            FastAPI Server
          </div>
          <div className="text-zinc-600">routes bet if confidence ≥ threshold</div>
        </div>

        <div className="ml-4 text-zinc-700">↓ order</div>

        {/* Row 3 */}
        <div className="flex items-center gap-2">
          <div className="bg-orange-900/40 border border-orange-700 rounded px-3 py-1.5 text-orange-300 font-semibold">
            py-clob-client SDK
          </div>
          <div className="text-zinc-600">builds EIP-712 signed order</div>
        </div>

        <div className="ml-4 text-zinc-700">↓ sign-message --type eip712</div>

        {/* Row 4 */}
        <div className="flex items-center gap-2">
          <div className="bg-teal-900/40 border border-teal-700 rounded px-3 py-1.5 text-teal-300 font-semibold">
            onchainos CLI (TEE)
          </div>
          <div className="text-zinc-600">signs inside enclave — no key exposed</div>
        </div>

        <div className="ml-4 text-zinc-700">↓ signed order</div>

        {/* Row 5 */}
        <div className="flex items-center gap-2">
          <div className="bg-green-900/40 border border-green-700 rounded px-3 py-1.5 text-green-300 font-semibold">
            Polymarket CLOB
          </div>
          <div className="text-zinc-600">executes on Polygon</div>
        </div>
      </div>
    </div>
  );
}

// ──────────────────────────────────────────────
// Main page
// ──────────────────────────────────────────────

export default function SetupPage() {
  const [data, setData] = useState<SetupData | null>(null);
  const [error, setError] = useState(false);
  const [loading, setLoading] = useState(true);
  const [expanded, setExpanded] = useState<string | null>(null);

  const refresh = useCallback(async () => {
    try {
      const res = await fetch(`${API}/setup`);
      const json = await res.json();
      setData(json);
      setError(false);
    } catch {
      setError(true);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    refresh();
  }, [refresh]);

  const completedCount = data?.steps.filter((s) => s.ok).length ?? 0;
  const totalRequired = data?.steps.filter((s) => !s.info).length ?? 0;
  const pct = totalRequired > 0 ? Math.round((completedCount / data!.steps.length) * 100) : 0;

  return (
    <div className="min-h-screen p-6 max-w-3xl mx-auto">
      {/* Header */}
      <div className="flex items-center justify-between mb-6">
        <div>
          <h1 className="text-lg font-bold text-zinc-100">Polymarket Bot · Setup</h1>
          <div className="text-xs text-zinc-500 mt-0.5">
            Configure your wallet, API keys, and trading mode before going live.
          </div>
        </div>
        <div className="flex items-center gap-3">
          <button
            onClick={refresh}
            className="px-3 py-1.5 bg-zinc-800 hover:bg-zinc-700 border border-zinc-700 rounded text-xs text-zinc-300 transition-colors"
          >
            Re-check
          </button>
          <Link
            href="/"
            className="px-3 py-1.5 bg-blue-600 hover:bg-blue-500 rounded text-xs font-bold transition-colors"
          >
            Dashboard →
          </Link>
        </div>
      </div>

      {/* Progress bar */}
      {data && (
        <div className="mb-6">
          <div className="flex justify-between items-center mb-1.5">
            <span className="text-xs text-zinc-500">Setup progress</span>
            <span className={`text-xs font-bold ${data.ready ? "text-green-400" : "text-yellow-400"}`}>
              {data.ready ? "Ready to trade" : `${completedCount} / ${data.steps.length} steps done`}
            </span>
          </div>
          <div className="bg-zinc-800 rounded-full h-2">
            <div
              className={`h-2 rounded-full transition-all ${data.ready ? "bg-green-500" : "bg-yellow-500"}`}
              style={{ width: `${pct}%` }}
            />
          </div>
        </div>
      )}

      {loading && (
        <div className="text-zinc-500 text-sm py-8 text-center">Checking setup…</div>
      )}

      {error && (
        <div className="bg-red-900/30 border border-red-800 rounded-lg p-4 mb-4 text-sm text-red-300">
          Cannot reach the backend server at <code className="text-red-200">localhost:8000</code>.
          <br />
          Start it with: <code className="text-yellow-300">python server.py</code>
        </div>
      )}

      {/* Step checklist */}
      {data && (
        <div className="space-y-3 mb-8">
          {data.steps.map((step, i) => (
            <StepCard
              key={step.id}
              step={step}
              index={i}
              expanded={expanded === step.id}
              onToggle={() => setExpanded(expanded === step.id ? null : step.id)}
            />
          ))}
        </div>
      )}

      {/* Wallet summary box */}
      {data?.wallet_address && (
        <div className="bg-zinc-900 border border-teal-800/50 rounded-lg p-4 mb-6">
          <div className="text-xs text-zinc-500 uppercase tracking-widest mb-2">Active Wallet</div>
          <div className="flex items-center justify-between flex-wrap gap-2">
            <code className="text-teal-300 text-xs break-all">{data.wallet_address}</code>
            {data.usdc_balance !== null && (
              <span className={`text-sm font-bold ${data.usdc_balance > 0 ? "text-green-400" : "text-zinc-500"}`}>
                ${data.usdc_balance.toFixed(2)} USDC
              </span>
            )}
          </div>
          <div className="text-xs text-zinc-600 mt-1.5">
            TEE-secured via onchainos · private key never exposed
          </div>
        </div>
      )}

      {/* Quick-start commands */}
      <div className="bg-zinc-900 border border-zinc-800 rounded-lg p-5 mb-6">
        <div className="text-xs text-zinc-500 uppercase tracking-widest mb-3">Quick start</div>
        <div className="space-y-2 text-xs font-mono">
          {[
            ["# 1. Claude auth — pick ONE:", null],
            ["claude login                          # Option A: Claude Code (no API key)", "text-yellow-300"],
            ["echo 'ANTHROPIC_API_KEY=sk-ant-...' >> .env   # Option B: API key", "text-zinc-500"],
            ["", null],
            ["# 2. Install onchainos CLI (OKX agentic wallet)", null],
            ["curl -sSL https://raw.githubusercontent.com/okx/onchainos-skills/main/install.sh | bash", "text-yellow-300"],
            ["", null],
            ["# 3. Log in to your OKX agentic wallet", null],
            ["onchainos wallet login your@email.com", "text-yellow-300"],
            ["", null],
            ["# 4. Copy and fill in .env (trading config)", null],
            ["cp .env.example .env  &&  nano .env", "text-yellow-300"],
            ["", null],
            ["# 5. Start the backend", null],
            ["python server.py", "text-yellow-300"],
            ["", null],
            ["# 6. Start the dashboard", null],
            ["cd dashboard && pnpm dev", "text-yellow-300"],
          ].map(([line, color], i) =>
            line === "" ? (
              <div key={i} className="h-1" />
            ) : color ? (
              <div key={i} className={color as string}>{line}</div>
            ) : (
              <div key={i} className="text-zinc-600">{line}</div>
            )
          )}
        </div>
      </div>

      {/* Architecture diagram */}
      <ArchDiagram />

      {/* Footer */}
      <div className="mt-6 text-center text-xs text-zinc-700">
        Polymarket 5m Bot · OKX OnChainOS · Claude Agent SDK
      </div>
    </div>
  );
}
