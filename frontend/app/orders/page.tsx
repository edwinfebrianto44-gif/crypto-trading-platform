"use client";

import { useQuery } from "@tanstack/react-query";
import { ArrowLeftRight, RefreshCw } from "lucide-react";
import apiClient from "@/lib/api-client";
import { DashboardLayout } from "@/components/layout/dashboard-layout";
import type { ApiResponse, Order } from "@/types";

export default function OrdersPage() {
  const { data: ordersRes, isLoading, refetch } = useQuery<ApiResponse<Order[]>>({
    queryKey: ["all-orders"],
    queryFn: async () => {
      const res = await apiClient.get("/orders?per_page=50");
      return res.data;
    },
    refetchInterval: 10000,
  });

  const orders = ordersRes?.data || [];

  return (
    <DashboardLayout>
      <div className="space-y-8 max-w-7xl mx-auto">
        <div className="flex flex-col md:flex-row md:items-center justify-between gap-4">
          <div>
            <h1 className="text-3xl font-extrabold tracking-tight text-white flex items-center gap-3">
              <ArrowLeftRight className="w-7 h-7 text-emerald-400" /> Order History & Executions
            </h1>
            <p className="text-sm text-gray-400 mt-1">
              Real-time audit log of all orders sent from Webhook signals to Binance.
            </p>
          </div>
          <button
            onClick={() => refetch()}
            className="p-2.5 rounded-xl border border-gray-800 bg-gray-900/60 hover:bg-gray-800 text-gray-400 hover:text-white transition-all self-start"
            title="Refresh Orders"
          >
            <RefreshCw className="w-4 h-4" />
          </button>
        </div>

        <div className="border border-gray-800/80 rounded-2xl bg-gray-900/40 backdrop-blur-sm overflow-hidden">
          <div className="overflow-x-auto">
            <table className="w-full text-left text-sm">
              <thead className="bg-gray-950/60 text-xs text-gray-400 uppercase font-semibold">
                <tr>
                  <th className="px-6 py-4">Time</th>
                  <th className="px-6 py-4">Symbol</th>
                  <th className="px-6 py-4">Side</th>
                  <th className="px-6 py-4">Market</th>
                  <th className="px-6 py-4">Quantity</th>
                  <th className="px-6 py-4">Avg Price</th>
                  <th className="px-6 py-4">Mode</th>
                  <th className="px-6 py-4">Status</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-gray-800/60 text-gray-300 font-medium">
                {orders.length === 0 ? (
                  <tr>
                    <td colSpan={8} className="px-6 py-12 text-center text-gray-500">
                      No order execution records found.
                    </td>
                  </tr>
                ) : (
                  orders.map((ord) => (
                    <tr key={ord.id} className="hover:bg-gray-800/30 transition-colors">
                      <td className="px-6 py-4 text-xs text-gray-400">
                        {new Date(ord.created_at).toLocaleTimeString([], {
                          hour: "2-digit",
                          minute: "2-digit",
                          second: "2-digit",
                        })}
                      </td>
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
                      <td className="px-6 py-4 text-xs text-gray-400">{ord.market_type}</td>
                      <td className="px-6 py-4">{ord.quantity}</td>
                      <td className="px-6 py-4">
                        {ord.average_fill_price ? `$${ord.average_fill_price}` : "-"}
                      </td>
                      <td className="px-6 py-4">
                        <span
                          className={`px-2 py-0.5 rounded text-[10px] font-semibold ${
                            ord.trading_mode === "REAL"
                              ? "bg-amber-500/10 text-amber-400 border border-amber-500/20"
                              : "bg-cyan-500/10 text-cyan-400 border border-cyan-500/20"
                          }`}
                        >
                          {ord.trading_mode}
                        </span>
                      </td>
                      <td className="px-6 py-4">
                        <span
                          className={`px-2.5 py-1 rounded-full text-xs font-semibold ${
                            ord.status === "FILLED"
                              ? "bg-emerald-500/10 text-emerald-400 border border-emerald-500/20"
                              : ord.status === "FAILED"
                              ? "bg-rose-500/10 text-rose-400 border border-rose-500/20"
                              : ord.status === "RETRYING"
                              ? "bg-amber-500/10 text-amber-400 border border-amber-500/20 animate-pulse"
                              : "bg-gray-800 text-gray-300"
                          }`}
                        >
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
