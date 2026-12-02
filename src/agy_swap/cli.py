"""``agyswap``: keep several Google accounts signed in to the Antigravity CLI.

Each account is a profile directory that ``agy`` itself signs in to. Commands
only start the official ``agy``; :mod:`agy_swap.profiles` says why and how.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from datetime import datetime, timezone

from agy_swap import profiles
from agy_swap.profiles import AgySwapError, UsageReading
from claude_swap.exceptions import LockError


def _format_reset(iso: str | None, now: datetime | None = None) -> str:
    if not iso:
        return ""
    try:
        when = datetime.fromisoformat(iso.replace("Z", "+00:00"))
    except ValueError:
        return ""
    seconds = int((when - (now or datetime.now(timezone.utc))).total_seconds())
    if seconds <= 0:
        return "resets now"
    minutes = seconds // 60
    days, rest = divmod(minutes, 24 * 60)
    hours, minutes = divmod(rest, 60)
    if days:
        return f"resets in {days}d {hours}h"
    if hours:
        return f"resets in {hours}h {minutes}m"
    return f"resets in {max(minutes, 1)}m"


def _usage_lines(name: str, reading: UsageReading) -> list[str]:
    if reading.status == "signed_out":
        return [f"not signed in (run: agyswap login {name})"]
    if reading.status != "ok":
        return [reading.message or "quota unavailable"]
    if not reading.windows:
        return ["no quota windows reported"]
    width = max(len(w.label) for w in reading.windows)
    lines = []
    for window in reading.windows:
        if window.remaining_percent is not None:
            remaining = f"{window.remaining_percent:5.1f}%"
        else:
            remaining = f"{window.remaining_amount:,}"
        reset = _format_reset(window.resets_at)
        lines.append(f"{window.label.ljust(width)}  {remaining} left  {reset}".rstrip())
    return lines


def _usage_json(reading: UsageReading | None) -> dict | None:
    return None if reading is None else reading.to_dict()


def _run_agy(agy: str, name: str, args: list[str]) -> int:
    try:
        return subprocess.call(profiles.agy_argv(agy, name, args), env=profiles.profile_env())
    except KeyboardInterrupt:
        return 130


def cmd_login(ns) -> int:
    profiles.validate_name(ns.name)
    agy = profiles.find_agy()
    existed = ns.name in profiles.list_profiles()
    profiles.create_profile(ns.name)
    if profiles.default_profile() is None:
        profiles.set_default(ns.name)
    if not existed:
        print(f"Created profile {ns.name!r}.")
    print("Starting agy in this profile. Sign in with the Google account for it, then quit agy.")
    code = _run_agy(agy, ns.name, [])
    profiles.clear_usage(ns.name)
    if code == 0:
        print(f"Check it with: agyswap usage {ns.name}")
    return code


def cmd_run(ns) -> int:
    name = ns.profile or profiles.default_profile()
    if name is None:
        raise AgySwapError("no default profile; pass --profile NAME or run: agyswap use NAME")
    profiles.require_profile(name)
    args = list(ns.args)
    if args[:1] == ["--"]:
        args = args[1:]
    return _run_agy(profiles.find_agy(), name, args)


def cmd_use(ns) -> int:
    profiles.set_default(ns.name)
    print(f"agyswap run now uses {ns.name!r}.")
    return 0


def _readings(names: list[str], refresh: bool) -> dict[str, UsageReading]:
    if not names:
        return {}
    agy = profiles.find_agy()
    return {name: profiles.usage_for(name, agy, refresh=refresh) for name in names}


def cmd_list(ns) -> int:
    names = profiles.list_profiles()
    default = profiles.default_profile()
    readings = {} if ns.no_usage else _readings(names, ns.refresh)
    if ns.json:
        print(json.dumps({
            "default": default,
            "profiles": [
                {
                    "name": name,
                    "default": name == default,
                    "path": str(profiles.profile_path(name)),
                    "usage": _usage_json(readings.get(name)),
                }
                for name in names
            ],
        }, indent=2))
        return 0
    if not names:
        print("No profiles yet. Add one with: agyswap login <name>")
        return 0
    for name in names:
        print(f"{'*' if name == default else ' '} {name}")
        if name in readings:
            for line in _usage_lines(name, readings[name]):
                print(f"    {line}")
    return 0


def cmd_usage(ns) -> int:
    name = ns.name or profiles.default_profile()
    if name is None:
        raise AgySwapError("no default profile; name one: agyswap usage NAME")
    profiles.require_profile(name)
    reading = profiles.usage_for(name, profiles.find_agy(), refresh=ns.refresh)
    if ns.json:
        print(json.dumps({"name": name, "usage": _usage_json(reading)}, indent=2))
    else:
        print(name)
        for line in _usage_lines(name, reading):
            print(f"  {line}")
    return 0 if reading.status == "ok" else 1


def cmd_remove(ns) -> int:
    path = profiles.require_profile(ns.name)
    if not ns.yes:
        if not sys.stdin.isatty():
            raise AgySwapError("refusing to delete a profile without --yes")
        try:
            answer = input(f"Delete profile {ns.name!r} and its sign-in at {path}? [y/N] ")
        except EOFError:
            return 1
        except KeyboardInterrupt:
            return 130
        if answer.strip().lower() not in ("y", "yes"):
            print("Kept.")
            return 1
    profiles.remove_profile(ns.name)
    print(f"Removed {ns.name!r}.")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="agyswap",
        description="Keep several Google accounts signed in to the Antigravity CLI (agy).",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("login", help="create a profile (if new) and sign in to it with agy")
    p.add_argument("name")
    p.set_defaults(func=cmd_login)

    p = sub.add_parser("run", help="start agy in a profile",
                       description="Start agy in a profile. Put agy arguments after --.")
    p.add_argument("-P", "--profile", help="profile to use (default: the one set by 'use')")
    p.add_argument("args", nargs=argparse.REMAINDER)
    p.set_defaults(func=cmd_run)

    p = sub.add_parser("use", help="set the profile 'run' and 'usage' use by default")
    p.add_argument("name")
    p.set_defaults(func=cmd_use)

    p = sub.add_parser("list", help="list profiles with their quota")
    p.add_argument("--refresh", action="store_true", help="ignore readings under a minute old")
    p.add_argument("--no-usage", action="store_true", help="skip the quota check")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_list)

    p = sub.add_parser("usage", help="show one profile's quota")
    p.add_argument("name", nargs="?")
    p.add_argument("--refresh", action="store_true", help="ignore a reading under a minute old")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_usage)

    p = sub.add_parser("remove", help="delete a profile and its sign-in")
    p.add_argument("name")
    p.add_argument("-y", "--yes", action="store_true")
    p.set_defaults(func=cmd_remove)
    return parser


def main(argv: list[str] | None = None) -> int:
    ns = build_parser().parse_args(argv)
    try:
        return ns.func(ns)
    except (AgySwapError, LockError) as exc:
        print(f"agyswap: {exc}", file=sys.stderr)
        return 2
    except OSError as exc:
        print(f"agyswap: {exc.strerror or 'local operation failed'}", file=sys.stderr)
        return 2


def entry() -> None:
    sys.exit(main())
