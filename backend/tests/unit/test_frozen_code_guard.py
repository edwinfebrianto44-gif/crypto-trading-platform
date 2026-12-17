"""Guard for the 30-day paper trading run (docs/paper-trading/PREREGISTRATION.md §2).

The paper service refuses to decide or fill when the SHA-256 over the 11 frozen modules differs from the
value stored at ``paper-freeze``. This test pins the preregistered value, so an edit to any of those files
fails here instead of stopping the running service. A deliberate change needs
``python -m app.cli paper-accept-code`` (reason and approver, docs/paper-trading/OPERATIONS.md §2) and the
new value recorded here and in PREREGISTRATION §2.
"""

from __future__ import annotations

from app.paper.config import FROZEN_MODULES, RunConfig, code_hash

PREREGISTERED_CODE_SHA256 = "d5fac44737df579b96b02206afe49a1dffad34788e6add8bb5e5d7736caf3834"

ELEVEN_FROZEN_MODULES = (
    "app.paper.config",
    "app.paper.accounts",
    "app.paper.prices",
    "app.paper.features",
    "app.paper.strategy",
    "app.paper.engine",
    "app.ta.indicators",
    "app.ta.structure",
    "app.ta.patterns",
    "app.ta.bars",
    "app.ta.paper",
)


def test_frozen_code_hash_matches_the_preregistration() -> None:
    assert code_hash() == PREREGISTERED_CODE_SHA256


def test_run_config_freezes_exactly_the_eleven_modules() -> None:
    assert RunConfig().frozen_modules == FROZEN_MODULES
    assert FROZEN_MODULES == ELEVEN_FROZEN_MODULES
    assert len(FROZEN_MODULES) == 11
