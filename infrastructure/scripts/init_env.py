"""Create a local .env from .env.example with freshly generated secrets.

Usage (from the repository root):  python infrastructure/scripts/init_env.py

Refuses to overwrite an existing .env so real secrets are never replaced by accident.
"""

from __future__ import annotations

import secrets
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SECRET_KEYS = frozenset(
    {"POSTGRES_SUPERUSER_PASSWORD", "DB_OWNER_PASSWORD", "DB_APP_PASSWORD", "REDIS_PASSWORD"}
)


def main() -> int:
    env_path = ROOT / ".env"
    example_path = ROOT / ".env.example"
    if env_path.exists():
        print(f"{env_path} already exists; not overwriting it.", file=sys.stderr)
        return 1

    lines: list[str] = []
    for line in example_path.read_text(encoding="utf-8").splitlines():
        key, separator, value = line.partition("=")
        if separator and key.strip() in SECRET_KEYS and not value.strip():
            line = f"{key.strip()}={secrets.token_urlsafe(32)}"
        lines.append(line)

    # LF endings on every OS: the file is also read inside Linux containers.
    env_path.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    print(f"Created {env_path} with generated secrets.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
