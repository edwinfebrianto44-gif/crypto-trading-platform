"use client";

import { useQuery } from "@tanstack/react-query";
import {
  Wallet,
  TrendingUp,
  Percent,
  Layers,
  ArrowUpRight,
  ArrowDownRight,
  Activity,
  Plus,
  RefreshCw,
} from "lucide-react";
import Link from "next/link";
import apiClient from "@/lib/api-client";
import { DashboardLayout } from "@/components/layout/dashboard-layout";
import type { ApiResponse, DashboardOverview, Order, Position } from "@/types";

export default function DashboardPage() {
  const { data: overviewRes, isLoading, refetch } = useQuery<ApiResponse<DashboardOverview>>({
    queryKey: ["analytics-overview"],
    queryFn: async () => {
      const res = await apiClient.get("/analytics/overview");
      return res.data;
    },
    refetchInterval: 10000,
  });

  const { data: positionsRes } = useQuery<ApiResponse<Position[]>>({
    queryKey: ["positions"],
    queryFn: async () => {
      const res = await apiClient.get("/positions?status=OPEN");
      return res.data;
    },
    refetchInterval: 10000,
  });

  const { data: ordersRes } = useQuery<ApiResponse<Order[]>>({
    queryKey: ["recent-orders"],
    queryFn: async () => {
      const res = await apiClient.get("/orders?per_page=5");
      return res.data;
    },
    refetchInterval: 10000,
  });

  const overview = overviewRes?.data;
  const positions = positionsRes?.data || [];
  const orders = ordersRes?.data || [];

  return (
    <DashboardLayout>
      <div className="space-y-8 max-w-7xl mx-auto">
        {/* Header */}
        <div className="flex flex-col md:flex-row md:items-center justify-between gap-4">
          <div>
            <h1 className="text-3xl font-extrabold tracking-tight text-white">
              Trading Overview
            </h1>
            <p className="text-sm text-gray-400 mt-1">
              Live portfolio balance, automated signals, and performance metrics.
            </p>
          </div>
          <div className="flex items-center gap-3">
            <button
              onClick={() => refetch()}
              className="p-2.5 rounded-xl border border-gray-800 bg-gray-900/60 hover:bg-gray-800 text-gray-400 hover:text-white transition-all"
              title="Refresh Data"
            >
              <RefreshCw className="w-4 h-4" />
            </button>
            <Link
              href="/strategies"
              className="inline-flex items-center gap-2 px-4 py-2.5 rounded-xl bg-emerald-500 hover:bg-emerald-400 text-gray-950 font-bold text-sm shadow-md shadow-emerald-500/20 transition-all hover:scale-[1.02]"
            >
              <Plus className="w-4 h-4" /> Create Strategy
            </Link>
          </div>
        </div>

        {/* Metrics Grid */}
        <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-5">
          {/* Card 1: Total Balance */}
          <div className="p-5 rounded-2xl border border-gray-800/80 bg-gray-900/40 backdrop-blur-sm">
            <div className="flex items-center justify-between">
              <span className="text-xs font-semibold text-gray-400">Total Balance</span>
              <div className="p-2 rounded-lg bg-emerald-500/10 text-emerald-400">
                <Wallet className="w-4 h-4" />
              </div>
            </div>
            <div className="mt-3">
              <div className="text-2xl font-bold text-white tracking-tight">
                ${overview?.total_balance || "10,000.00"}
              </div>
              <p className="text-xs text-gray-500 mt-1">USD Virtual / Spot Balance</p>
            </div>
          </div>

          {/* Card 2: Unrealized PnL */}
          <div className="p-5 rounded-2xl border border-gray-800/80 bg-gray-900/40 backdrop-blur-sm">
            <div className="flex items-center justify-between">
              <span className="text-xs font-semibold text-gray-400">Unrealized PnL</span>
              <div className="p-2 rounded-lg bg-teal-500/10 text-teal-400">
                <TrendingUp className="w-4 h-4" />
              </div>
            </div>
            <div className="mt-3">
              <div className="text-2xl font-bold text-emerald-400 tracking-tight flex items-center gap-1">
                +${overview?.unrealized_pnl || "0.00"}
                <ArrowUpRight className="w-4 h-4" />
              </div>
              <p className="text-xs text-gray-500 mt-1">Live active positions</p>
            </div>
          </div>

          {/* Card 3: Win Rate */}
          <div className="p-5 rounded-2xl border border-gray-800/80 bg-gray-900/40 backdrop-blur-sm">
            <div className="flex items-center justify-between">
              <span className="text-xs font-semibold text-gray-400">Win Rate</span>
              <div className="p-2 rounded-lg bg-cyan-500/10 text-cyan-400">
                <Percent className="w-4 h-4" />
              </div>
            </div>
            <div className="mt-3">
              <div className="text-2xl font-bold text-white tracking-tight">
                {overview?.win_rate || "0.0%"}
              </div>
              <p className="text-xs text-gray-500 mt-1">
                {overview?.total_trades || 0} Total Completed Trades
              </p>
            </div>
          </div>

          {/* Card 4: Active Strategies */}
          <div className="p-5 rounded-2xl border border-gray-800/80 bg-gray-900/40 backdrop-blur-sm">
            <div className="flex items-center justify-between">
              <span className="text-xs font-semibold text-gray-400">Active Strategies</span>
              <div className="p-2 rounded-lg bg-emerald-500/10 text-emerald-400">
                <Layers className="w-4 h-4" />
              </div>
            </div>
            <div className="mt-3">
              <div className="text-2xl font-bold text-white tracking-tight">
                {overview?.active_strategies || 0}
              </div>
              <p className="text-xs text-gray-500 mt-1">Listening to Webhooks</p>
            </div>
          </div>
        </div>

        {/* Active Positions Table */}
        <div className="border border-gray-800/80 rounded-2xl bg-gray-900/40 backdrop-blur-sm overflow-hidden">
          <div className="p-5 border-b border-gray-800/80 flex items-center justify-between">
            <div className="flex items-center gap-2">
              <Activity className="w-4 h-4 text-emerald-400" />
              <h2 className="font-bold text-base text-gray-100">Active Positions</h2>
            </div>
            <Link
              href="/positions"
              className="text-xs font-semibold text-emerald-400 hover:text-emerald-300"
            >
              View All Positions →
            </Link>
          </div>

          <div className="overflow-x-auto">
            <table className="w-full text-left text-sm">
              <thead className="bg-gray-950/60 text-xs text-gray-400 uppercase font-semibold">
                <tr>
                  <th className="px-6 py-3.5">Symbol</th>
                  <th className="px-6 py-3.5">Side</th>
                  <th className="px-6 py-3.5">Market</th>
                  <th className="px-6 py-3.5">Entry Price</th>
                  <th className="px-6 py-3.5">Quantity</th>
                  <th className="px-6 py-3.5">PnL (USD)</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-gray-800/60 text-gray-300 font-medium">
                {positions.length === 0 ? (
                  <tr>
                    <td colSpan={6} className="px-6 py-8 text-center text-gray-500">
                      No open positions. Trigger a TradingView signal to start automated trading.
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
                      <td className="px-6 py-4 text-gray-400 text-xs">{pos.market_type}</td>
                      <td className="px-6 py-4">${pos.entry_price}</td>
                      <td className="px-6 py-4">{pos.quantity}</td>
                      <td className="px-6 py-4 text-emerald-400 font-bold">
                        +${pos.unrealized_pnl}
                      </td>
                    </tr>
                  ))
                )}
              </tbody>
            </table>
          </div>
        </div>

        {/* Recent Orders Table */}
        <div className="border border-gray-800/80 rounded-2xl bg-gray-900/40 backdrop-blur-sm overflow-hidden">
          <div className="p-5 border-b border-gray-800/80 flex items-center justify-between">
            <h2 className="font-bold text-base text-gray-100">Recent Order Activity</h2>
            <Link
              href="/orders"
              className="text-xs font-semibold text-emerald-400 hover:text-emerald-300"
            >
              View Full Order Log →
            </Link>
          </div>

          <div className="overflow-x-auto">
            <table className="w-full text-left text-sm">
              <thead className="bg-gray-950/60 text-xs text-gray-400 uppercase font-semibold">
                <tr>
                  <th className="px-6 py-3.5">Symbol</th>
                  <th className="px-6 py-3.5">Side</th>
                  <th className="px-6 py-3.5">Type</th>
                  <th className="px-6 py-3.5">Quantity</th>
                  <th className="px-6 py-3.5">Fill Price</th>
                  <th className="px-6 py-3.5">Status</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-gray-800/60 text-gray-300 font-medium">
                {orders.length === 0 ? (
                  <tr>
                    <td colSpan={6} className="px-6 py-8 text-center text-gray-500">
                      No order execution history found.
                    </td>
                  </tr>
                ) : (
                  orders.map((ord) => (
                    <tr key={ord.id} className="hover:bg-gray-800/30 transition-colors">
                      <td className="px-6 py-4 font-bold text-white">{ord.symbol}</td>
                      <td className="px-6 py-4">
                        <span
                          className={`font-semibold ${
                            ord.side === "BUY" ? "text-emerald-400" : "text-rose-400"
                          }`}
                        >
                          {ord.side}
                        </span>
                      </td>
                      <td className="px-6 py-4 text-gray-400 text-xs">{ord.order_type}</td>
                      <td className="px-6 py-4">{ord.quantity}</td>
                      <td className="px-6 py-4">
                        {ord.average_fill_price ? `$${ord.average_fill_price}` : "-"}
                      </td>
                      <td className="px-6 py-4">
                        <span className="px-2 py-0.5 rounded text-xs font-semibold bg-emerald-500/10 text-emerald-400 border border-emerald-500/20">
                          {ord.status}
                        </span>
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
