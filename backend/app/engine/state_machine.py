"""
Order State Machine — validates all order status transitions.

Invalid transitions are rejected to maintain order lifecycle integrity.
"""

from app.core.logging import get_logger

logger = get_logger("state_machine")

# Valid state transitions
VALID_TRANSITIONS: dict[str, set[str]] = {
    "PENDING": {"QUEUED", "REJECTED"},
    "QUEUED": {"PROCESSING"},
    "PROCESSING": {"SUBMITTED", "FAILED", "RETRYING"},
    "SUBMITTED": {"PARTIALLY_FILLED", "FILLED", "CANCELLED"},
    "PARTIALLY_FILLED": {"FILLED", "CANCELLED"},
    "RETRYING": {"PROCESSING", "FAILED"},
    # Terminal states — no transitions allowed
    "FILLED": set(),
    "CANCELLED": set(),
    "REJECTED": set(),
    "FAILED": set(),
}

TERMINAL_STATES = {"FILLED", "CANCELLED", "REJECTED", "FAILED"}


class InvalidTransitionError(Exception):
    """Raised when an invalid state transition is attempted."""

    def __init__(self, current_state: str, target_state: str):
        self.current_state = current_state
        self.target_state = target_state
        super().__init__(
            f"Invalid order state transition: {current_state} → {target_state}"
        )


def validate_transition(current_state: str, target_state: str) -> bool:
    """
    Validate whether a state transition is allowed.

    Returns True if valid, raises InvalidTransitionError if not.
    """
    allowed = VALID_TRANSITIONS.get(current_state, set())

    if target_state not in allowed:
        logger.warning(
            "Invalid state transition attempted",
            current_state=current_state,
            target_state=target_state,
            allowed=list(allowed),
        )
        raise InvalidTransitionError(current_state, target_state)

    logger.info(
        "State transition",
        from_state=current_state,
        to_state=target_state,
    )
    return True


def is_terminal_state(state: str) -> bool:
    """Check if a state is terminal (no further transitions possible)."""
    return state in TERMINAL_STATES
