"""Create a local .env from .env.example with freshly generated secrets.

Usage (from the repository root):
    python infrastructure/scripts/init_env.py                 # create .env
    python infrastructure/scripts/init_env.py --add-missing   # add new secret keys to an existing .env

Never overwrites an existing value, so real secrets are not replaced by accident.
"""

from __future__ import annotations

import secrets
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SECRET_KEYS = frozenset(
    {
        "POSTGRES_SUPERUSER_PASSWORD",
        "DB_OWNER_PASSWORD",
        "DB_APP_PASSWORD",
        "REDIS_PASSWORD",
        "BACKUP_ENCRYPTION_PASSPHRASE",
    }
)
KEEP_ELSEWHERE = "BACKUP_ENCRYPTION_PASSPHRASE"


def _generated(key: str) -> str:
    return f"{key}={secrets.token_urlsafe(32)}"


def _remind(keys: list[str]) -> None:
    if KEEP_ELSEWHERE in keys:
        print(
            f"Store {KEEP_ELSEWHERE} in a password manager as well: without it the encrypted backup "
            "copies cannot be opened if this machine is lost."
        )


def create(env_path: Path, example_path: Path) -> int:
    lines: list[str] = []
    generated: list[str] = []
    for line in example_path.read_text(encoding="utf-8").splitlines():
        key, separator, value = line.partition("=")
        if separator and key.strip() in SECRET_KEYS and not value.strip():
            line = _generated(key.strip())
            generated.append(key.strip())
        lines.append(line)
    # LF endings on every OS: the file is also read inside Linux containers.
    env_path.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    print(f"Created {env_path} with generated secrets.")
    _remind(generated)
    return 0


def add_missing(env_path: Path, example_path: Path) -> int:
    text = env_path.read_text(encoding="utf-8")
    present = {
        line.partition("=")[0].strip()
        for line in text.splitlines()
        if "=" in line and not line.lstrip().startswith("#")
    }
    missing = [
        key
        for key in (line.partition("=")[0].strip() for line in example_path.read_text(encoding="utf-8").splitlines())
        if key in SECRET_KEYS and key not in present
    ]
    if not missing:
        print(f"{env_path} already has every secret key.")
        return 0
    separator = "" if not text or text.endswith("\n") else "\n"
    addition = "\n".join(_generated(key) for key in missing)
    env_path.write_text(text + separator + addition + "\n", encoding="utf-8", newline="\n")
    print(f"Added to {env_path}: {', '.join(missing)}")
    _remind(missing)
    return 0


def main(argv: list[str]) -> int:
    env_path = ROOT / ".env"
    example_path = ROOT / ".env.example"
    if argv == ["--add-missing"]:
        if not env_path.exists():
            print(f"{env_path} does not exist; run without --add-missing first.", file=sys.stderr)
            return 1
        return add_missing(env_path, example_path)
    if argv:
        print(__doc__, file=sys.stderr)
        return 2
    if env_path.exists():
        print(f"{env_path} already exists; not overwriting it (use --add-missing).", file=sys.stderr)
        return 1
    return create(env_path, example_path)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
