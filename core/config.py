"""Load `.env` from the repo root into os.environ (existing env vars win). No dependency."""
import os
from pathlib import Path

_ENV = Path(__file__).resolve().parents[1] / ".env"


def load_env(path: Path = _ENV) -> None:
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, val = line.partition("=")
        key = key.strip().removeprefix("export ").strip()
        os.environ.setdefault(key, val.strip().strip('"').strip("'"))


def sec_user_agent() -> str:
    load_env()
    ua = os.environ.get("SEC_USER_AGENT", "")
    if "@" not in ua:
        raise SystemExit('SEC_USER_AGENT missing: add SEC_USER_AGENT="Name you@example.com" to .env')
    return ua
