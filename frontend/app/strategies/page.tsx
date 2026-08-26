"use client";

import { useState } from "react";
import { useQuery, useMutation, useQueryClient } from "@tanstack/react-query";
import { Plus, Play, Pause, Trash2, Copy, Check, ShieldAlert, Cpu } from "lucide-react";
import apiClient from "@/lib/api-client";
import { DashboardLayout } from "@/components/layout/dashboard-layout";
import type { ApiResponse, Strategy, StrategyRule } from "@/types";

export default function StrategiesPage() {
  const queryClient = useQueryClient();
  const [showBuilder, setShowBuilder] = useState(false);
  const [copiedId, setCopiedId] = useState<string | null>(null);

  // Form State
  const [name, setName] = useState("");
  const [symbol, setSymbol] = useState("BTCUSDT");
  const [marketType, setMarketType] = useState<"SPOT" | "FUTURES">("FUTURES");
  const [tradingMode, setTradingMode] = useState<"PAPER" | "REAL">("PAPER");
  const [leverage, setLeverage] = useState(10);
  const [marginType, setMarginType] = useState<"ISOLATED" | "CROSS">("ISOLATED");
  const [orderType, setOrderType] = useState<"MARKET" | "LIMIT">("MARKET");
  const [positionSide, setPositionSide] = useState<"LONG" | "SHORT">("LONG");
  const [tpPercent, setTpPercent] = useState("3.0");
  const [slPercent, setSlPercent] = useState("1.5");

  const { data: strategiesRes, isLoading } = useQuery<ApiResponse<Strategy[]>>({
    queryKey: ["strategies"],
    queryFn: async () => {
      const res = await apiClient.get("/strategies");
      return res.data;
    },
  });

  const createMutation = useMutation({
    mutationFn: async () => {
      const rules = [
        {
          rule_type: "TAKE_PROFIT",
          percentage: tpPercent,
          quantity_percent: "100",
        },
        {
          rule_type: "STOP_LOSS",
          percentage: slPercent,
        },
      ];

      const payload = {
        name,
        symbol: symbol.toUpperCase(),
        market_type: marketType,
        trading_mode: tradingMode,
        leverage: marketType === "FUTURES" ? leverage : 1,
        margin_type: marketType === "FUTURES" ? marginType : undefined,
        order_type: orderType,
        position_side: positionSide,
        rules,
      };

      const res = await apiClient.post("/strategies", payload);
      return res.data;
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["strategies"] });
      setShowBuilder(false);
      setName("");
    },
  });

  const activateMutation = useMutation({
    mutationFn: async (id: string) => {
      await apiClient.post(`/strategies/${id}/activate`);
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["strategies"] });
    },
  });

  const pauseMutation = useMutation({
    mutationFn: async (id: string) => {
      await apiClient.post(`/strategies/${id}/pause`);
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["strategies"] });
    },
  });

  const deleteMutation = useMutation({
    mutationFn: async (id: string) => {
      await apiClient.delete(`/strategies/${id}`);
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["strategies"] });
    },
  });

  const handleCopyWebhook = (strategy: Strategy) => {
    const payload = JSON.stringify(
      {
        strategy_id: strategy.id,
        symbol: strategy.symbol,
        action: "BUY",
        price: 65000.0,
        timestamp: Math.floor(Date.now() / 1000),
        secret: strategy.webhook_secret,
        signal_id: `sig_${Date.now()}`,
      },
      null,
      2
    );
    navigator.clipboard.writeText(payload);
    setCopiedId(strategy.id);
    setTimeout(() => setCopiedId(null), 2000);
  };

  const strategies = strategiesRes?.data || [];

  return (
    <DashboardLayout>
      <div className="space-y-8 max-w-7xl mx-auto">
        {/* Header */}
        <div className="flex flex-col md:flex-row md:items-center justify-between gap-4">
          <div>
            <h1 className="text-3xl font-extrabold tracking-tight text-white">
              Trading Strategies
            </h1>
            <p className="text-sm text-gray-400 mt-1">
              Create, configure risk parameters, and monitor TradingView webhook hooks.
            </p>
          </div>
          <button
            onClick={() => setShowBuilder(!showBuilder)}
            className="inline-flex items-center gap-2 px-4 py-2.5 rounded-xl bg-emerald-500 hover:bg-emerald-400 text-gray-950 font-bold text-sm shadow-md shadow-emerald-500/20 transition-all hover:scale-[1.02]"
          >
            <Plus className="w-4 h-4" /> {showBuilder ? "Close Builder" : "New Strategy"}
          </button>
        </div>

        {/* Strategy Builder Form Modal / Accordion */}
        {showBuilder && (
          <div className="p-6 rounded-2xl border border-emerald-500/30 bg-gray-900/80 backdrop-blur-md space-y-6">
            <h2 className="text-xl font-bold text-white flex items-center gap-2">
              <Cpu className="w-5 h-5 text-emerald-400" /> Strategy Builder & Risk Settings
            </h2>

            <div className="grid grid-cols-1 md:grid-cols-3 gap-5">
              <div>
                <label className="text-xs font-semibold text-gray-300">Strategy Name</label>
                <input
                  type="text"
                  value={name}
                  onChange={(e) => setName(e.target.value)}
                  placeholder="e.g. BTC Breakout Strategy"
                  className="mt-1.5 w-full px-3.5 py-2.5 rounded-xl bg-gray-950 border border-gray-800 text-white text-sm focus:border-emerald-500 focus:outline-none"
                />
              </div>

              <div>
                <label className="text-xs font-semibold text-gray-300">Symbol Pair</label>
                <input
                  type="text"
                  value={symbol}
                  onChange={(e) => setSymbol(e.target.value)}
                  placeholder="BTCUSDT"
                  className="mt-1.5 w-full px-3.5 py-2.5 rounded-xl bg-gray-950 border border-gray-800 text-white text-sm uppercase focus:border-emerald-500 focus:outline-none"
                />
              </div>

              <div>
                <label className="text-xs font-semibold text-gray-300">Trading Mode</label>
                <select
                  value={tradingMode}
                  onChange={(e) => setTradingMode(e.target.value as any)}
                  className="mt-1.5 w-full px-3.5 py-2.5 rounded-xl bg-gray-950 border border-gray-800 text-white text-sm focus:border-emerald-500 focus:outline-none"
                >
                  <option value="PAPER">Paper Trading (Simulated)</option>
                  <option value="REAL">Real Execution (Binance)</option>
                </select>
              </div>

              <div>
                <label className="text-xs font-semibold text-gray-300">Market Type</label>
                <select
                  value={marketType}
                  onChange={(e) => setMarketType(e.target.value as any)}
                  className="mt-1.5 w-full px-3.5 py-2.5 rounded-xl bg-gray-950 border border-gray-800 text-white text-sm focus:border-emerald-500 focus:outline-none"
                >
                  <option value="FUTURES">Binance USD-M Futures</option>
                  <option value="SPOT">Binance Spot</option>
                </select>
              </div>

              {marketType === "FUTURES" && (
                <>
                  <div>
                    <label className="text-xs font-semibold text-gray-300">
                      Leverage ({leverage}x)
                    </label>
                    <input
                      type="number"
                      min={1}
                      max={125}
                      value={leverage}
                      onChange={(e) => setLeverage(Number(e.target.value))}
                      className="mt-1.5 w-full px-3.5 py-2.5 rounded-xl bg-gray-950 border border-gray-800 text-white text-sm focus:border-emerald-500 focus:outline-none"
                    />
                  </div>

                  <div>
                    <label className="text-xs font-semibold text-gray-300">Margin Type</label>
                    <select
                      value={marginType}
                      onChange={(e) => setMarginType(e.target.value as any)}
                      className="mt-1.5 w-full px-3.5 py-2.5 rounded-xl bg-gray-950 border border-gray-800 text-white text-sm focus:border-emerald-500 focus:outline-none"
                    >
                      <option value="ISOLATED">Isolated Margin</option>
                      <option value="CROSS">Cross Margin</option>
                    </select>
                  </div>
                </>
              )}

              <div>
                <label className="text-xs font-semibold text-gray-300">Take Profit (% Gain)</label>
                <input
                  type="text"
                  value={tpPercent}
                  onChange={(e) => setTpPercent(e.target.value)}
                  placeholder="3.0"
                  className="mt-1.5 w-full px-3.5 py-2.5 rounded-xl bg-gray-950 border border-gray-800 text-white text-sm focus:border-emerald-500 focus:outline-none"
                />
              </div>

              <div>
                <label className="text-xs font-semibold text-gray-300">Stop Loss (% Loss)</label>
                <input
                  type="text"
                  value={slPercent}
                  onChange={(e) => setSlPercent(e.target.value)}
                  placeholder="1.5"
                  className="mt-1.5 w-full px-3.5 py-2.5 rounded-xl bg-gray-950 border border-gray-800 text-white text-sm focus:border-emerald-500 focus:outline-none"
                />
              </div>
            </div>

            <div className="flex justify-end gap-3 pt-4 border-t border-gray-800">
              <button
                type="button"
                onClick={() => setShowBuilder(false)}
                className="px-4 py-2 rounded-xl text-gray-400 hover:text-white text-sm"
              >
                Cancel
              </button>
              <button
                type="button"
                onClick={() => createMutation.mutate()}
                disabled={!name || createMutation.isPending}
                className="px-6 py-2.5 rounded-xl bg-emerald-500 hover:bg-emerald-400 text-gray-950 font-bold text-sm shadow-md shadow-emerald-500/20 disabled:opacity-50"
              >
                {createMutation.isPending ? "Creating..." : "Save Strategy"}
              </button>
            </div>
          </div>
        )}

        {/* Strategy List Table */}
        <div className="border border-gray-800/80 rounded-2xl bg-gray-900/40 backdrop-blur-sm overflow-hidden">
          <div className="overflow-x-auto">
            <table className="w-full text-left text-sm">
              <thead className="bg-gray-950/60 text-xs text-gray-400 uppercase font-semibold">
                <tr>
                  <th className="px-6 py-4">Strategy</th>
                  <th className="px-6 py-4">Symbol</th>
                  <th className="px-6 py-4">Market</th>
                  <th className="px-6 py-4">Mode</th>
                  <th className="px-6 py-4">Status</th>
                  <th className="px-6 py-4">TradingView Payload</th>
                  <th className="px-6 py-4 text-right">Actions</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-gray-800/60 text-gray-300 font-medium">
                {strategies.length === 0 ? (
                  <tr>
                    <td colSpan={7} className="px-6 py-8 text-center text-gray-500">
                      No strategies created yet. Click "New Strategy" above.
                    </td>
                  </tr>
                ) : (
                  strategies.map((strat) => (
                    <tr key={strat.id} className="hover:bg-gray-800/30 transition-colors">
                      <td className="px-6 py-4 font-bold text-white">{strat.name}</td>
                      <td className="px-6 py-4 font-semibold text-emerald-400">{strat.symbol}</td>
                      <td className="px-6 py-4 text-xs text-gray-400">{strat.market_type}</td>
                      <td className="px-6 py-4">
                        <span
                          className={`px-2 py-0.5 rounded text-xs font-semibold ${
                            strat.trading_mode === "REAL"
                              ? "bg-amber-500/10 text-amber-400 border border-amber-500/20"
                              : "bg-cyan-500/10 text-cyan-400 border border-cyan-500/20"
                          }`}
                        >
                          {strat.trading_mode}
                        </span>
                      </td>
                      <td className="px-6 py-4">
                        <span
                          className={`px-2 py-0.5 rounded text-xs font-bold ${
                            strat.status === "ACTIVE"
                              ? "bg-emerald-500/10 text-emerald-400 border border-emerald-500/20"
                              : "bg-gray-800 text-gray-400"
                          }`}
                        >
                          {strat.status}
                        </span>
                      </td>
                      <td className="px-6 py-4">
                        <button
                          onClick={() => handleCopyWebhook(strat)}
                          className="inline-flex items-center gap-1.5 text-xs text-emerald-400 bg-emerald-500/10 hover:bg-emerald-500/20 border border-emerald-500/30 px-2.5 py-1.5 rounded-lg transition-colors"
                        >
                          {copiedId === strat.id ? (
                            <>
                              <Check className="w-3.5 h-3.5" /> Copied!
                            </>
                          ) : (
                            <>
                              <Copy className="w-3.5 h-3.5" /> Copy JSON Alert
                            </>
                          )}
                        </button>
                      </td>
                      <td className="px-6 py-4 text-right">
                        <div className="flex items-center justify-end gap-2">
                          {strat.status === "ACTIVE" ? (
                            <button
                              onClick={() => pauseMutation.mutate(strat.id)}
                              title="Pause Strategy"
                              className="p-1.5 rounded-lg bg-gray-800 text-amber-400 hover:bg-amber-500/20 transition-colors"
                            >
                              <Pause className="w-4 h-4" />
                            </button>
                          ) : (
                            <button
                              onClick={() => activateMutation.mutate(strat.id)}
                              title="Activate Strategy"
                              className="p-1.5 rounded-lg bg-emerald-500/10 text-emerald-400 hover:bg-emerald-500/20 border border-emerald-500/20 transition-colors"
                            >
                              <Play className="w-4 h-4" />
                            </button>
                          )}
                          <button
                            onClick={() => deleteMutation.mutate(strat.id)}
                            title="Delete Strategy"
                            className="p-1.5 rounded-lg bg-gray-800 text-rose-400 hover:bg-rose-500/20 transition-colors"
                          >
                            <Trash2 className="w-4 h-4" />
                          </button>
                        </div>
                      </td>
                    </tr>
                  ))
                )}
              </tbody>
            </table>
          </div>
        </div>
      </div>
    </DashboardLayout>
  );
}
