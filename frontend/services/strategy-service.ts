/**
 * Strategies API service — handles strategy CRUD operations.
 */

import apiClient from "@/lib/api-client";
import type { ApiResponse, Strategy } from "@/types";

export interface StrategyCreatePayload {
  name: string;
  description?: string;
  exchange?: string;
  market_type: "SPOT" | "FUTURES";
  symbol: string;
  leverage?: number;
  margin_type?: "ISOLATED" | "CROSS";
  order_type?: "MARKET" | "LIMIT";
  position_side?: "LONG" | "SHORT";
  trading_mode?: "REAL" | "PAPER";
  credential_id?: string;
  rules?: Array<{
    rule_type: "ENTRY" | "TAKE_PROFIT" | "STOP_LOSS";
    priority?: number;
    target_price?: string;
    percentage?: string;
    quantity_percent?: string;
    parameters?: Record<string, unknown>;
  }>;
}

export interface StrategyListParams {
  page?: number;
  per_page?: number;
  status?: string;
  market_type?: string;
}

export const strategyService = {
  async list(
    params?: StrategyListParams
  ): Promise<ApiResponse<Strategy[]>> {
    const response = await apiClient.get("/strategies", { params });
    return response.data;
  },

  async get(id: string): Promise<ApiResponse<Strategy>> {
    const response = await apiClient.get(`/strategies/${id}`);
    return response.data;
  },

  async create(
    payload: StrategyCreatePayload
  ): Promise<ApiResponse<Strategy>> {
    const response = await apiClient.post("/strategies", payload);
    return response.data;
  },

  async update(
    id: string,
    payload: Partial<StrategyCreatePayload>
  ): Promise<ApiResponse<Strategy>> {
    const response = await apiClient.patch(`/strategies/${id}`, payload);
    return response.data;
  },

  async delete(id: string): Promise<ApiResponse<null>> {
    const response = await apiClient.delete(`/strategies/${id}`);
    return response.data;
  },

  async activate(id: string): Promise<ApiResponse<null>> {
    const response = await apiClient.post(`/strategies/${id}/activate`);
    return response.data;
  },

  async pause(id: string): Promise<ApiResponse<null>> {
    const response = await apiClient.post(`/strategies/${id}/pause`);
    return response.data;
  },
};
