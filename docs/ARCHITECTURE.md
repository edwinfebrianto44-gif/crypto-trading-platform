# Architecture Overview

## System Architecture

The Crypto Trading Platform follows a **layered monorepo architecture** with clear separation between frontend, backend, workers, and infrastructure.

```
┌──────────────────────────────────────────────────────┐
│                     Client Layer                      │
│              Next.js 15 (TypeScript + React)          │
└──────────────────┬───────────────────────────────────┘
                   │ HTTPS
┌──────────────────▼───────────────────────────────────┐
│                   Reverse Proxy                       │
│                     Nginx                             │
└──────┬──────────────────────────────────────┬────────┘
       │ /api/*                               │ /*
┌──────▼──────────────┐             ┌─────────▼────────┐
│   FastAPI Backend    │             │   Next.js SSR     │
│   (REST API)         │             │   (Frontend)      │
└──────┬──────────────┘             └──────────────────┘
       │
  ┌────┴────────────┐
  │                 │
┌─▼──────┐   ┌─────▼────┐
│ Redis   │   │PostgreSQL│
│(Queue)  │   │  (Data)  │
└─┬──────┘   └──────────┘
  │
┌─▼──────────────────┐
│  Celery Workers     │
│  ├── Order Exec     │
│  ├── Signal Proc    │
│  ├── Status Sync    │
│  └── Perf Calc      │
└──────┬─────────────┘
       │
┌──────▼─────────────┐
│  Binance API        │
│  (Spot + Futures)   │
└────────────────────┘
```

## Backend Layers

1. **API Layer** — HTTP handling, authentication, request validation
2. **Service Layer** — Business logic orchestration
3. **Repository Layer** — Database access (SQLAlchemy)
4. **Integration Layer** — External APIs (Binance via CCXT)
5. **Engine Layer** — Core engines (Order, Risk, State Machine, Circuit Breaker)
6. **Domain Layer** — Models, schemas, enums

## Design Patterns

- **Repository Pattern** — Data access abstraction
- **Adapter Pattern** — Exchange API abstraction
- **State Machine** — Order lifecycle management
- **Circuit Breaker** — Exchange API resilience
- **Dependency Injection** — FastAPI Depends system
- **Factory Pattern** — Exchange instance creation

## Security Architecture

- JWT access tokens (15 min) + refresh token rotation (7 days)
- Argon2id password hashing
- Fernet encryption for API secrets
- Rate limiting (Redis-based)
- CORS whitelist
- Security headers (Nginx)
- Structured audit logging (sensitive data auto-filtered)
