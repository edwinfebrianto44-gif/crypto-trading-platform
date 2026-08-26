# Webhook Integration Guide

## Overview

The platform receives trading signals from TradingView via webhooks. Each webhook is validated, deduplicated, and enqueued for asynchronous processing.

## Webhook URL

```
POST /api/v1/webhooks/tradingview
```

## TradingView Alert Setup

1. Create a strategy in the platform → get the `webhook_secret`
2. In TradingView, create an alert on your indicator/strategy
3. Set the webhook URL to your platform's webhook endpoint
4. Set the alert message to the JSON payload below

## Payload Format

```json
{
  "strategy_id": "your-strategy-uuid",
  "symbol": "BTCUSDT",
  "action": "BUY",
  "price": 65000.50,
  "timestamp": 1234567890,
  "secret": "your-webhook-secret",
  "signal_id": "unique-signal-id-123"
}
```

### Fields

| Field | Type | Required | Description |
|---|---|---|---|
| `strategy_id` | UUID string | Yes | The strategy to trigger |
| `symbol` | string | Yes | Trading pair (e.g., BTCUSDT) |
| `action` | string | Yes | BUY, SELL, or CLOSE |
| `price` | float | Yes | Signal price (must be > 0) |
| `timestamp` | integer | Yes | Unix timestamp of signal |
| `secret` | string | Yes | Webhook secret for validation |
| `signal_id` | string | Yes | Unique ID for idempotency |

## Validation Steps

1. **Payload Schema** — Pydantic validates field types and constraints
2. **Idempotency** — `signal_id` checked for duplicates
3. **Timestamp** — Must be within ±5 minutes of server time
4. **Strategy Lookup** — Strategy must exist and not be deleted
5. **Secret Validation** — Must match strategy's webhook_secret
6. **Status Check** — Strategy must be ACTIVE

## Idempotency

The `signal_id` field prevents duplicate order execution:
- If TradingView sends the same webhook twice, only the first is processed
- The second request returns `200 OK` with `status: "duplicate"`
- This is critical for preventing double orders

## Response Format

### Accepted
```json
{
  "status": "accepted",
  "signal_id": "unique-signal-id-123",
  "message": "Signal accepted for processing"
}
```

### Duplicate
```json
{
  "status": "duplicate",
  "signal_id": "unique-signal-id-123",
  "message": "Signal already processed"
}
```

### Rejected
```json
{
  "status": "rejected",
  "signal_id": "unique-signal-id-123",
  "message": "Invalid webhook secret"
}
```

## Processing Flow

```
TradingView → Webhook Endpoint → Validate → Save Event → Enqueue → Return 200
                                                            ↓
                                                     Celery Worker
                                                            ↓
                                                   Risk Validation
                                                            ↓
                                                    Order Execution
                                                            ↓
                                                     Binance API
```

The webhook endpoint NEVER executes orders synchronously. It always returns immediately after enqueuing the signal.
