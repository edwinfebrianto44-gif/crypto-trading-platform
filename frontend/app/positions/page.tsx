"use client";

import { useQuery } from "@tanstack/react-query";
import { TrendingUp, RefreshCw } from "lucide-react";
import apiClient from "@/lib/api-client";
import { DashboardLayout } from "@/components/layout/dashboard-layout";
import type { ApiResponse, Position } from "@/types";

export default function PositionsPage() {
  const { data: posRes, isLoading, refetch } = useQuery<ApiResponse<Position[]>>({
    queryKey: ["all-positions"],
    queryFn: async () => {
      const res = await apiClient.get("/positions?status=OPEN");
      return res.data;
    },
    refetchInterval: 10000,
  });

  const positions = posRes?.data || [];

  return (
    <DashboardLayout>
      <div className="space-y-8 max-w-7xl mx-auto">
        <div className="flex flex-col md:flex-row md:items-center justify-between gap-4">
          <div>
            <h1 className="text-3xl font-extrabold tracking-tight text-white flex items-center gap-3">
              <TrendingUp className="w-7 h-7 text-emerald-400" /> Active Portfolio Positions
            </h1>
            <p className="text-sm text-gray-400 mt-1">
              Live unrealized profit/loss, margin usage, and position sizes.
            </p>
          </div>
          <button
            onClick={() => refetch()}
            className="p-2.5 rounded-xl border border-gray-800 bg-gray-900/60 hover:bg-gray-800 text-gray-400 hover:text-white transition-all self-start"
            title="Refresh Positions"
          >
            <RefreshCw className="w-4 h-4" />
          </button>
        </div>

        <div className="border border-gray-800/80 rounded-2xl bg-gray-900/40 backdrop-blur-sm overflow-hidden">
          <div className="overflow-x-auto">
            <table className="w-full text-left text-sm">
              <thead className="bg-gray-950/60 text-xs text-gray-400 uppercase font-semibold">
                <tr>
                  <th className="px-6 py-4">Symbol</th>
                  <th className="px-6 py-4">Side</th>
                  <th className="px-6 py-4">Market</th>
                  <th className="px-6 py-4">Entry Price</th>
                  <th className="px-6 py-4">Current Price</th>
                  <th className="px-6 py-4">Position Size</th>
                  <th className="px-6 py-4">Mode</th>
                  <th className="px-6 py-4 text-right">Unrealized PnL</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-gray-800/60 text-gray-300 font-medium">
                {positions.length === 0 ? (
                  <tr>
                    <td colSpan={8} className="px-6 py-12 text-center text-gray-500">
                      No active open positions.
                    </td>
                  </tr>
                ) : (
                  positions.map((pos) => (
                    <tr key={pos.id} className="hover:bg-gray-800/30 transition-colors">
                      <td className="px-6 py-4 font-bold text-white">{pos.symbol}</td>
                      <td className="px-6 py-4">
                        <span
                          className={`px-2 py-0.5 rounded text-xs font-bold ${
                            pos.side === "LONG"
                              ? "bg-emerald-500/10 text-emerald-400 border border-emerald-500/20"
                              : "bg-rose-500/10 text-rose-400 border border-rose-500/20"
                          }`}
                        >
                          {pos.side}
                        </span>
                      </td>
                      <td className="px-6 py-4 text-xs text-gray-400">{pos.market_type}</td>
                      <td className="px-6 py-4">${pos.entry_price}</td>
                      <td className="px-6 py-4 font-semibold text-gray-200">
                        ${pos.current_price || pos.entry_price}
                      </td>
                      <td className="px-6 py-4">{pos.quantity}</td>
                      <td className="px-6 py-4">
                        <span
                          className={`px-2 py-0.5 rounded text-[10px] font-semibold ${
                            pos.trading_mode === "REAL"
                              ? "bg-amber-500/10 text-amber-400 border border-amber-500/20"
                              : "bg-cyan-500/10 text-cyan-400 border border-cyan-500/20"
                          }`}
                        >
                          {pos.trading_mode}
                        </span>
                      </td>
                      <td className="px-6 py-4 text-right font-bold text-emerald-400 text-base">
                        +${pos.unrealized_pnl}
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
