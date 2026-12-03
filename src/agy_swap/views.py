"""The cswap terminal account list rendered with Antigravity quota data."""

from __future__ import annotations

import time

from agy_swap._core import list_view, printer
from agy_swap._core.usage_rows import build_usage_rows, row_body
from agy_swap._core.usage_store import STALE_OK_S

from agy_swap.accounts import Account
from agy_swap.collection import usage_entry
from agy_swap.profiles import UsageReading


def show_accounts(accounts: list[Account], active: str | None,
                  readings: dict[str, UsageReading]) -> None:
    now = time.time()
    rows_by_name = {}
    for account in accounts:
        entry = usage_entry(readings.get(account.name), account.number, now)
        rows_by_name[account.name] = build_usage_rows(entry.last_good or {}, entry.fetched_at)
    all_rows = [row for rows in rows_by_name.values() for row in rows]
    layout = list_view.make_layout(
        3, None, None, (row.label for row in all_rows),
        (list_view.tail_width(row) for row in all_rows),
    )
    styled = printer.stdout_is_terminal() and layout.fits
    for account in accounts:
        title = list_view.account_header(
            layout.palette, account.number, account.label, alias=account.alias or None,
            tag=None, active=account.name == active, disabled=account.disabled,
            plan=None, plan_age=None,
        )
        print(list_view.to_ansi(title) if styled else title.plain)
        rows = rows_by_name[account.name]
        if rows and styled:
            reading = readings[account.name]
            stale = now - reading.checked_at > STALE_OK_S
            detail = [list_view.usage_row_text(row, layout, stale=stale) for row in rows]
            for line in list_view.tree(detail):
                print(f"   {list_view.to_ansi(line)}")
        elif rows:
            for row in rows:
                print(f"    {row.label}: {row_body(row)}")
        elif reading := readings.get(account.name):
            if reading.status == "signed_out":
                print(f"    Not signed in. Run agyswap login {account.number}.")
            else:
                print(f"    {reading.message or 'No quota windows reported'}")
