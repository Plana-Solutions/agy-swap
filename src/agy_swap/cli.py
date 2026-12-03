"""``agyswap``: keep several Google accounts signed in to the Antigravity CLI.

Each account is a profile directory that ``agy`` itself signs in to. Commands
only start the official ``agy``; :mod:`agy_swap.profiles` says why and how.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime, timezone

from agy_swap import __version__, accounts, profiles
from agy_swap.collection import AgySnapshotSource, AgySwitcher, collect
from agy_swap.profiles import AgySwapError, UsageReading
from agy_swap._core import printer
from agy_swap._core.exceptions import ClaudeSwitchError
from agy_swap._core.mappings import normalize_path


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


def cmd_login(ns) -> int:
    return accounts.login(ns.account, ns.alias, ns.slot, ns.email)


def cmd_run(ns) -> int:
    account = accounts.run_account(ns.profile or ns.account, by_profile=ns.profile is not None)
    return accounts.launch(profiles.find_agy(), account, ns.args)


def _account_json(account: accounts.Account | None) -> dict | None:
    if account is None:
        return None
    return {"number": account.number, "name": account.name,
            "alias": account.alias or None, "label": account.label,
            "disabled": account.disabled}


def cmd_switch(ns) -> int:
    before, after = accounts.switch(ns.account)
    if ns.json:
        print(json.dumps({"switched": before != after, "from": _account_json(before),
                          "to": _account_json(after)}))
    elif before != after:
        print(f"Switched to account {after.number} ({after.display_name})")
    else:
        print(f"Account {after.number} ({after.display_name}) is already active")
    return 0


def cmd_list(ns) -> int:
    from agy_swap._core.appearance import cli_theme
    from agy_swap._core.settings import load_ui_settings
    from agy_swap.views import show_accounts

    state = profiles.load_state()
    roster = accounts.roster(state)
    default = profiles.default_profile(state)
    selected = next((account for account in roster if account.name == default), None)
    status = ns.command == "status"
    if status:
        roster = [selected] if selected else []
    readings = {} if ns.no_usage else collect([account.name for account in roster], refresh=ns.refresh)
    if ns.json:
        rows = [
            {**_account_json(account), "default": account.name == default,
             "path": str(profiles.profile_path(account.name)),
             "usage": _usage_json(readings.get(account.name))}
            for account in roster
        ]
        report = {"default": default, "active": selected.number if selected else None}
        report.update({"account": rows[0] if rows else None} if status else {"profiles": rows})
        print(json.dumps(report, indent=2))
    elif not roster:
        print("No active account. Run agyswap switch ACCOUNT." if status else
              "No accounts yet. Add one with agyswap login.")
    else:
        ui = load_ui_settings(profiles.root_dir())
        printer.set_theme(cli_theme(ui.theme, colors=printer.colors_enabled()))
        show_accounts(roster, default, readings)
    return 0


def cmd_usage(ns) -> int:
    state = profiles.load_state()
    roster = accounts.roster(state)
    if ns.account:
        account = accounts.resolve(ns.account, roster)
    else:
        default = profiles.default_profile(state)
        account = next((item for item in roster if item.name == default), None)
    if account is None:
        raise AgySwapError("no default profile; name one: agyswap usage NAME")
    name = account.name
    reading = collect([name], refresh=ns.refresh, keep_last_good=False).get(name)
    if reading is None:
        reading = UsageReading("error", time.time(), message="quota check in progress")
    if ns.json:
        print(json.dumps({**_account_json(account), "usage": _usage_json(reading)}, indent=2))
    else:
        print(account.display_name)
        for line in _usage_lines(str(account.number), reading):
            print(f"  {line}")
    return 0 if reading.status == "ok" else 1


def cmd_remove(ns) -> int:
    account = accounts.resolve(ns.account)
    path = profiles.require_profile(account.name)
    if not ns.yes:
        if not sys.stdin.isatty():
            raise AgySwapError("refusing to delete a profile without --yes")
        try:
            answer = input(f"Remove account {account.number} ({account.display_name}) and its sign-in at {path}? [y/N] ")
        except EOFError:
            return 1
        except KeyboardInterrupt:
            return 130
        if answer.strip().lower() not in ("y", "yes"):
            print("Kept.")
            return 1
    accounts.remove(account)
    print(f"Removed account {account.number} ({account.display_name})")
    return 0


def cmd_alias(ns) -> int:
    if ns.unset and (ns.account is None or ns.alias is not None):
        raise AgySwapError("use agyswap alias ACCOUNT --unset to remove an alias")
    if ns.account is None:
        for account in accounts.roster():
            if account.alias:
                print(f"{account.number:>3}  {account.alias}")
        return 0
    if ns.alias is None and not ns.unset:
        account = accounts.resolve(ns.account)
        print(account.alias or "No alias")
    else:
        account = accounts.set_alias(ns.account, None if ns.unset else ns.alias)
        print(f"Account {account.number}: {account.alias or 'alias removed'}")
    return 0


def cmd_reorder(ns) -> int:
    source, target = accounts.reorder(ns.account, ns.target, swap=ns.command == "swap")
    print(f"Slots {source} and {target} swapped" if ns.command == "swap" else
          f"Moved account {source} to slot {target}")
    return 0


def cmd_set_disabled(ns) -> int:
    disabled = ns.command == "disable"
    account = accounts.set_disabled(ns.account, disabled)
    print(f"{'Disabled' if disabled else 'Enabled'} account {account.number} ({account.display_name})")
    return 0


def cmd_map(ns) -> int:
    if ns.account is None:
        indexed = {account.name: account for account in accounts.roster()}
        for path, row in sorted(accounts.mapping_store().all().items()):
            account = accounts.mapped_account(row, indexed)
            if account is not None:
                print(f"{path}  →  {account.number} ({account.display_name})")
        return 0
    account = accounts.set_mapping(ns.account, ns.path)
    print(f"{normalize_path(ns.path)}  →  {account.number} ({account.display_name})")
    return 0


def cmd_unmap(ns) -> int:
    if not accounts.remove_mapping(ns.path):
        raise AgySwapError(f"no mapping for {normalize_path(ns.path)}")
    print(f"Removed mapping for {normalize_path(ns.path)}")
    return 0


def cmd_dashboard(ns) -> int:
    from agy_swap.tui import run

    return run(start="watch" if ns.command == "watch" else "dashboard")


def cmd_menubar(ns) -> int:
    if sys.platform != "darwin":
        raise AgySwapError("the menu bar is available on macOS")
    from agy_swap._core.menubar import run

    switcher = AgySwitcher()
    return run(switcher, manual_program=[sys.executable, "-m", "agy_swap"],
               state_path=profiles.state_path(), app_name="agyswap",
               snapshot_source=AgySnapshotSource(switcher))


def cmd_config(ns) -> int:
    from agy_swap._core.settings import load_ui_settings, set_setting, unset_setting

    root = profiles.root_dir()
    key = "ui.theme"
    if ns.action == "set":
        set_setting(root, key, ns.value)
    elif ns.action == "unset":
        unset_setting(root, key)
    theme = load_ui_settings(root).theme
    print(theme if ns.action == "get" else f"{key} = {theme}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="agyswap",
        description="Keep several Google accounts signed in to the Antigravity CLI (agy).",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("login", aliases=["add"], help="sign in to a new account or an existing slot")
    p.add_argument("account", nargs="?", metavar="ACCOUNT")
    p.add_argument("--alias", help="assign a short name to the account")
    p.add_argument("--email", help="set the display email manually")
    p.add_argument("--slot", type=int, help="use a specific free slot for a new account")
    p.set_defaults(func=cmd_login)

    p = sub.add_parser("run", help="start agy in a profile",
                       description="Start agy in a profile. Put agy arguments after --.")
    p.add_argument("account", nargs="?", metavar="ACCOUNT")
    p.add_argument("-P", "--profile", help="choose an account by slot or alias")
    p.add_argument("legacy_tail", nargs=argparse.REMAINDER, help=argparse.SUPPRESS)
    p.set_defaults(func=cmd_run)

    p = sub.add_parser("switch", help="select an account or rotate to the next enabled slot")
    p.add_argument("account", nargs="?", metavar="ACCOUNT")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_switch)

    p = sub.add_parser("use", help="set the default account by slot or alias")
    p.add_argument("account", metavar="ACCOUNT")
    p.set_defaults(func=cmd_switch, json=False)

    for command, help_text in (("list", "list accounts with their quota"),
                               ("status", "show the active account and its quota")):
        p = sub.add_parser(command, help=help_text)
        p.add_argument("--refresh", action="store_true", help="request a fresh quota reading")
        p.add_argument("--no-usage", action="store_true", help="skip the quota check")
        p.add_argument("--json", action="store_true")
        p.set_defaults(func=cmd_list)

    p = sub.add_parser("usage", help="show one account's remaining quota")
    p.add_argument("account", nargs="?", metavar="ACCOUNT")
    p.add_argument("--refresh", action="store_true", help="request a fresh quota reading")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_usage)

    p = sub.add_parser("remove", help="remove an account and its local sign-in")
    p.add_argument("account", metavar="ACCOUNT")
    p.add_argument("-y", "--yes", action="store_true")
    p.set_defaults(func=cmd_remove)

    p = sub.add_parser("alias", help="list, set or clear account aliases")
    p.add_argument("account", nargs="?", metavar="ACCOUNT")
    p.add_argument("alias", nargs="?")
    p.add_argument("--unset", action="store_true")
    p.set_defaults(func=cmd_alias)

    for command, help_text in (("move", "move an account to a numbered slot"),
                               ("swap", "exchange two accounts' slot numbers")):
        p = sub.add_parser(command, help=help_text)
        p.add_argument("account", metavar="ACCOUNT")
        p.add_argument("target", metavar="SLOT" if command == "move" else "ACCOUNT")
        p.set_defaults(func=cmd_reorder)

    for command in ("enable", "disable"):
        p = sub.add_parser(command, help=f"{command} an account for manual rotation")
        p.add_argument("account", metavar="ACCOUNT")
        p.set_defaults(func=cmd_set_disabled)

    p = sub.add_parser("map", help="list or bind a directory to an account")
    p.add_argument("account", nargs="?", metavar="ACCOUNT")
    p.add_argument("path", nargs="?", default=".")
    p.set_defaults(func=cmd_map)

    p = sub.add_parser("unmap", help="remove a directory binding")
    p.add_argument("path", nargs="?", default=".")
    p.set_defaults(func=cmd_unmap)

    p = sub.add_parser("config", help="show or change the shared terminal theme setting")
    config = p.add_subparsers(dest="action")
    for action in ("get", "set", "unset"):
        setting = config.add_parser(action)
        setting.add_argument("key", choices=("ui.theme",))
        if action == "set":
            setting.add_argument("value", choices=("auto", "dark", "light"))
    p.set_defaults(func=cmd_config)

    for command, help_text in (("tui", "open the interactive dashboard"),
                               ("watch", "open the live quota monitor")):
        p = sub.add_parser(command, help=help_text)
        p.set_defaults(func=cmd_dashboard)
    p = sub.add_parser("menubar", help="open the account monitor in the macOS menu bar")
    p.set_defaults(func=cmd_menubar)
    return parser


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    parser = build_parser()
    if not argv:
        if sys.stdin.isatty() and printer.stdout_is_terminal():
            argv = ["tui"]
        else:
            parser.print_help()
            return 0
    if argv == ["help"]:
        parser.print_help()
        return 0
    tail = []
    separated = argv[0] == "run" and "--" in argv
    if separated:
        separator = argv.index("--")
        argv, tail = argv[:separator], argv[separator + 1:]
    ns = parser.parse_args(argv)
    if ns.command == "run":
        if ns.profile is not None and ns.account is not None:
            tail = [ns.account, *ns.legacy_tail, *(["--", *tail] if separated else [])]
            ns.account = None
        elif ns.legacy_tail:
            parser.error("put agy arguments after --")
    ns.args = tail
    try:
        return ns.func(ns)
    except ClaudeSwitchError as exc:
        print(f"agyswap: {exc}", file=sys.stderr)
        return 2
    except OSError as exc:
        print(f"agyswap: {exc.strerror or 'local operation failed'}", file=sys.stderr)
        return 2


def entry() -> None:
    printer.force_utf8_output()
    sys.exit(main())
