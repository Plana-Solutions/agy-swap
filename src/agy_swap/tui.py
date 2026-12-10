"""Antigravity account actions for the shared cswap dashboard."""

from __future__ import annotations

from functools import partial
from pathlib import Path

from textual.binding import Binding

from agy_swap._core import tui as shared_tui
from agy_swap._core.models import AccountSnapshot
from agy_swap._core.tui import app as shared_app
from agy_swap._core.tui.dashboard import DashboardScreen, MenuEntries, WatchScreen
from agy_swap._core.tui.modals import ConfirmModal
from agy_swap._core.tui.widgets import AccountsPanel

from agy_swap.collection import AgySnapshotSource, AgySwitcher


class AgyAccountsPanel(AccountsPanel):
    EMPTY_MESSAGE = "No managed accounts yet.\nUse Add account to sign in through Antigravity."


class AgyDashboardScreen(DashboardScreen):
    ACCOUNTS_PANEL = AgyAccountsPanel
    BINDINGS = [Binding("f", "app.refresh_full", "Refresh quota")]

    def __init__(self) -> None:
        super().__init__()
        self._profile_actions: dict[str, tuple[str, AccountSnapshot]] = {}

    def _root_entries(self) -> MenuEntries:
        return [entry for entry in super()._root_entries() if entry[1] != "auto"]

    def _add_entries(self) -> MenuEntries:
        return [entry for entry in super()._add_entries() if entry[1] in ("add-signin", "back")]

    def _account_action_id(self, action: str, account: AccountSnapshot) -> str:
        action_id = f"profile:{action}:{account.number}"
        self._profile_actions[action_id] = (action, account)
        return action_id

    async def _dispatch(self, action_id: str) -> None:
        if action_id in ("remove-menu", "disable-menu"):
            self._profile_actions.clear()
        target = self._profile_actions.get(action_id)
        if target is None:
            await super()._dispatch(action_id)
        elif target[0] == "remove":
            self.app.confirm_profile_remove(target[1])
        else:
            self.app.toggle_profile_disabled(target[1])
            await self._pop_menu()


class AgyWatchScreen(WatchScreen):
    BINDINGS = [Binding("f", "app.refresh_full", "Refresh quota")]


class AgySwapApp(shared_app.CswapApp):
    TITLE = "agyswap"
    CSS_PATH = Path(shared_app.__file__).with_name("cswap.tcss")
    DASHBOARD_SCREEN = AgyDashboardScreen
    SNAPSHOT_SOURCE = AgySnapshotSource
    SIGNIN_COMMAND = "agyswap login"
    WATCH_SCREEN = AgyWatchScreen

    def __init__(self, switcher: AgySwitcher, **kwargs) -> None:
        super().__init__(switcher, **kwargs)
        self.threshold_pct = None
        self.weekly_threshold_pct = None

    def check_action(self, action: str, parameters: tuple) -> bool | None:
        if action in ("open_auto", "switch_best"):
            return False
        return super().check_action(action, parameters)

    def tag_shown(self, acc: AccountSnapshot) -> bool:
        return False

    def _account_row(self, number: str) -> AccountSnapshot | None:
        snapshot = self.snapshot
        return next((row for row in (snapshot.accounts if snapshot else ())
                     if row.number == number), None)

    def do_switch(self, number: str) -> None:
        row = self._account_row(number)
        if row is not None:
            self._start_action(f"Switch to account {number}",
                               partial(self.switcher.switch_to, number, profile=row.org_uuid,
                                       instance=row.profile_instance))

    def do_toggle_disabled(self, number: str) -> None:
        row = self._account_row(number)
        if row is not None:
            self.toggle_profile_disabled(row)

    def toggle_profile_disabled(self, row: AccountSnapshot) -> None:
        target = not row.disabled
        verb = "Disable" if target else "Enable"
        self._start_action(f"{verb} account {row.number}", partial(
            self.switcher.set_account_disabled, row.number, target, profile=row.org_uuid,
            instance=row.profile_instance,
        ))

    def action_add_signin(self) -> None:
        self.push_screen(
            ConfirmModal(
                "Sign in to another Google account through Antigravity?\n\n"
                "The dashboard hands this terminal to agy until you finish signing in and quit.",
                title="Add account",
                yes_label="Sign in",
            ),
            self._on_signin_confirm,
        )

    def confirm_remove(self, number: str, email: str) -> None:
        row = self._account_row(number)
        if row is not None:
            self.confirm_profile_remove(row)

    def confirm_profile_remove(self, row: AccountSnapshot) -> None:
        self.push_screen(
            ConfirmModal(
                f"Remove account {row.number} ({row.alias or row.email})?\n\n"
                "This deletes its local Antigravity profile and sign-in.",
                title="Remove account",
                yes_label="Remove",
            ),
            partial(self._remove_confirmed, row),
        )

    def _remove_confirmed(self, row: AccountSnapshot, confirmed: bool | None) -> None:
        if confirmed:
            self._start_action(f"Remove account {row.number}", partial(
                self.switcher.remove_account, row.number, assume_yes=True,
                profile=row.org_uuid, instance=row.profile_instance,
            ))


def run(*, start: str) -> int:
    return shared_tui.run(AgySwitcher(), start=start, app_class=AgySwapApp)
