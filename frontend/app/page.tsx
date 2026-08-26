"use client";

import Link from "next/link";
import { ArrowRight, Bot, ShieldCheck, Zap, LineChart, Cpu, Lock } from "lucide-react";

export default function HomePage() {
  return (
    <div className="min-h-screen bg-gradient-to-b from-gray-950 via-gray-900 to-gray-950 text-white flex flex-col">
      {/* Top Navigation */}
      <header className="border-b border-gray-800/80 backdrop-blur-md sticky top-0 z-50 bg-gray-950/70">
        <div className="max-w-7xl mx-auto px-6 h-16 flex items-center justify-between">
          <div className="flex items-center gap-3">
            <div className="w-10 h-10 rounded-xl bg-gradient-to-tr from-emerald-500 to-teal-400 flex items-center justify-center shadow-lg shadow-emerald-500/20">
              <Bot className="w-6 h-6 text-gray-950" />
            </div>
            <span className="font-bold text-xl tracking-tight bg-clip-text text-transparent bg-gradient-to-r from-white via-gray-200 to-gray-400">
              CryptoTrader<span className="text-emerald-400">.Pro</span>
            </span>
          </div>
          <div className="flex items-center gap-4">
            <Link
              href="/login"
              className="text-sm font-medium text-gray-300 hover:text-white transition-colors"
            >
              Sign In
            </Link>
            <Link
              href="/register"
              className="text-sm font-medium px-4 py-2 rounded-lg bg-emerald-500 hover:bg-emerald-400 text-gray-950 transition-all font-semibold shadow-md shadow-emerald-500/20"
            >
              Get Started
            </Link>
          </div>
        </div>
      </header>

      {/* Hero Section */}
      <main className="flex-1 max-w-7xl mx-auto px-6 py-20 flex flex-col items-center text-center justify-center">
        <div className="inline-flex items-center gap-2 px-4 py-1.5 rounded-full border border-emerald-500/30 bg-emerald-500/10 text-emerald-400 text-xs font-semibold mb-8 backdrop-blur-sm">
          <Zap className="w-3.5 h-3.5" /> High-Performance Trading Automation
        </div>
        <h1 className="text-5xl md:text-7xl font-extrabold tracking-tight max-w-4xl leading-tight">
          Automate TradingView Alerts to{" "}
          <span className="bg-clip-text text-transparent bg-gradient-to-r from-emerald-400 via-teal-300 to-cyan-400">
            Binance Execution
          </span>
        </h1>
        <p className="mt-6 text-lg md:text-xl text-gray-400 max-w-2xl font-normal leading-relaxed">
          Production-grade trading engine supporting Spot & Futures, automated multi-level Take-Profit,
          stop loss, risk sizing, and paper trading with sub-millisecond execution.
        </p>

        <div className="mt-10 flex flex-wrap gap-4 justify-center">
          <Link
            href="/dashboard"
            className="inline-flex items-center gap-2 px-6 py-3.5 rounded-xl bg-emerald-500 hover:bg-emerald-400 text-gray-950 font-bold transition-all shadow-xl shadow-emerald-500/25 hover:scale-[1.02]"
          >
            Launch Dashboard <ArrowRight className="w-4 h-4" />
          </Link>
          <Link
            href="/register"
            className="inline-flex items-center gap-2 px-6 py-3.5 rounded-xl border border-gray-800 hover:border-gray-700 bg-gray-900/50 hover:bg-gray-800/60 text-gray-200 font-semibold transition-all"
          >
            Create Strategy
          </Link>
        </div>

        {/* Feature Grid */}
        <div className="grid grid-cols-1 md:grid-cols-3 gap-6 mt-24 text-left w-full">
          <div className="p-6 rounded-2xl border border-gray-800/80 bg-gray-900/40 backdrop-blur-sm hover:border-emerald-500/30 transition-all group">
            <div className="w-12 h-12 rounded-xl bg-emerald-500/10 text-emerald-400 flex items-center justify-center mb-4 group-hover:scale-110 transition-transform">
              <Zap className="w-6 h-6" />
            </div>
            <h3 className="text-xl font-bold text-gray-100 mb-2">Idempotent Webhooks</h3>
            <p className="text-gray-400 text-sm leading-relaxed">
              Deduplication by signal key, timestamp tolerance, and instant async worker queues ensure no duplicate orders.
            </p>
          </div>

          <div className="p-6 rounded-2xl border border-gray-800/80 bg-gray-900/40 backdrop-blur-sm hover:border-teal-500/30 transition-all group">
            <div className="w-12 h-12 rounded-xl bg-teal-500/10 text-teal-400 flex items-center justify-center mb-4 group-hover:scale-110 transition-transform">
              <ShieldCheck className="w-6 h-6" />
            </div>
            <h3 className="text-xl font-bold text-gray-100 mb-2">Automated Risk Engine</h3>
            <p className="text-gray-400 text-sm leading-relaxed">
              Fixed, % portfolio, and risk-based sizing with multi-level Take-Profit partial close and liquidation preview.
            </p>
          </div>

          <div className="p-6 rounded-2xl border border-gray-800/80 bg-gray-900/40 backdrop-blur-sm hover:border-cyan-500/30 transition-all group">
            <div className="w-12 h-12 rounded-xl bg-cyan-500/10 text-cyan-400 flex items-center justify-center mb-4 group-hover:scale-110 transition-transform">
              <Lock className="w-6 h-6" />
            </div>
            <h3 className="text-xl font-bold text-gray-100 mb-2">Fernet Encrypted Secrets</h3>
            <p className="text-gray-400 text-sm leading-relaxed">
              API secrets are encrypted at rest, never logged, and masked in all client responses.
            </p>
          </div>
        </div>
      </main>

      {/* Footer */}
      <footer className="border-t border-gray-900 py-8 text-center text-xs text-gray-600">
        © 2026 CryptoTrader.Pro — Automated Trading Engine. All rights reserved.
      </footer>
    </div>
  );
}
