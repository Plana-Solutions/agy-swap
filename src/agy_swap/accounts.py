"""Numbered Antigravity account slots backed by stable agy profiles.

Slots and aliases can change without moving a profile directory. Directory
bindings, quota readings and the selected account refer to the profile name.
Only agy uses the sign-in files inside that directory.
"""

from __future__ import annotations

import subprocess
from dataclasses import dataclass, replace
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from agy_swap._core.mappings import MappingStore
from agy_swap._core.models import normalize_alias

from agy_swap import _email_capture, profiles
from agy_swap.profiles import AgySwapError


@dataclass(frozen=True)
class Account:
    number: int
    name: str
    alias: str = ""
    disabled: bool = False
    label: str = "Google account"
    instance: str = ""

    @property
    def display_name(self) -> str:
        return self.alias or self.label


def roster(state: dict | None = None) -> list[Account]:
    state = profiles.load_state() if state is None else state
    names = profiles.list_profiles()
    rows = state.get("accounts")
    rows = rows if isinstance(rows, dict) else {}
    accounts = []
    used = set()
    instances = {}
    for name in names:
        try:
            instances[name] = profiles.profile_instance(name, state)
        except FileNotFoundError:
            continue
        row = rows.get(name)
        if not isinstance(row, dict):
            continue
        number = row.get("number")
        if type(number) is int and number > 0 and number not in used:
            alias = row.get("alias")
            label = row.get("label")
            accounts.append(Account(number, name, alias if isinstance(alias, str) else "",
                                    bool(row.get("disabled")), label if isinstance(label, str) else name,
                                    instances[name]))
            used.add(number)
    known = {account.name for account in accounts}
    number = 1
    for name, instance in instances.items():
        if name in known:
            continue
        while number in used:
            number += 1
        accounts.append(Account(number, name, label=name, instance=instance))
        used.add(number)
    return sorted(accounts, key=lambda account: account.number)


def _save(state: dict, accounts: list[Account]) -> None:
    state["accounts"] = {
        account.name: {"number": account.number, "alias": account.alias,
                       "disabled": account.disabled, "label": account.label}
        for account in accounts
    }
    profiles.save_state(state)


def _find(identifier: str, accounts: list[Account]) -> Account | None:
    key = identifier.strip().lower()
    if not key:
        return None
    if key.startswith("profile:"):
        return next((account for account in accounts if account.name == key[8:]), None)
    if key.startswith("slot:"):
        return next((account for account in accounts if str(account.number) == key[5:]), None)
    if "@" in key:
        matches = [account for account in accounts if key == account.label.lower()]
        if len(matches) > 1:
            slots = ", ".join(f"slot:{account.number}" for account in matches)
            raise AgySwapError(f"email matches multiple accounts; choose {slots} or use an alias")
        return next(iter(matches), None)
    match = next((account for account in accounts if key in (account.name, account.alias)), None)
    if key.isascii() and key.isdecimal():
        slot = next((account for account in accounts if str(account.number) == key), None)
        if slot is not None:
            if match is not None and match.name != slot.name:
                raise AgySwapError(f"{key!r} matches both a slot and a profile; use slot:{key} or profile:{key}")
            return slot
    return match


def resolve(identifier: str, accounts: list[Account] | None = None, *, by_profile: bool = False,
            instance: str | None = None) -> Account:
    accounts = roster() if accounts is None else accounts
    account = (next((item for item in accounts if item.name == identifier), None)
               if by_profile else _find(identifier, accounts))
    if account is None:
        raise AgySwapError(f"no profile named {identifier!r} or matching that slot or alias")
    if instance is not None and instance != account.instance:
        raise AgySwapError("the profile changed; reopen the account list and try again")
    return account


def _alias(value: str, accounts: list[Account], *, owner: str | None = None) -> str:
    try:
        alias = normalize_alias(value)
    except ValueError as exc:
        raise AgySwapError(str(exc)) from exc
    match = _find(alias, accounts)
    if match is not None and match.name != owner:
        raise AgySwapError(f"alias {alias!r} already belongs to account {match.number}")
    return alias


