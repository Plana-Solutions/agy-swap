"""Antigravity CLI profiles: one directory and one Google sign-in per account.

Section 6 of https://antigravity.google/terms permits calling the unmodified
CLI through supported interfaces and keeps credential use inside the runtime.
``agyswap`` delegates authentication and quota requests to ``agy``:

- sign in and work: ``agy --app_data_dir=<profile>``, interactive;
- quota: ``agy --app_data_dir=<profile> usage --json``.

The user selects the profile. Quota readings are display data only.

``agy`` behaviour relied on (measured with agy 1.5.22 on Linux)
---------------------------------------------------------------
- ``--app_data_dir=<dir>`` moves agy's whole data directory. ``<dir>`` must be
  relative ("must not be absolute" otherwise) and resolves under
  ``~/.gemini``; the default is ``antigravity-cli``. ``GEMINI_HOME`` does not
  move it.
- With ``AGY_CLI_FORCE_FILE_TOKEN_STORAGE=1``, a signed-out quota check
  looks for ``<dir>/antigravity-oauth-token`` (seen with strace). agy also
  accesses shared settings under ``~/.gemini/config`` and the OS config folder.
- ``agy usage`` was added in 1.5.22 ("check account quota from the command
  line without starting a conversation", agy changelog). It is a subcommand,
  not a prompt, so it cannot fall through to a billed model turn the way
  ``agy -p /usage`` did before 1.1.11.
- Signed out, ``agy usage`` exits 1 and prints "Please sign in to view
  account usage" on stderr.
- ``AGY_CLI_DISABLE_AUTO_UPDATE=true`` stops a quota check from updating agy.

The 1.5.22 changelog says ``agy usage --json`` uses the same format as
``-p /usage --output-format json``. The quota fields used by the parser
appear as JSON tags in the 1.5.22 binary.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from claude_swap.fsutil import atomic_write_text, read_text_with_retry
from claude_swap.locking import FileLock

MIN_AGY_VERSION = (1, 5, 22)
USAGE_TIMEOUT_SECONDS = 45
# A reading younger than this is shown without running agy again, so a list
# repeated in a loop does not turn into one quota request per account per run.
USAGE_CACHE_SECONDS = 60

PROFILE_NAME_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,31}")
_PROFILES_SUBDIR = "agy-swap/profiles"
_SIGNED_OUT_MARKERS = ("please sign in", "not signed in", "not logged in")
# agy 1.5.22 supports API key and Application Default Credentials sign-ins.
_ALTERNATE_AUTH_ENV = ("GEMINI_API_KEY", "GOOGLE_API_KEY", "AGY_ADC_AUTH")
_MIN_VALID_RESET = datetime(2000, 1, 1, tzinfo=timezone.utc)


class AgySwapError(Exception):
    """A user-facing failure: bad name, missing profile, agy not found."""


def gemini_dir() -> Path:
    return Path.home() / ".gemini"


def root_dir() -> Path:
    return gemini_dir() / "agy-swap"


def profiles_dir() -> Path:
    return gemini_dir() / _PROFILES_SUBDIR


def state_path() -> Path:
    return root_dir() / "state.json"


def validate_name(name: str) -> str:
    if not PROFILE_NAME_RE.fullmatch(name):
        raise AgySwapError(
            f"invalid profile name {name!r}: use 1-32 lowercase letters, digits,"
            " '-' or '_', starting with a letter or digit"
        )
    return name


def profile_path(name: str) -> Path:
    return profiles_dir() / validate_name(name)


def app_data_arg(name: str) -> str:
    """The ``--app_data_dir`` value for a profile, relative to ``~/.gemini``."""
    return f"{_PROFILES_SUBDIR}/{validate_name(name)}"


def list_profiles() -> list[str]:
    base = profiles_dir()
    if not base.is_dir():
        return []
    return sorted(
        p.name for p in base.iterdir() if p.is_dir() and PROFILE_NAME_RE.fullmatch(p.name)
    )


def require_profile(name: str) -> Path:
    path = profile_path(name)
    if not path.is_dir():
        raise AgySwapError(f"no profile named {name!r}; create it with: agyswap login {name}")
    return path


def find_agy() -> str:
    """The ``agy`` executable: ``$AGY_SWAP_AGY``, then ``PATH``, then the installer's default."""
    override = os.environ.get("AGY_SWAP_AGY")
    if override:
        found = shutil.which(override)
        if found is None:
            raise AgySwapError("AGY_SWAP_AGY does not point to an executable")
        return os.path.abspath(found)
    found = shutil.which("agy")
    if found:
        return os.path.abspath(found)
    default = Path.home() / ".local" / "bin" / ("agy.exe" if os.name == "nt" else "agy")
    found = shutil.which(str(default))
    if found:
        return found
    raise AgySwapError(
        "agy not found. Install the Antigravity CLI"
        " (https://antigravity.google/docs/cli/overview) or set AGY_SWAP_AGY."
    )


