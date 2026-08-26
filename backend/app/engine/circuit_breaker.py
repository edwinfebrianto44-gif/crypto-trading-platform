"""
Circuit Breaker — prevents cascading failures when exchange API is unhealthy.

States: CLOSED → OPEN → HALF_OPEN → CLOSED
"""

import time
from enum import Enum

from app.core.logging import get_logger

logger = get_logger("circuit_breaker")


class CircuitState(str, Enum):
    CLOSED = "CLOSED"
    OPEN = "OPEN"
    HALF_OPEN = "HALF_OPEN"


class CircuitBreaker:
    """
    Circuit breaker for exchange API calls.

    - CLOSED: Normal operation, requests pass through
    - OPEN: Too many failures, requests are immediately rejected
    - HALF_OPEN: After timeout, allow one test request
    """

    def __init__(
        self,
        failure_threshold: int = 5,
        reset_timeout: float = 60.0,
        half_open_max_requests: int = 1,
    ):
        self.failure_threshold = failure_threshold
        self.reset_timeout = reset_timeout
        self.half_open_max_requests = half_open_max_requests

        self._state = CircuitState.CLOSED
        self._failure_count = 0
        self._last_failure_time: float = 0.0
        self._half_open_requests = 0

    @property
    def state(self) -> CircuitState:
        """Get current circuit state, auto-transitioning OPEN → HALF_OPEN after timeout."""
        if self._state == CircuitState.OPEN:
            if time.time() - self._last_failure_time >= self.reset_timeout:
                logger.info("Circuit breaker transitioning to HALF_OPEN")
                self._state = CircuitState.HALF_OPEN
                self._half_open_requests = 0
        return self._state

    def can_execute(self) -> bool:
        """Check if a request can be executed."""
        current_state = self.state

        if current_state == CircuitState.CLOSED:
            return True
        elif current_state == CircuitState.HALF_OPEN:
            return self._half_open_requests < self.half_open_max_requests
        else:
            return False

    def record_success(self) -> None:
        """Record a successful request."""
        if self._state == CircuitState.HALF_OPEN:
            logger.info("Circuit breaker closing after successful test request")
            self._state = CircuitState.CLOSED
            self._failure_count = 0
            self._half_open_requests = 0
        elif self._state == CircuitState.CLOSED:
            self._failure_count = 0

    def record_failure(self) -> None:
        """Record a failed request."""
        self._failure_count += 1
        self._last_failure_time = time.time()

        if self._state == CircuitState.HALF_OPEN:
            logger.warning("Circuit breaker re-opening after failed test request")
            self._state = CircuitState.OPEN
            self._half_open_requests = 0
        elif self._failure_count >= self.failure_threshold:
            logger.warning(
                "Circuit breaker opening",
                failure_count=self._failure_count,
                threshold=self.failure_threshold,
            )
            self._state = CircuitState.OPEN

    def record_half_open_request(self) -> None:
        """Record a request made during HALF_OPEN state."""
        self._half_open_requests += 1
