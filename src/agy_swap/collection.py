"""Present agy's own quota readings through cswap's snapshot and poll primitives."""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor, as_completed
from functools import cache

from agy_swap._core.models import AccountSnapshot, AccountsSnapshot
from agy_swap._core.oauth import window_reset_passed
from agy_swap._core.snapshot_source import SnapshotSource
from agy_swap._core.usage_store import UsageEntry

from agy_swap import accounts, profiles
from agy_swap.profiles import AgySwapError, UsageReading


def collect(names: list[str], *, refresh: bool = False, store_only: bool = False,
            keep_last_good: bool = True) -> dict[str, UsageReading]:
    return dict(_iter_readings(
        names, refresh=refresh, store_only=store_only, keep_last_good=keep_last_good,
    ))


# Each check spawns its own ``agy`` process in its own profile directory, so
# they run side by side: a pass costs about one check instead of one per account.
MAX_PARALLEL_CHECKS = 8


def _iter_readings(names: list[str], *, refresh: bool = False, store_only: bool = False,
                   keep_last_good: bool = True) -> Iterator[tuple[str, UsageReading]]:
    """Readings in the order they arrive."""
    version_check = _shared_version_check()

    def read(name: str) -> UsageReading | None:
        return profiles.usage_for(name, refresh=refresh, store_only=store_only,
                                  keep_last_good=keep_last_good, version_check=version_check)

    if store_only or len(names) <= 1:
        results = ((name, read(name)) for name in names)
        yield from ((name, reading) for name, reading in results if reading is not None)
        return
    with ThreadPoolExecutor(max_workers=min(len(names), MAX_PARALLEL_CHECKS)) as pool:
        futures = {pool.submit(read, name): name for name in names}
        for future in as_completed(futures):
            reading = future.result()
            if reading is not None:
                yield futures[future], reading


def _shared_version_check() -> Callable:
    """``agy --version`` run once per pass, even when the checks start together."""
    lock = threading.Lock()
    check = cache(profiles.agy_version)

    def locked(agy, runner=None):
        with lock:
            return check(agy, runner)

    return locked


def usage_entry(reading: UsageReading | None, number: int, now: float) -> UsageEntry:
    if reading is None:
        return UsageEntry()
    if reading.status == "signed_out":
        return UsageEntry(sentinel=f"not signed in — run: agyswap login {number}", fetched_at=reading.checked_at)
    if reading.status != "ok":
        return UsageEntry(last_error=reading.message)
    scoped = []
    counts = []
    summary = {}
    for window in reading.windows:
        row = {"name": window.label, "resets_at": window.resets_at}
        if window.remaining_percent is None:
            if window.remaining_amount is not None:
                counts.append({**row, "remaining": window.remaining_amount})
            continue
        row = {**row, "pct": round(100 - window.remaining_percent, 1), "show_pace": False}
        scoped.append(row)
        kind = {"5h": "five_hour", "weekly": "seven_day"}.get(window.window)
        if kind is not None:
            previous = summary.get(kind)
            rank = (not window_reset_passed(row, now), row["pct"])
            if previous is None or rank > (not window_reset_passed(previous, now), previous["pct"]):
                summary[kind] = row
    return UsageEntry(
        last_good={"scoped": scoped, "counts": counts, "summary": summary},
        fetched_at=reading.checked_at,
        age_s=max(0.0, now - reading.checked_at),
    )


