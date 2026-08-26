# Security Guide

## Authentication

### JWT Tokens
- **Access Token**: 15 minute expiry, signed with HS256
- **Refresh Token**: 7 day expiry, rotated on each refresh
- Refresh tokens are hashed (SHA-256) before database storage
- Token rotation prevents replay of old refresh tokens

### Password Hashing
- Algorithm: **Argon2id**
- Memory cost: 64 MB
- Parallelism: 2 threads
- Iterations: 4 rounds

## Encryption

### API Secret Storage
- Exchange API secrets encrypted with **Fernet** (AES-128-CBC + HMAC)
- Encryption key loaded from `ENCRYPTION_KEY` environment variable
- Secrets are decrypted only at the moment of exchange API communication
- API keys in responses show only last 4 characters: `************abcd`

### What is NEVER stored in plaintext
- User passwords (Argon2id hash only)
- Exchange API secrets (Fernet encrypted)
- Refresh tokens (SHA-256 hash only)

## Logging Security

### Auto-filtered fields
The structured logging system automatically redacts:
- `password`
- `api_secret`
- `api_key_encrypted` / `api_secret_encrypted`
- `access_token` / `refresh_token`
- `encryption_key` / `jwt_secret_key`
- `authorization`

These fields are replaced with `[REDACTED]` in all log output.

## Rate Limiting

| Endpoint Type | Limit | Window |
|---|---|---|
| Auth endpoints | 5 requests | 1 minute |
| Webhook endpoint | 30 requests | 1 minute |
| General API | 60 requests | 1 minute |
| Exchange credentials | 10 requests | 1 minute |

## Headers (Nginx)

```
X-Frame-Options: SAMEORIGIN
X-Content-Type-Options: nosniff
X-XSS-Protection: 1; mode=block
Referrer-Policy: strict-origin-when-cross-origin
```

## CORS

- Whitelist-based origins (from `CORS_ORIGINS` env var)
- Credentials allowed
- No wildcard origins in production

## OWASP Compliance

- Input validation via Pydantic schemas
- Parameterized queries via SQLAlchemy (no SQL injection)
- No internal errors exposed to clients
- Audit logging for all sensitive operations
- Environment-based secret management
