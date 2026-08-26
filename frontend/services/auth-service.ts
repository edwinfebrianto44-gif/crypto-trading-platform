/**
 * Auth API service — handles all authentication-related API calls.
 */

import apiClient from "@/lib/api-client";
import type { ApiResponse, TokenResponse, User } from "@/types";

export interface RegisterPayload {
  email: string;
  username: string;
  password: string;
  confirm_password: string;
}

export interface LoginPayload {
  email: string;
  password: string;
}

export const authService = {
  async register(payload: RegisterPayload): Promise<ApiResponse<User>> {
    const response = await apiClient.post("/auth/register", payload);
    return response.data;
  },

  async login(payload: LoginPayload): Promise<ApiResponse<TokenResponse>> {
    const response = await apiClient.post("/auth/login", payload);
    const data = response.data;

    // Store tokens
    if (data.success && data.data) {
      localStorage.setItem("access_token", data.data.access_token);
      localStorage.setItem("refresh_token", data.data.refresh_token);
    }

    return data;
  },

  async logout(): Promise<void> {
    try {
      await apiClient.post("/auth/logout");
    } finally {
      localStorage.removeItem("access_token");
      localStorage.removeItem("refresh_token");
    }
  },

  async getMe(): Promise<ApiResponse<User>> {
    const response = await apiClient.get("/auth/me");
    return response.data;
  },

  async refreshToken(
    refreshToken: string
  ): Promise<ApiResponse<TokenResponse>> {
    const response = await apiClient.post("/auth/refresh", {
      refresh_token: refreshToken,
    });
    return response.data;
  },
};
