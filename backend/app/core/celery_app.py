"""
Crypto Trading Platform — Celery Application

Celery configuration for background task processing.
Queues are partitioned by priority for optimal task scheduling.
"""

from celery import Celery

from app.core.config import get_settings

settings = get_settings()

celery_app = Celery(
    "crypto_trading",
    broker=settings.celery_broker,
    backend=settings.celery_backend,
)

# Celery configuration
celery_app.conf.update(
    # Serialization
    task_serializer="json",
    accept_content=["json"],
    result_serializer="json",

    # Timezone
    timezone="UTC",
    enable_utc=True,

    # Task execution
    task_track_started=True,
    task_acks_late=True,
    worker_prefetch_multiplier=1,

    # Retry policy
    task_default_retry_delay=5,
    task_max_retries=4,

    # Result expiration (24 hours)
    result_expires=86400,

    # Visibility timeout (prevent duplicate execution)
    broker_transport_options={
        "visibility_timeout": 3600,
    },

    # Queue routing
    task_routes={
        "app.workers.order_tasks.*": {"queue": "high_priority"},
        "app.workers.signal_tasks.*": {"queue": "default"},
        "app.workers.sync_tasks.*": {"queue": "sync"},
        "app.workers.performance_tasks.*": {"queue": "low_priority"},
        "app.workers.notification_tasks.*": {"queue": "notifications"},
    },

    # Queue definitions
    task_queues={
        "high_priority": {
            "exchange": "high_priority",
            "routing_key": "high_priority",
        },
        "default": {
            "exchange": "default",
            "routing_key": "default",
        },
        "sync": {
            "exchange": "sync",
            "routing_key": "sync",
        },
        "low_priority": {
            "exchange": "low_priority",
            "routing_key": "low_priority",
        },
        "notifications": {
            "exchange": "notifications",
            "routing_key": "notifications",
        },
    },
)

# Auto-discover tasks in worker modules
celery_app.autodiscover_tasks([
    "app.workers",
])