class AgySwitcher:
    """The account and snapshot operations used by the shared dashboard."""

    _logger = logging.getLogger("agy-swap")

    @property
    def backup_dir(self):
        return profiles.root_dir()

    def accounts_snapshot(self, *, fetch: set[str] | None = None,
                          refresh: bool = False,
                          on_update: Callable[[AccountsSnapshot], None] | None = None) -> AccountsSnapshot:
        state = profiles.load_state()
        roster = accounts.roster(state)
        names = [account.name for account in roster]
        if fetch is None and on_update is None:
            return self._snapshot(state, roster, collect(names, refresh=refresh))
        readings = collect(names, store_only=True)
        # ``fetch`` names the profiles to check; ``None`` checks every one.
        pending = names if fetch is None else [name for name in names if name in fetch]
        if not pending:
            return self._snapshot(state, roster, readings)
        if on_update is not None:
            on_update(self._snapshot(state, roster, readings))
        active = profiles.default_profile(state)
        pending.sort(key=lambda name: name != active)
        for name, reading in _iter_readings(pending, refresh=refresh):
            if readings.get(name) != reading:
                readings[name] = reading
                if on_update is not None:
                    on_update(self._snapshot(state, roster, readings))
        return self._snapshot(state, roster, readings)

    def _snapshot(self, state: dict, roster: list[accounts.Account],
                  readings: dict[str, UsageReading]) -> AccountsSnapshot:
        latest = profiles.load_state()
        if latest != state:
            previous = {account.name: account.instance for account in roster}
            roster = accounts.roster(latest)
            # A sign-in or a replacement profile can land during a slow check.
            readings = {
                item.name: readings[item.name] for item in roster
                if item.name in readings and previous.get(item.name) == item.instance
                and profiles.quota_epoch(item.name, state) == profiles.quota_epoch(item.name, latest)
            }
            state = latest
        default = profiles.default_profile(state)
        now = time.time()
        active = next((str(account.number) for account in roster if account.name == default), None)
        return AccountsSnapshot(active, tuple(
            AccountSnapshot(
                number=str(account.number), email=account.label, alias=account.alias,
                org_name="", org_uuid=account.name, is_active=account.name == default,
                kind="oauth", switchable=True, disabled=account.disabled,
                usage=usage_entry(readings.get(account.name), account.number, now),
                profile_instance=account.instance, quota_epoch=profiles.quota_epoch(account.name, state),
            )
            for account in roster
        ), now)

    def switch_to(self, number: str, *, json_output: bool = False, profile: str | None = None,
                  instance: str | None = None) -> dict:
        previous, target = accounts.switch(profile or number, by_profile=profile is not None,
                                           instance=instance)
        return {"switched": previous != target, "to": {"number": target.number,
                                                       "email": target.display_name},
                "reason": f"Account {target.number} is already active"}

    def switch(self, *, strategy: str | None = None) -> None:
        accounts.switch(None)

    def remove_account(self, number: str, *, assume_yes: bool = False, profile: str | None = None,
                       instance: str | None = None) -> None:
        if not assume_yes:
            raise AgySwapError("confirm account removal first")
        account = accounts.resolve(profile or number, by_profile=profile is not None, instance=instance)
        accounts.remove(account)
        print(f"Removed account {account.number} ({account.display_name})")

    def set_account_disabled(self, number: str, value: bool, *, profile: str | None = None,
                             instance: str | None = None) -> None:
        account = accounts.set_disabled(profile or number, value, by_profile=profile is not None,
                                        instance=instance)
        print(f"{'Disabled' if value else 'Enabled'} account {account.number} ({account.display_name})")

    def login_account(self) -> None:
        code = accounts.login()
        if code:
            raise AgySwapError(f"agy exited with status {code}")


class AgySnapshotSource(SnapshotSource):
    """Check every account when a monitor opens, then on request.

    The first pass shows saved readings and checks each account whose reading
    is older than the quota cache window. After that, saved readings stand
    until the user asks for a fresh check, except that an account with no
    reading at all (a new sign-in) is checked once.
    """

    def __init__(self, switcher: AgySwitcher) -> None:
        super().__init__(switcher)
        self._opened = False
        self._first_checks: set[str] = set()

    def _take_snapshot(
        self, *, full: bool, store_only: bool,
        on_update: Callable[[AccountsSnapshot], None] | None,
    ) -> AccountsSnapshot:
        refresh = full and not store_only
        if refresh:
            fetch = None
        elif store_only:
            fetch = set()
        elif not self._opened:
            self._opened = True
            self._first_checks |= set(profiles.list_profiles())
            fetch = None
        else:
            fetch = self._unread_profiles()
        return self.switcher.accounts_snapshot(fetch=fetch, refresh=refresh, on_update=on_update)

    def _unread_profiles(self) -> set[str]:
        state = profiles.load_state()
        unread = {
            account.name for account in accounts.roster(state)
            if account.name not in self._first_checks
            and profiles.cached_usage(account.name, state) is None
        }
        self._first_checks |= unread
        return unread
