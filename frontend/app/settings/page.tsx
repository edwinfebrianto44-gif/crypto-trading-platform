"use client";

import { useState } from "react";
import { useQuery, useMutation, useQueryClient } from "@tanstack/react-query";
import { Key, ShieldCheck, Plus, Trash2, CheckCircle2, XCircle } from "lucide-react";
import apiClient from "@/lib/api-client";
import { DashboardLayout } from "@/components/layout/dashboard-layout";
import type { ApiResponse, ExchangeCredential } from "@/types";

export default function SettingsPage() {
  const queryClient = useQueryClient();
  const [showAdd, setShowAdd] = useState(false);
  const [label, setLabel] = useState("");
  const [apiKey, setApiKey] = useState("");
  const [apiSecret, setApiSecret] = useState("");
  const [validationResult, setValidationResult] = useState<{ [id: string]: { valid: boolean; message: string } }>({});

  const { data: credsRes, isLoading } = useQuery<ApiResponse<ExchangeCredential[]>>({
    queryKey: ["exchange-credentials"],
    queryFn: async () => {
      const res = await apiClient.get("/exchange-credentials");
      return res.data;
    },
  });

  const addMutation = useMutation({
    mutationFn: async () => {
      const payload = {
        exchange: "BINANCE",
        label,
        api_key: apiKey,
        api_secret: apiSecret,
      };
      const res = await apiClient.post("/exchange-credentials", payload);
      return res.data;
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["exchange-credentials"] });
      setShowAdd(false);
      setLabel("");
      setApiKey("");
      setApiSecret("");
    },
  });

  const deleteMutation = useMutation({
    mutationFn: async (id: string) => {
      await apiClient.delete(`/exchange-credentials/${id}`);
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["exchange-credentials"] });
    },
  });

  const validateMutation = useMutation({
    mutationFn: async (id: string) => {
      const res = await apiClient.post(`/exchange-credentials/${id}/validate`);
      return { id, data: res.data };
    },
    onSuccess: ({ id, data }) => {
      setValidationResult((prev) => ({
        ...prev,
        [id]: { valid: data.success, message: data.message },
      }));
    },
  });

  const credentials = credsRes?.data || [];

  return (
    <DashboardLayout>
      <div className="space-y-8 max-w-5xl mx-auto">
        {/* Header */}
        <div className="flex flex-col md:flex-row md:items-center justify-between gap-4">
          <div>
            <h1 className="text-3xl font-extrabold tracking-tight text-white">
              Exchange API Credentials
            </h1>
            <p className="text-sm text-gray-400 mt-1">
              Store encrypted Binance API Keys with Fernet security. Secrets are never exposed in responses or logs.
            </p>
          </div>
          <button
            onClick={() => setShowAdd(!showAdd)}
            className="inline-flex items-center gap-2 px-4 py-2.5 rounded-xl bg-emerald-500 hover:bg-emerald-400 text-gray-950 font-bold text-sm shadow-md shadow-emerald-500/20 transition-all hover:scale-[1.02]"
          >
            <Plus className="w-4 h-4" /> Add Credentials
          </button>
        </div>

        {/* Add Credentials Modal */}
        {showAdd && (
          <div className="p-6 rounded-2xl border border-emerald-500/30 bg-gray-900/80 backdrop-blur-md space-y-5">
            <h2 className="text-lg font-bold text-white flex items-center gap-2">
              <Key className="w-5 h-5 text-emerald-400" /> New Binance API Key
            </h2>

            <div className="space-y-4">
              <div>
                <label className="text-xs font-semibold text-gray-300">Account Label</label>
                <input
                  type="text"
                  value={label}
                  onChange={(e) => setLabel(e.target.value)}
                  placeholder="e.g. Binance Futures Main"
                  className="mt-1.5 w-full px-3.5 py-2.5 rounded-xl bg-gray-950 border border-gray-800 text-white text-sm focus:border-emerald-500 focus:outline-none"
                />
              </div>

              <div>
                <label className="text-xs font-semibold text-gray-300">API Key</label>
                <input
                  type="text"
                  value={apiKey}
                  onChange={(e) => setApiKey(e.target.value)}
                  placeholder="Binance API Key"
                  className="mt-1.5 w-full px-3.5 py-2.5 rounded-xl bg-gray-950 border border-gray-800 text-white text-sm font-mono focus:border-emerald-500 focus:outline-none"
                />
              </div>

              <div>
                <label className="text-xs font-semibold text-gray-300">API Secret</label>
                <input
                  type="password"
                  value={apiSecret}
                  onChange={(e) => setApiSecret(e.target.value)}
                  placeholder="Binance API Secret"
                  className="mt-1.5 w-full px-3.5 py-2.5 rounded-xl bg-gray-950 border border-gray-800 text-white text-sm font-mono focus:border-emerald-500 focus:outline-none"
                />
              </div>
            </div>

            <div className="flex justify-end gap-3 pt-4 border-t border-gray-800">
              <button
                type="button"
                onClick={() => setShowAdd(false)}
                className="px-4 py-2 rounded-xl text-gray-400 hover:text-white text-sm"
              >
                Cancel
              </button>
              <button
                type="button"
                onClick={() => addMutation.mutate()}
                disabled={!label || !apiKey || !apiSecret || addMutation.isPending}
                className="px-6 py-2.5 rounded-xl bg-emerald-500 hover:bg-emerald-400 text-gray-950 font-bold text-sm shadow-md shadow-emerald-500/20 disabled:opacity-50"
              >
                {addMutation.isPending ? "Encrypting & Storing..." : "Save Credential"}
              </button>
            </div>
          </div>
        )}

        {/* Credentials List */}
        <div className="space-y-4">
          {credentials.length === 0 ? (
            <div className="p-8 rounded-2xl border border-gray-800/80 bg-gray-900/30 text-center text-gray-500">
              No API credentials configured. Add a Binance API Key to enable REAL trading mode.
            </div>
          ) : (
            credentials.map((cred) => (
              <div
                key={cred.id}
                className="p-5 rounded-2xl border border-gray-800/80 bg-gray-900/40 flex flex-col md:flex-row md:items-center justify-between gap-4"
              >
                <div className="space-y-1">
                  <div className="flex items-center gap-2">
                    <span className="font-bold text-white text-base">{cred.label}</span>
                    <span className="px-2 py-0.5 rounded text-[10px] font-bold bg-amber-500/10 text-amber-400 border border-amber-500/20">
                      {cred.exchange}
                    </span>
                  </div>
                  <p className="text-xs text-gray-400 font-mono">
                    API Key: <span className="text-gray-300">{cred.api_key_masked}</span>
                  </p>
                  {validationResult[cred.id] && (
                    <div
                      className={`text-xs font-semibold flex items-center gap-1.5 mt-2 ${
                        validationResult[cred.id].valid ? "text-emerald-400" : "text-rose-400"
                      }`}
                    >
                      {validationResult[cred.id].valid ? (
                        <CheckCircle2 className="w-4 h-4" />
                      ) : (
                        <XCircle className="w-4 h-4" />
                      )}
                      {validationResult[cred.id].message}
                    </div>
                  )}
                </div>

                <div className="flex items-center gap-3">
                  <button
                    onClick={() => validateMutation.mutate(cred.id)}
                    disabled={validateMutation.isPending}
                    className="px-3.5 py-2 rounded-xl text-xs font-semibold bg-gray-800 hover:bg-gray-700 text-gray-200 transition-colors"
                  >
                    Test Connection
                  </button>
                  <button
                    onClick={() => deleteMutation.mutate(cred.id)}
                    className="p-2 rounded-xl bg-gray-800 text-rose-400 hover:bg-rose-500/20 transition-colors"
                    title="Delete Credentials"
                  >
                    <Trash2 className="w-4 h-4" />
                  </button>
                </div>
              </div>
            ))
          )}
        </div>
      </div>
    </DashboardLayout>
  );
}