def prepare_login(identifier: str | None, alias: str | None, slot: int | None,
                  email: str | None = None, *, attempt: str | None = None) -> Account:
    """Resolve a re-login or reserve a profile for agy's interactive sign-in."""
    if email is not None:
        email = _email_capture.normalize_email(email)
        if email is None:
            raise AgySwapError("enter a valid Google account email address")
    with profiles.state_lock():
        state = profiles.load_state()
        accounts = roster(state)
        existing = _find(identifier, accounts) if identifier else None
        if identifier and existing is None and (identifier.isdecimal() or "@" in identifier):
            resolve(identifier, accounts)
        if email and not identifier:
            existing = _find(email, accounts)
        elif email and (existing is None or existing.label != email):
            owner = next((account for account in accounts if account.label.lower() == email), None)
            if owner is not None and owner != existing:
                raise AgySwapError(f"email is already assigned to account {owner.number}")
        if existing is not None:
            if slot is not None and slot != existing.number:
                raise AgySwapError("use agyswap move to change an existing account's slot")
            label = email if email is not None else existing.label
            nickname = _alias(alias, accounts, owner=existing.name) if alias is not None else existing.alias
            account = replace(existing, alias=nickname, label=label)
        else:
            used = {account.number for account in accounts}
            number = slot if slot is not None else next(n for n in range(1, len(used) + 2) if n not in used)
            if number <= 0 or number in used:
                raise AgySwapError(f"slot {number} is invalid or already occupied")
            name = profiles.validate_name(identifier) if identifier else f"account-{uuid4().hex[:16]}"
            nickname = _alias(alias, accounts) if alias is not None else ""
            profiles.create_profile(name, state)
            account = Account(number, name, nickname, label=email or identifier or "Google account",
                              instance=profiles.profile_instance(name, state))
        if profiles.default_profile(state) is None:
            state["default"] = account.name
        if attempt is not None:
            state.setdefault("login_attempts", {})[account.name] = attempt
        _save(state, [item for item in accounts if item.name != account.name] + [account])
        return account


def switch(identifier: str | None, *, by_profile: bool = False,
           instance: str | None = None) -> tuple[Account | None, Account]:
    with profiles.state_lock():
        state = profiles.load_state()
        accounts = roster(state)
        active = profiles.default_profile(state)
        previous = next((account for account in accounts if account.name == active), None)
        if identifier is not None:
            target = resolve(identifier, accounts, by_profile=by_profile, instance=instance)
        else:
            eligible = [account for account in accounts if not account.disabled]
            if not eligible:
                raise AgySwapError("no enabled accounts; sign in with agyswap login")
            target = next((account for account in eligible
                           if previous is None or account.number > previous.number), eligible[0])
        state["default"] = target.name
        _save(state, accounts)
        return previous, target


def set_alias(identifier: str, alias: str | None) -> Account:
    with profiles.state_lock():
        state = profiles.load_state()
        accounts = roster(state)
        account = resolve(identifier, accounts)
        updated = replace(account, alias=_alias(alias, accounts, owner=account.name) if alias is not None else "")
        _save(state, [updated if item == account else item for item in accounts])
        return updated


def set_disabled(identifier: str, disabled: bool, *, by_profile: bool = False,
                 instance: str | None = None) -> Account:
    with profiles.state_lock():
        state = profiles.load_state()
        accounts = roster(state)
        account = resolve(identifier, accounts, by_profile=by_profile, instance=instance)
        updated = replace(account, disabled=disabled)
        _save(state, [updated if item == account else item for item in accounts])
        return updated


def reorder(identifier: str, target: str, *, swap: bool = False) -> tuple[int, int]:
    with profiles.state_lock():
        state = profiles.load_state()
        accounts = roster(state)
        account = resolve(identifier, accounts)
        if swap:
            destination = resolve(target, accounts).number
        else:
            if not target.isascii() or not target.isdecimal() or int(target) <= 0:
                raise AgySwapError("destination must be a positive slot number")
            destination = int(target)
        numbers = {account.number: destination, destination: account.number}
        _save(state, [replace(item, number=numbers.get(item.number, item.number)) for item in accounts])
        return account.number, destination


