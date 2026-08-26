# Development Guide

## Prerequisites

- Docker & Docker Compose
- Node.js 20+
- Python 3.12+
- Git

## Quick Start (Docker)

```bash
# Clone and setup
cp .env.example .env
docker-compose up -d

# Run database migrations
docker-compose exec backend alembic upgrade head

# Access
# Frontend: http://localhost:3000
# Backend API: http://localhost:8000/api/v1
# API Docs: http://localhost:8000/docs
```

## Local Development

### Backend

```bash
cd backend
python -m venv venv
venv\Scripts\activate  # Windows
pip install -r requirements.txt
pip install -r requirements-dev.txt

# Start server
uvicorn app.main:app --reload --port 8000

# Run migrations
alembic upgrade head

# Create new migration
alembic revision --autogenerate -m "description"
```

### Frontend

```bash
cd frontend
npm install
npm run dev
```

### Workers

```bash
cd backend
celery -A app.core.celery_app worker --loglevel=info -Q high_priority,default,low_priority,sync,notifications
```

## Code Quality

### Backend

```bash
# Lint
ruff check app/

# Format
ruff format app/

# Type check
mypy app/

# Tests
pytest --cov=app tests/
```

### Frontend

```bash
npm run lint
npm run build
```

## Environment Variables

See `.env.example` for all available configuration options.

### Required for development:
- `DATABASE_URL` — PostgreSQL connection
- `REDIS_URL` — Redis connection
- `JWT_SECRET_KEY` — JWT signing key
- `ENCRYPTION_KEY` — Fernet key for API secret encryption

### Generate Fernet key:
```python
from cryptography.fernet import Fernet
print(Fernet.generate_key().decode())
```