def profile_env(base: dict[str, str] | None = None, *, probe: bool = False) -> dict[str, str]:
    env = dict(os.environ if base is None else base)
    env["AGY_CLI_FORCE_FILE_TOKEN_STORAGE"] = "1"
    for key in _ALTERNATE_AUTH_ENV:
        env.pop(key, None)
    if probe:
        env["AGY_CLI_DISABLE_AUTO_UPDATE"] = "true"
    return env


def agy_argv(agy: str, name: str, args: list[str] | tuple[str, ...] = ()) -> list[str]:
    if any(arg.split("=", 1)[0].lstrip("-") == "app_data_dir"
           for arg in args if arg.startswith("-")):
        raise AgySwapError("select an agyswap profile with --profile")
    return [agy, f"--app_data_dir={app_data_arg(name)}", *args]


def parse_version(text: str) -> tuple[int, int, int] | None:
    match = re.search(r"(\d+)\.(\d+)\.(\d+)", text or "")
    return tuple(int(g) for g in match.groups()) if match else None  # type: ignore[return-value]


def agy_version(agy: str, runner=None) -> tuple[int, int, int] | None:
    runner = runner or subprocess.run
    try:
        done = runner(
            [agy, "--version"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
            stdin=subprocess.DEVNULL,
            env=profile_env(probe=True),
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return parse_version(done.stdout) if done.returncode == 0 else None


# --- usage ---------------------------------------------------------------


@dataclass
class UsageWindow:
    id: str
    label: str
    window: str | None
    remaining_percent: float | None
    resets_at: str | None
    remaining_amount: int | None = None


@dataclass
class UsageReading:
    """One ``agy usage`` run. ``status`` is ``ok``, ``signed_out`` or ``error``."""

    status: str
    checked_at: float
    windows: list[UsageWindow] = field(default_factory=list)
    message: str | None = None

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "UsageReading":
        windows = [UsageWindow(**w) for w in data.get("windows") or []]
        return cls(
            status=data["status"],
            checked_at=float(data["checked_at"]),
            windows=windows,
            message=data.get("message"),
        )


def _label_text(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


def _window_label(group: object, bucket: dict, window: str | None) -> str:
    span = {"5h": "5-hour", "weekly": "Weekly"}.get(window or "") or (
        _label_text(bucket.get("name")) or "Quota"
    )
    family = _label_text(group) or _label_text(bucket.get("id"))
    return f"{family} · {span}" if family else span


def _reset_iso(raw: object) -> str | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        when = datetime.fromisoformat(raw.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    if when < _MIN_VALID_RESET:
        return None
    return when.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def parse_usage(stdout: str) -> list[UsageWindow] | None:
    """Windows from ``agy usage --json`` stdout, or ``None`` if no usage envelope is found."""
    decoder = json.JSONDecoder()
    for match in re.finditer(r"^[ \t]*\{", stdout or "", re.MULTILINE):
        try:
            doc, _ = decoder.raw_decode(stdout, match.end() - 1)
        except ValueError:
            continue
        if not isinstance(doc, dict) or doc.get("status") != "SUCCESS":
            continue
        command = doc.get("command")
        if not isinstance(command, dict) or command.get("name") != "usage":
            continue
        data = command.get("data")
        groups = data.get("groups") if isinstance(data, dict) else None
        if not isinstance(groups, list):
            continue
        windows: dict[str, UsageWindow] = {}
        for group in groups:
            if not isinstance(group, dict):
                continue
            buckets = group.get("buckets")
            if not isinstance(buckets, list):
                continue
            for bucket in buckets:
                if not isinstance(bucket, dict) or bucket.get("disabled"):
                    continue
                bucket_id = _label_text(bucket.get("id"))
                fraction = bucket.get("remaining_fraction")
                percent = None
                if type(fraction) in (int, float) and 0 <= fraction <= 1:
                    percent = round(fraction * 100, 1)
                amount = bucket.get("remaining_amount")
                if type(amount) is not int or amount < 0:
                    amount = None
                if not bucket_id or (percent is None and amount is None):
                    continue
                window = _label_text(bucket.get("window")) or None
                windows[bucket_id] = UsageWindow(
                    id=bucket_id,
                    label=_window_label(group.get("name"), bucket, window),
                    window=window,
                    remaining_percent=percent,
                    resets_at=_reset_iso(bucket.get("reset_time")),
                    remaining_amount=amount,
                )
        return list(windows.values())
    return None


def fetch_usage(name: str, agy: str, runner=None) -> UsageReading:
    """Run ``agy usage --json`` in the profile and classify the result. Never raises."""
    runner = runner or subprocess.run
    now = time.time()
    version = agy_version(agy, runner)
    if version is None:
        return UsageReading("error", now, message="could not read the agy version")
    if version < MIN_AGY_VERSION:
        need = ".".join(map(str, MIN_AGY_VERSION))
        return UsageReading("error", now, message=f"agy {need} or newer is needed to read quota")
    if not profile_path(name).is_dir():
        return UsageReading("error", now, message="profile no longer exists")
    try:
        with tempfile.TemporaryDirectory(prefix="agy-swap-") as cwd:
            done = runner(
                agy_argv(agy, name, ["usage", "--json"]),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=USAGE_TIMEOUT_SECONDS,
                stdin=subprocess.DEVNULL,
                cwd=cwd,
                env=profile_env(probe=True),
            )
    except subprocess.TimeoutExpired:
        return UsageReading("error", now, message="agy usage timed out")
    except OSError:
        return UsageReading("error", now, message="could not run agy")
    stderr = (done.stderr or "").strip()
    if done.returncode == 1 and any(marker in stderr.lower() for marker in _SIGNED_OUT_MARKERS):
        return UsageReading("signed_out", now, message="not signed in")
    windows = parse_usage(done.stdout) if done.returncode == 0 else None
    if windows is None:
        detail = f"exit code {done.returncode}" if done.returncode else "invalid quota output"
        return UsageReading("error", now, message=f"agy usage failed: {detail[:200]}")
    return UsageReading("ok", now, windows=windows)


# --- state ---------------------------------------------------------------


def load_state() -> dict:
    try:
        data = json.loads(read_text_with_retry(state_path()))
    except (FileNotFoundError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def save_state(state: dict) -> None:
    root_dir().mkdir(parents=True, exist_ok=True)
    atomic_write_text(state_path(), json.dumps(state, indent=2, sort_keys=True))


def default_profile(state: dict | None = None) -> str | None:
    state = load_state() if state is None else state
    name = state.get("default")
    if isinstance(name, str) and PROFILE_NAME_RE.fullmatch(name) and profile_path(name).is_dir():
        return name
    return None


def set_default(name: str) -> None:
    with FileLock(root_dir() / "state.lock"):
        require_profile(name)
        state = load_state()
        state["default"] = name
        save_state(state)


def cached_usage(name: str, state: dict | None = None) -> UsageReading | None:
    state = load_state() if state is None else state
    raw = _usage_state(state).get(name)
    if not isinstance(raw, dict):
        return None
    try:
        return UsageReading.from_dict(raw)
    except (KeyError, TypeError, ValueError):
        return None


def _usage_state(state: dict) -> dict:
    usage = state.get("usage")
    if not isinstance(usage, dict):
        usage = state["usage"] = {}
    return usage


def clear_usage(name: str) -> None:
    with FileLock(root_dir() / "state.lock"):
        state = load_state()
        usage = _usage_state(state)
        if name in usage:
            del usage[name]
            save_state(state)


def usage_for(name: str, agy: str, *, refresh: bool = False, runner=None) -> UsageReading:
    """The profile's quota: the cached reading if it is fresh, otherwise a new ``agy usage`` run."""
    cached = cached_usage(name)
    if (
        not refresh
        and cached is not None
        and cached.status == "ok"
        and 0 <= time.time() - cached.checked_at < USAGE_CACHE_SECONDS
    ):
        return cached
    reading = fetch_usage(name, agy, runner)
    if reading.status == "error":
        return reading
    # Remember a confirmed sign-out so an older in-flight success cannot be reused.
    with FileLock(root_dir() / "state.lock"):
        state = load_state()
        latest = cached_usage(name, state)
        if profile_path(name).is_dir() and (latest is None or latest.checked_at <= reading.checked_at):
            _usage_state(state)[name] = reading.to_dict()
            save_state(state)
    return reading


def create_profile(name: str) -> Path:
    path = profile_path(name)
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    if os.name != "nt":
        os.chmod(path, 0o700)
    return path


def remove_profile(name: str) -> None:
    with FileLock(root_dir() / "state.lock"):
        path = require_profile(name)
        shutil.rmtree(path)
        state = load_state()
        _usage_state(state).pop(name, None)
        if state.get("default") == name:
            state.pop("default", None)
        save_state(state)
