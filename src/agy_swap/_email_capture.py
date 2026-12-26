"""Read Antigravity's documented status-line email during one login session.

agy supplies the status-line JSON on stdin. The helper runs with isolated
Python and writes only the email into a private directory owned by the
login command.
"""

import json
import os
import re
import sys
from pathlib import Path
from tempfile import NamedTemporaryFile


_CAPTURE_PATH = "AGYSWAP_EMAIL_CAPTURE"
_MAX_EMAIL_LENGTH = 320


def normalize_email(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    email = value.strip().lower()
    if (len(email) <= _MAX_EMAIL_LENGTH and email.isprintable()
            and re.fullmatch(r"[^\s@]+@[^\s@]+", email)):
        return email
    return None


def session_settings(path: Path, env: dict[str, str]) -> str:
    env.update({
        _CAPTURE_PATH: str(path),
        "AGYSWAP_EMAIL_PYTHON": sys.executable,
        "AGYSWAP_EMAIL_HOOK": str(Path(__file__).absolute()),
    })
    if os.name == "nt":
        command = 'if defined AGYSWAP_EMAIL_CAPTURE "%AGYSWAP_EMAIL_PYTHON%" -I "%AGYSWAP_EMAIL_HOOK%"'
    else:
        command = 'exec "$AGYSWAP_EMAIL_PYTHON" -I "$AGYSWAP_EMAIL_HOOK"'
    return json.dumps({"statusLine": {
        "type": "command",
        "command": command,
        "enabled": True,
        "stack_with_default": True,
    }})


def read_email(path: Path) -> str | None:
    try:
        with path.open(encoding="utf-8") as capture:
            return normalize_email(capture.read(_MAX_EMAIL_LENGTH + 1))
    except (OSError, UnicodeError):
        return None


def _capture() -> None:
    destination = os.environ.get(_CAPTURE_PATH)
    if not destination:
        return
    try:
        data = json.load(sys.stdin.buffer)
        email = normalize_email(data.get("email")) if isinstance(data, dict) else None
        if email is None:
            return
        path = Path(destination)
        with NamedTemporaryFile(dir=path.parent, mode="w", encoding="utf-8", delete=False) as pending:
            pending.write(email)
        Path(pending.name).replace(path)
    except (ValueError, OSError):
        return


if __name__ == "__main__":
    _capture()
