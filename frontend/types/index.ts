/**
 * Global TypeScript types for the application.
 */

// ---- API Response Types ----

export interface ApiResponse<T> {
  success: boolean;
  data: T | null;
  message: string;
  meta?: PaginationMeta;
}

export interface PaginationMeta {
  page: number;
  per_page: number;
  total: number;
  total_pages: number;
}

export interface ApiError {
  success: false;
  error: {
    code: string;
    message: string;
    details: Array<{ field?: string; message: string }>;
  };
}

// ---- Auth Types ----

export interface User {
  id: string;
  email: string;
  username: string;
  role: "USER" | "ADMIN";
  is_active: boolean;
  is_verified: boolean;
  is_2fa_enabled: boolean;
  email_verified_at: string | null;
  created_at: string;
}

export interface TokenResponse {
  access_token: string;
  refresh_token: string;
  token_type: string;
  expires_in: number;
}

// ---- Strategy Types ----

export interface Strategy {
  id: string;
  name: string;
  description: string | null;
  exchange: string;
  market_type: "SPOT" | "FUTURES";
  symbol: string;
  leverage: number;
  margin_type: "ISOLATED" | "CROSS" | null;
  order_type: "MARKET" | "LIMIT";
  position_side: "LONG" | "SHORT";
  trading_mode: "REAL" | "PAPER";
  status: "DRAFT" | "ACTIVE" | "PAUSED" | "ARCHIVED";
  webhook_secret: string;
  rules: StrategyRule[];
  created_at: string;
  updated_at: string;
}

export interface StrategyRule {
  id: string;
  rule_type: "ENTRY" | "TAKE_PROFIT" | "STOP_LOSS";
  priority: number;
  target_price: string | null;
  percentage: string | null;
  quantity_percent: string | null;
  parameters: Record<string, unknown> | null;
  is_active: boolean;
}

// ---- Order Types ----

export interface Order {
  id: string;
  strategy_id: string | null;
  exchange_order_id: string | null;
  symbol: string;
  side: "BUY" | "SELL";
  order_type: "MARKET" | "LIMIT";
  market_type: "SPOT" | "FUTURES";
  position_side: "LONG" | "SHORT" | null;
  quantity: string;
  price: string | null;
  filled_quantity: string;
  average_fill_price: string | null;
  commission: string;
  status: OrderStatus;
  trading_mode: "REAL" | "PAPER";
  retry_count: number;
  error_message: string | null;
  submitted_at: string | null;
  filled_at: string | null;
  created_at: string;
  updated_at: string;
}

export type OrderStatus =
  | "PENDING"
  | "QUEUED"
  | "PROCESSING"
  | "SUBMITTED"
  | "PARTIALLY_FILLED"
  | "FILLED"
  | "CANCELLED"
  | "REJECTED"
  | "FAILED"
  | "RETRYING";

// ---- Position Types ----

export interface Position {
  id: string;
  strategy_id: string | null;
  symbol: string;
  side: "LONG" | "SHORT";
  market_type: "SPOT" | "FUTURES";
  entry_price: string;
  current_price: string;
  quantity: string;
  unrealized_pnl: string;
  realized_pnl: string;
  margin_used: string;
  leverage: number;
  status: "OPEN" | "CLOSED" | "LIQUIDATED";
  trading_mode: "REAL" | "PAPER";
  opened_at: string;
  closed_at: string | null;
}

// ---- Analytics Types ----

export interface DashboardOverview {
  total_balance: string;
  available_balance: string;
  unrealized_pnl: string;
  realized_pnl: string;
  win_rate: string;
  total_trades: number;
  active_positions: number;
  active_strategies: number;
}

export interface PerformanceMetrics {
  total_pnl: string;
  win_rate: string;
  loss_rate: string;
  profit_factor: string;
  average_win: string;
  average_loss: string;
  max_drawdown: string;
  total_trades: number;
  winning_trades: number;
  losing_trades: number;
}

// ---- Exchange Credential Types ----

export interface ExchangeCredential {
  id: string;
  exchange: string;
  label: string;
  api_key_masked: string;
  is_active: boolean;
  last_validated_at: string | null;
  created_at: string;
}
