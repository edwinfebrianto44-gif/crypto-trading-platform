# Database Architecture & Entity Relationship Documentation

## Overview

The Crypto Trading Platform uses **PostgreSQL 16** with strict relational integrity, UUID primary keys, and string-based representation for financial values to eliminate floating-point imprecision.

---

## Entity Relationship Diagram (ERD)

```mermaid
erDiagram
    users ||--o{ user_sessions : has
    users ||--o{ exchange_credentials : owns
    users ||--o{ strategies : creates
    users ||--o{ orders : places
    users ||--o{ positions : holds
    users ||--o{ trades : executes
    users ||--o{ risk_settings : configures
    users ||--o{ paper_accounts : owns
    users ||--o{ audit_logs : generates
    users ||--o{ subscriptions : subscribes

    strategies ||--o{ strategy_rules : contains
    strategies ||--o{ webhook_events : receives
    strategies ||--o{ trading_signals : generates
    strategies ||--o{ orders : triggers
    strategies ||--o{ positions : tracks
    exchange_credentials ||--o{ strategies : authorizes

    webhook_events ||--|| trading_signals : produces
    trading_signals ||--o{ orders : spawns
    orders ||--o{ order_executions : attempts
    orders ||--o{ trades : fills
    positions ||--o{ trades : aggregates
    subscriptions ||--o{ payments : bills
```

---

## Table Schema Reference

### 1. `users`
Core user identity and authentication credentials.

| Column | Type | Constraints | Description |
|---|---|---|---|
| `id` | UUID | PK | Unique user ID |
| `email` | VARCHAR(255) | UNIQUE, NOT NULL | Login email (indexed) |
| `username` | VARCHAR(100) | UNIQUE, NOT NULL | Public username |
| `password_hash` | VARCHAR(255) | NOT NULL | Argon2id password hash |
| `role` | VARCHAR(20) | DEFAULT 'USER' | USER / ADMIN |
| `is_active` | BOOLEAN | DEFAULT true | Account status flag |
| `is_verified` | BOOLEAN | DEFAULT false | Email verification flag |
| `is_2fa_enabled` | BOOLEAN | DEFAULT false | 2FA status flag |
| `email_verified_at` | TIMESTAMPTZ | NULL | Timestamp of email verification |
| `created_at` | TIMESTAMPTZ | NOT NULL | Record creation timestamp |
| `updated_at` | TIMESTAMPTZ | NOT NULL | Record last update timestamp |
| `deleted_at` | TIMESTAMPTZ | NULL | Soft delete timestamp |

---

### 2. `exchange_credentials`
Secure storage for user exchange API keys.

| Column | Type | Constraints | Description |
|---|---|---|---|
| `id` | UUID | PK | Unique credential ID |
| `user_id` | UUID | FK users(id) ON DELETE CASCADE | Owner user ID |
| `exchange` | VARCHAR(50) | DEFAULT 'BINANCE' | Target exchange name |
| `label` | VARCHAR(100) | NOT NULL | User account label |
| `api_key_encrypted` | VARCHAR(500) | NOT NULL | Fernet-encrypted API key |
| `api_secret_encrypted` | VARCHAR(500) | NOT NULL | Fernet-encrypted API secret |
| `is_active` | BOOLEAN | DEFAULT true | Credential active state |
| `last_validated_at` | TIMESTAMPTZ | NULL | Last successful connection check |

---

### 3. `strategies`
Trading bot strategy configuration and webhook bindings.

| Column | Type | Constraints | Description |
|---|---|---|---|
| `id` | UUID | PK | Strategy UUID |
| `user_id` | UUID | FK users(id) | Strategy owner |
| `credential_id` | UUID | FK exchange_credentials(id) | Associated API credentials |
| `name` | VARCHAR(200) | NOT NULL | Strategy display name |
| `exchange` | VARCHAR(50) | DEFAULT 'BINANCE' | Exchange |
| `market_type` | VARCHAR(20) | NOT NULL | SPOT / FUTURES |
| `symbol` | VARCHAR(30) | NOT NULL | e.g. BTCUSDT (indexed) |
| `leverage` | INTEGER | DEFAULT 1 | Futures leverage (1-125) |
| `margin_type` | VARCHAR(20) | NULL | ISOLATED / CROSS |
| `order_type` | VARCHAR(20) | DEFAULT 'MARKET' | MARKET / LIMIT |
| `position_side` | VARCHAR(10) | DEFAULT 'LONG' | LONG / SHORT |
| `trading_mode` | VARCHAR(10) | DEFAULT 'PAPER' | PAPER / REAL |
| `status` | VARCHAR(20) | DEFAULT 'DRAFT' | DRAFT / ACTIVE / PAUSED / ARCHIVED |
| `webhook_secret` | VARCHAR(100) | UNIQUE, NOT NULL | Secret token for TradingView |

---

### 4. `orders` & `order_executions`
Order lifecycle tracking and execution attempt audit trail.

| Status | Next Allowed Statuses |
|---|---|
| `PENDING` | `QUEUED`, `REJECTED` |
| `QUEUED` | `PROCESSING` |
| `PROCESSING` | `SUBMITTED`, `FAILED`, `RETRYING` |
| `SUBMITTED` | `PARTIALLY_FILLED`, `FILLED`, `CANCELLED` |
| `RETRYING` | `PROCESSING`, `FAILED` |
| `FILLED`, `CANCELLED`, `REJECTED`, `FAILED` | *None (Terminal states)* |

---

## Migration Operations

Run migrations using Alembic:
```bash
# Upgrade to latest
alembic upgrade head

# Rollback one migration
alembic downgrade -1
```
