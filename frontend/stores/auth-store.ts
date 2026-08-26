/**
 * Auth Store — Zustand store for authentication state.
 *
 * Only manages client-side UI state (logged in/out, user profile).
 * Server state (token refresh, user data) is handled by TanStack Query.
 */

import { create } from "zustand";

interface User {
  id: string;
  email: string;
  username: string;
  role: string;
  is_active: boolean;
  is_verified: boolean;
  is_2fa_enabled: boolean;
}

interface AuthState {
  user: User | null;
  isAuthenticated: boolean;
  isLoading: boolean;

  setUser: (user: User) => void;
  setLoading: (loading: boolean) => void;
  logout: () => void;
}

export const useAuthStore = create<AuthState>((set) => ({
  user: null,
  isAuthenticated: false,
  isLoading: true,

  setUser: (user: User) =>
    set({ user, isAuthenticated: true, isLoading: false }),

  setLoading: (isLoading: boolean) => set({ isLoading }),

  logout: () => {
    if (typeof window !== "undefined") {
      localStorage.removeItem("access_token");
      localStorage.removeItem("refresh_token");
    }
    set({ user: null, isAuthenticated: false, isLoading: false });
  },
}));
