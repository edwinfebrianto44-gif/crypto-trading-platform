"""
Unit tests for the Order State Machine.
"""

import pytest

from app.engine.state_machine import (
    InvalidTransitionError,
    is_terminal_state,
    validate_transition,
)


def test_valid_transitions():
    assert validate_transition("PENDING", "QUEUED") is True
    assert validate_transition("PENDING", "REJECTED") is True
    assert validate_transition("QUEUED", "PROCESSING") is True
    assert validate_transition("PROCESSING", "SUBMITTED") is True
    assert validate_transition("PROCESSING", "FAILED") is True
    assert validate_transition("PROCESSING", "RETRYING") is True
    assert validate_transition("SUBMITTED", "FILLED") is True
    assert validate_transition("SUBMITTED", "PARTIALLY_FILLED") is True
    assert validate_transition("SUBMITTED", "CANCELLED") is True
    assert validate_transition("RETRYING", "PROCESSING") is True


def test_invalid_transitions():
    with pytest.raises(InvalidTransitionError):
        validate_transition("PENDING", "FILLED")

    with pytest.raises(InvalidTransitionError):
        validate_transition("QUEUED", "FILLED")

    with pytest.raises(InvalidTransitionError):
        validate_transition("FILLED", "PENDING")

    with pytest.raises(InvalidTransitionError):
        validate_transition("CANCELLED", "PROCESSING")


def test_terminal_states():
    assert is_terminal_state("FILLED") is True
    assert is_terminal_state("CANCELLED") is True
    assert is_terminal_state("REJECTED") is True
    assert is_terminal_state("FAILED") is True
    assert is_terminal_state("PROCESSING") is False
    assert is_terminal_state("QUEUED") is False
