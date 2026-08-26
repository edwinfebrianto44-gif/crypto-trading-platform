# REST API Specification Reference

## Base URL
- Development: `http://localhost:8000/api/v1`
- Production Proxy: `https://yourdomain.com/api/v1`

---

## Authentication Endpoints

### 1. Register User
`POST /auth/register`

```json
// Request Payload
{
  "username": "trader_pro",
  "email": "user@example.com",
  "password": "SecurePassword123!",
  "confirm_password": "SecurePassword123!"
}

// Response (201 Created)
{
  "success": true,
  "data": {
    "id": "7b0a88df-2b49-43c2-84fc-ea5768cfca50",
    "email": "user@example.com",
    "username": "trader_pro",
    "role": "USER",
    "is_active": true
  },
  "message": "Registration successful"
}
```

### 2. Login
`POST /auth/login`

```json
// Request Payload
{
  "email": "user@example.com",
  "password": "SecurePassword123!"
}

// Response (200 OK)
{
  "success": true,
  "data": {
    "access_token": "eyJhbGciOi...",
    "refresh_token": "eyJhbGciOi...",
    "token_type": "bearer",
    "expires_in": 900
  }
}
```

---

## Webhook Endpoint

### TradingView Alert
`POST /webhooks/tradingview`

```json
// Request Payload
{
  "strategy_id": "7b0a88df-2b49-43c2-84fc-ea5768cfca50",
  "symbol": "BTCUSDT",
  "action": "BUY",
  "price": 65420.50,
  "timestamp": 1718000000,
  "secret": "whsec_3f8a...",
  "signal_id": "tv_alert_991823"
}

// Response (200 OK)
{
  "status": "accepted",
  "signal_id": "tv_alert_991823",
  "message": "Signal accepted and enqueued for execution"
}
```

---

## Strategy Endpoints

- `GET /strategies` — List user strategies
- `POST /strategies` — Create new strategy with rules
- `GET /strategies/{id}` — Get strategy detail
- `PATCH /strategies/{id}` — Partial update (DRAFT/PAUSED only)
- `DELETE /strategies/{id}` — Soft delete strategy
- `POST /strategies/{id}/activate` — Activate strategy
- `POST /strategies/{id}/pause` — Pause active strategy

---

## Risk & Position Sizing Endpoints

- `POST /risk/preview` — Calculate liquidation price, margin, and multi-level TP targets
- `POST /risk/position-size` — Compute order quantity based on Fixed, Percentage, or Risk-based models

---

## Exchange Credentials Endpoints

- `GET /exchange-credentials` — List credentials (masked keys)
- `POST /exchange-credentials` — Add encrypted Binance API credentials
- `POST /exchange-credentials/{id}/validate` — Test CCXT connection to exchange
- `DELETE /exchange-credentials/{id}` — Delete credential
