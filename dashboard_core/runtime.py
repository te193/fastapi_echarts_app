"""Keep local secrets and mutable data outside the immutable application package."""
import os
from pathlib import Path
import re


def state_root(code: Path) -> Path:
    return Path(os.environ.get("DASHBOARD_STATE_ROOT") or code)


def log_dir(code: Path) -> Path:
    return state_root(code) / "logs"


def db_ini(code: Path) -> Path:
    return state_root(code) / "config" / "database.ini"


def version() -> str:
    value = os.environ.get("DASHBOARD_RELEASE_ID", "")
    return value if re.fullmatch("[a-f0-9]{20}", value) else "dev"