def mapping_store() -> MappingStore:
    return MappingStore(profiles.root_dir())


def mapped_account(row: object, indexed: dict[str, Account]) -> Account | None:
    if not isinstance(row, dict) or not isinstance(row.get("email"), str):
        return None
    account = indexed.get(row["email"])
    if account is not None and row.get("organizationUuid") == account.instance:
        return account
    return None


def run_account(identifier: str | None, *, by_profile: bool = False) -> Account:
    state = profiles.load_state()
    accounts = roster(state)
    if identifier is not None:
        if by_profile:
            match = next((account for account in accounts if account.name == identifier), None)
            if match is not None:
                return match
        return resolve(identifier, accounts)
    indexed = {account.name: account for account in accounts}
    mapped = mapping_store().resolve(Path.cwd(), eligible=lambda row: mapped_account(row, indexed) is not None)
    if mapped is not None:
        return indexed[mapped[1]["email"]]
    name = profiles.default_profile(state)
    match = next((account for account in accounts if account.name == name), None)
    if match is None:
        raise AgySwapError("no default profile; pass an account or run: agyswap switch ACCOUNT")
    return match


def launch(agy: str, account: Account, args: list[str], *, env: dict[str, str] | None = None) -> int:
    profiles.require_profile(account.name)
    if profiles.profile_instance(account.name, profiles.load_state()) != account.instance:
        raise AgySwapError("the profile changed; choose the account again")
    try:
        return subprocess.call(profiles.agy_argv(agy, account.name, args),
                               env=profiles.profile_env() if env is None else env)
    except KeyboardInterrupt:
        return 130


def _save_login_email(account: Account, attempt: str, email: str) -> Account | None:
    with profiles.state_lock():
        state = profiles.load_state()
        if state.get("login_attempts", {}).get(account.name) != attempt:
            return None
        accounts = roster(state)
        current = next((item for item in accounts if item.name == account.name), None)
        if current is None or current.instance != account.instance or current.label == email:
            return None
        updated = replace(current, label=email)
        _save(state, [updated if item == current else item for item in accounts])
        return updated


def login(identifier: str | None = None, alias: str | None = None, slot: int | None = None,
          email: str | None = None) -> int:
    agy = profiles.find_agy()
    attempt = uuid4().hex
    account = prepare_login(identifier, alias, slot, email, attempt=attempt)
    print(f"Starting agy for account {account.number} ({account.display_name}). Sign in, then quit agy.")
    captured = None
    if email is None:
        with TemporaryDirectory(prefix="agy-swap-login-") as directory:
            capture = Path(directory) / "email"
            env = profiles.profile_env()
            settings = _email_capture.session_settings(capture, env)
            code = launch(agy, account, ["--settings", settings], env=env)
            captured = _email_capture.read_email(capture)
    else:
        code = launch(agy, account, [])
    profiles.clear_usage(account.name, expected_instance=account.instance)
    if captured and (updated := _save_login_email(account, attempt, captured)):
        account = updated
        print(f"Saved email for account {account.number} ({captured})")
    if code == 0:
        print(f"Check it with: agyswap usage {account.number}")
    return code


def remove(account: Account) -> None:
    with profiles.state_lock():
        state = profiles.load_state()
        current = roster(state)
        resolve(account.name, current, by_profile=True, instance=account.instance)
        _save(state, current)
        profiles.delete_profile(account.name, state)
        mapping_store().prune_account(account.name, account.instance)


def set_mapping(identifier: str, path: str) -> Account:
    with profiles.state_lock():
        account = resolve(identifier)
        mapping_store().set(path, account.name, account.instance)
        return account


def remove_mapping(path: str) -> bool:
    with profiles.state_lock():
        return mapping_store().remove(path)
