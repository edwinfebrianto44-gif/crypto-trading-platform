"""
Unit tests for the Circuit Breaker pattern.
"""

import time
from app.engine.circuit_breaker import CircuitBreaker, CircuitState


def test_initial_state():
    cb = CircuitBreaker(failure_threshold=3, reset_timeout=1.0)
    assert cb.state == CircuitState.CLOSED
    assert cb.can_execute() is True


def test_trip_circuit():
    cb = CircuitBreaker(failure_threshold=3, reset_timeout=1.0)

    cb.record_failure()
    assert cb.state == CircuitState.CLOSED
    assert cb.can_execute() is True

    cb.record_failure()
    assert cb.state == CircuitState.CLOSED

    cb.record_failure()
    assert cb.state == CircuitState.OPEN
    assert cb.can_execute() is False


def test_half_open_recovery():
    cb = CircuitBreaker(failure_threshold=2, reset_timeout=0.1)

    cb.record_failure()
    cb.record_failure()
    assert cb.state == CircuitState.OPEN

    # Wait for timeout
    time.sleep(0.15)
    assert cb.state == CircuitState.HALF_OPEN
    assert cb.can_execute() is True

    # Test success recovers circuit back to CLOSED
    cb.record_success()
    assert cb.state == CircuitState.CLOSED
    assert cb.can_execute() is True
