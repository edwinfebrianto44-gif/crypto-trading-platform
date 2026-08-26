# Production Deployment & DevOps Guide

## Architecture Topology

The production setup runs containerized across 6 Docker services orchestrated by Docker Compose or Kubernetes:
- **Nginx Reverse Proxy**: SSL termination & HTTP request routing
- **Next.js Frontend**: Server-side rendered React application
- **FastAPI Backend**: Asynchronous REST API service
- **Celery Worker**: Distributed background processing for orders and signals
- **PostgreSQL 16**: Relational storage
- **Redis 7**: Celery broker & Rate limiting cache

---

## 1. Prerequisites on Linux VPS (Ubuntu 22.04 LTS)

```bash
# Update system
sudo apt update && sudo apt upgrade -y

# Install Docker & Docker Compose plugin
sudo apt install -y docker.io docker-compose-v2
sudo systemctl enable --now docker
```

---

## 2. Environment Configuration

Clone the repository and configure `.env`:

```bash
cp .env.example .env
```

Ensure the following production secrets are set:
- `APP_ENV=production`
- `DEBUG=false`
- `JWT_SECRET_KEY`: Generate a 64-character random string (`openssl rand -hex 32`)
- `ENCRYPTION_KEY`: Generate a Fernet key (`python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`)
- `POSTGRES_PASSWORD`: Strong password

---

## 3. Deploying with Docker Compose

```bash
# Build and start all services
docker compose -f docker-compose.yml up -d --build

# Run database migrations
docker compose exec backend alembic upgrade head

# Check running services
docker compose ps
```

---

## 4. SSL Certificates with Let's Encrypt / Certbot

Install Certbot for HTTPS termination:

```bash
sudo apt install -y certbot python3-certbot-nginx
sudo certbot --nginx -d yourdomain.com -d api.yourdomain.com
```

---

## 5. Monitoring & Maintenance

### Worker Health & Logs
```bash
# View live worker logs
docker compose logs -f worker

# View live backend API logs
docker compose logs -f backend
```

### Database Backup
```bash
# Automated daily dump
docker compose exec postgres pg_dump -U crypto_user crypto_trading > backup_$(date +%F).sql
```
