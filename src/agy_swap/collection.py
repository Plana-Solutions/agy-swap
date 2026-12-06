"""Present agy's own quota readings through cswap's snapshot and poll primitives."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Iterator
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


def _iter_readings(names: list[str], *, refresh: bool = False, store_only: bool = False,
                   keep_last_good: bool = True) -> Iterator[tuple[str, UsageReading]]:
    version_check = cache(profiles.agy_version)
    for name in names:
        reading = profiles.usage_for(name, refresh=refresh, store_only=store_only,
                                     keep_last_good=keep_last_good, version_check=version_check)
        if reading is not None:
            yield name, reading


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
        if fetch is not None or on_update is None:
            readings = collect(names, refresh=refresh, store_only=fetch is not None)
        else:
            readings = collect(names, store_only=True)
            on_update(self._snapshot(state, roster, readings))
            active = profiles.default_profile(state)
            names.sort(key=lambda name: name != active)
            for name, reading in _iter_readings(names, refresh=refresh):
                if readings.get(name) != reading:
                    readings[name] = reading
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
    """Read saved quota until the user explicitly requests a fresh check."""

    def _take_snapshot(
        self, *, full: bool, store_only: bool,
        on_update: Callable[[AccountsSnapshot], None] | None,
    ) -> AccountsSnapshot:
        refresh = full and not store_only
        return self.switcher.accounts_snapshot(
            fetch=None if refresh else set(), refresh=refresh, on_update=on_update,
        )
