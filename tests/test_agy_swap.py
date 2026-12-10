"""Tests for the Antigravity profile switcher (``agy_swap``).

``agy`` is never run: every call goes through a fake runner that records the
argv and environment and answers like agy 1.5.22 does.
"""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
import time
from importlib.metadata import distribution
from pathlib import Path
from threading import Event

import pytest

from agy_swap import accounts, cli, profiles
from agy_swap.collection import AgySwitcher, collect, usage_entry


def test_distribution_exports_only_agyswap():
    package = distribution("plana-agyswap")
    commands = {entry.name: entry.value for entry in package.entry_points
                if entry.group == "console_scripts"}
    assert commands == {"agyswap": "agy_swap.cli:entry"}

SIGNED_IN_USAGE = json.dumps({
    "status": "SUCCESS",
    "command": {
        "name": "usage",
        "data": {
            "groups": [
                {
                    "name": "Gemini",
                    "buckets": [
                        {"id": "gemini-5h", "window": "5h", "remaining_fraction": 0.52,
                         "reset_time": "2099-01-01T05:00:00Z"},
                        {"id": "gemini-weekly", "window": "weekly", "remaining_fraction": 0.81,
                         "reset_time": "2099-01-07T00:00:00Z"},
                    ],
                },
                {
                    "name": "Claude & GPT",
                    "buckets": [
                        {"id": "3p-5h", "window": "5h", "remaining_fraction": 1,
                         "reset_time": "1970-01-01T00:00:00Z"},
                        {"id": "3p-old", "window": "5h", "remaining_fraction": 1,
                         "disabled": True},
                    ],
                },
            ]
        },
    },
})


class FakeAgy:
    """Stands in for ``subprocess.run`` on ``agy``."""

    def __init__(self, *, version="1.5.22", usage_stdout=SIGNED_IN_USAGE,
                 usage_stderr="", usage_code=0):
        self.version = version
        self.usage_stdout = usage_stdout
        self.usage_stderr = usage_stderr
        self.usage_code = usage_code
        self.calls: list[tuple[list[str], dict]] = []

    def __call__(self, argv, **kwargs):
        self.calls.append((list(argv), kwargs))
        if argv[1:] == ["--version"]:
            return subprocess.CompletedProcess(argv, 0, f"{self.version}\n", "")
        return subprocess.CompletedProcess(
            argv, self.usage_code, self.usage_stdout, self.usage_stderr
        )

    @property
    def usage_calls(self):
        return [c for c in self.calls if "usage" in c[0]]


@pytest.fixture
def home(temp_home, monkeypatch):
    monkeypatch.setenv("AGY_SWAP_AGY", sys.executable)
    return temp_home


def test_profiles_live_under_gemini_and_use_relative_app_data_dir(home):
    path = profiles.create_profile("work")
    assert path == home / ".gemini" / "agy-swap" / "profiles" / "work"
    assert path.is_dir()
    argv = profiles.agy_argv("agy", "work", ["usage", "--json"])
    assert argv == ["agy", "--app_data_dir=agy-swap/profiles/work", "usage", "--json"]
    assert not Path(argv[1].split("=", 1)[1]).is_absolute()


@pytest.mark.parametrize("bad", ["", "Work", "../x", "a/b", "-x", "x" * 33, "antigravity cli", "work\n"])
def test_profile_names_are_validated(home, bad):
    with pytest.raises(profiles.AgySwapError):
        profiles.profile_path(bad)


def test_profile_env_selects_the_google_sign_in_for_every_command():
    base = {"PATH": "/bin", "GEMINI_API_KEY": "k", "GOOGLE_API_KEY": "k", "AGY_ADC_AUTH": "true"}
    run_env = profiles.profile_env(base)
    assert run_env["AGY_CLI_FORCE_FILE_TOKEN_STORAGE"] == "1"
    assert "GEMINI_API_KEY" not in run_env and "GOOGLE_API_KEY" not in run_env
    assert "AGY_ADC_AUTH" not in run_env
    probe_env = profiles.profile_env(base, probe=True)
    assert probe_env["AGY_CLI_FORCE_FILE_TOKEN_STORAGE"] == "1"
    assert probe_env["AGY_CLI_DISABLE_AUTO_UPDATE"] == "true"
    assert "GEMINI_API_KEY" not in probe_env and "GOOGLE_API_KEY" not in probe_env
    assert "AGY_ADC_AUTH" not in probe_env


def test_parse_usage_reads_buckets_and_drops_sentinels():
    windows = profiles.parse_usage("log line\n" + SIGNED_IN_USAGE + "\n")
    by_id = {w.id: w for w in windows}
    assert set(by_id) == {"gemini-5h", "gemini-weekly", "3p-5h"}
    assert by_id["gemini-5h"].label == "Gemini · 5-hour"
    assert by_id["gemini-5h"].remaining_percent == 52.0
    assert by_id["gemini-5h"].resets_at == "2099-01-01T05:00:00Z"
    assert by_id["gemini-weekly"].label == "Gemini · Weekly"
    assert by_id["3p-5h"].resets_at is None


def test_usage_displays_zero_percent_and_finite_counts_from_multiline_json(home, monkeypatch, capsys):
    profiles.create_profile("work")
    doc = json.loads(SIGNED_IN_USAGE)
    doc["command"]["data"]["groups"] = [{"buckets": [
        {"id": "exhausted-percent", "remaining_fraction": 0},
        {"id": "exhausted-count", "remaining_amount": 0},
        {"id": "available-count", "remaining_amount": 12},
    ]}]
    runner = FakeAgy(usage_stdout="startup notice\n" + json.dumps(doc, indent=2))
    monkeypatch.setattr(profiles.subprocess, "run", runner)

    assert cli.main(["usage", "work"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[1].endswith("0.0% left")
    assert lines[2].endswith("0 left")
    assert lines[3].endswith("12 left")

    assert cli.main(["usage", "work", "--json"]) == 0
    windows = json.loads(capsys.readouterr().out)["usage"]["windows"]
    assert [(w["remaining_percent"], w["remaining_amount"]) for w in windows] == [
        (0.0, None), (None, 0), (None, 12),
    ]


@pytest.mark.parametrize("stdout", ["", "not json", '{"status": "ERROR"}',
                                    '{"status": "SUCCESS", "command": {"name": "other"}}'])
def test_parse_usage_without_envelope_is_none(stdout):
    assert profiles.parse_usage(stdout) is None


def test_fetch_usage_runs_only_the_agy_usage_subcommand(home):
    profiles.create_profile("work")
    fake = FakeAgy()
    reading = profiles.fetch_usage("work", "agy", fake)
    assert reading.status == "ok" and len(reading.windows) == 3
    argv, kwargs = fake.usage_calls[0]
    assert argv == ["agy", "--app_data_dir=agy-swap/profiles/work", "usage", "--json"]
    assert kwargs["stdin"] is subprocess.DEVNULL
    assert kwargs["env"]["AGY_CLI_FORCE_FILE_TOKEN_STORAGE"] == "1"
    assert "-p" not in argv and "--print" not in argv


def test_fetch_usage_signed_out(home):
    profiles.create_profile("work")
    fake = FakeAgy(usage_stdout="", usage_code=1, usage_stderr=(
        "Error: Please sign in to view account usage. Launch the CLI without arguments to sign in."))
    reading = profiles.fetch_usage("work", "agy", fake)
    assert reading.status == "signed_out"


def test_fetch_usage_omits_raw_errors_from_readings(home):
    profiles.create_profile("work")
    runner = FakeAgy(usage_code=2, usage_stderr="private authentication diagnostic")
    reading = profiles.usage_for("work", "agy", runner=runner)
    assert reading.status == "error" and reading.message == "agy usage failed: exit code 2"
    assert not profiles.state_path().exists()


def test_fetch_usage_refuses_agy_without_usage_subcommand(home):
    profiles.create_profile("work")
    fake = FakeAgy(version="1.5.21")
    reading = profiles.fetch_usage("work", "agy", fake)
    assert reading.status == "error" and "1.5.22" in reading.message
    assert fake.usage_calls == []


def test_fetch_usage_timeout_is_an_error_not_an_exception(home):
    profiles.create_profile("work")

    def runner(argv, **kwargs):
        if argv[1:] == ["--version"]:
            return subprocess.CompletedProcess(argv, 0, "1.5.22", "")
        raise subprocess.TimeoutExpired(argv, 1)

    assert profiles.fetch_usage("work", "agy", runner).status == "error"


def test_usage_is_cached_for_a_minute(home, monkeypatch):
    profiles.create_profile("work")
    fake = FakeAgy()
    profiles.usage_for("work", "agy", runner=fake)
    profiles.usage_for("work", "agy", runner=fake)
    assert len(fake.usage_calls) == 1
    profiles.usage_for("work", "agy", refresh=True, runner=fake)
    assert len(fake.usage_calls) == 2
    later = time.time() + profiles.USAGE_CACHE_SECONDS + 1
    monkeypatch.setattr(profiles.time, "time", lambda: later)
    profiles.usage_for("work", "agy", runner=fake)
    assert len(fake.usage_calls) == 3


def test_confirmed_sign_out_invalidates_previous_quota(home):
    profiles.create_profile("work")
    signed_out = FakeAgy(usage_code=1, usage_stderr="Please sign in")
    assert profiles.usage_for("work", "agy", runner=FakeAgy()).status == "ok"
    assert profiles.usage_for("work", "agy", refresh=True, runner=signed_out).status == "signed_out"
    assert profiles.usage_for("work", "agy", runner=signed_out).status == "signed_out"
    assert len(signed_out.usage_calls) == 1


def test_older_inflight_success_does_not_replace_quota_after_relogin(home, monkeypatch):
    profiles.create_profile("work")
    success = FakeAgy()
    signed_out = FakeAgy(usage_code=1, usage_stderr="Please sign in")
    now = time.time()
    monkeypatch.setattr(profiles.time, "time", lambda: now)

    def run(argv, **kwargs):
        if "usage" in argv:
            monkeypatch.setattr(profiles.time, "time", lambda: now + 1)
            profiles.clear_usage("work")
            assert profiles.usage_for("work", "agy", refresh=True, runner=signed_out) is None
            with pytest.raises(profiles.AgySwapError, match="quota check is running"):
                profiles.remove_profile("work")
        return success(argv, **kwargs)

    assert profiles.usage_for("work", "agy", runner=run) is None
    assert profiles.usage_for("work", "agy", runner=signed_out).status == "signed_out"
    assert len(signed_out.usage_calls) == 1


def test_quota_cache_only_records_readings_and_fetch_state(home):
    profiles.create_profile("work")
    profiles.set_default("work")
    profiles.usage_for("work", "agy", runner=FakeAgy())
    assert profiles.load_state() == {"default": "work"}
    identity = ("work", profiles.profile_instance("work", profiles.load_state()))
    entry = profiles.quota_store().entries({"work": identity})["work"]
    assert set(entry.last_good) == {"status", "checked_at", "windows", "message"}


def test_remove_profile_clears_default_and_cache(home):
    profiles.create_profile("work")
    profiles.set_default("work")
    profiles.usage_for("work", "agy", runner=FakeAgy())
    profiles.remove_profile("work")
    assert profiles.list_profiles() == []
    assert profiles.default_profile() is None
    assert profiles.cached_usage("work") is None


def test_existing_quota_cache_survives_upgrade(home):
    profiles.create_profile("work")
    runner = FakeAgy()
    legacy = profiles.fetch_usage("work", "agy", runner).to_dict()
    profiles.save_state({"default": "work", "usage": {"work": legacy}})
    assert profiles.usage_for("work", "agy", runner=runner).to_dict() == legacy
    assert len(runner.usage_calls) == 1


def test_cli_list_json(home, monkeypatch, capsys):
    profiles.create_profile("work")
    profiles.create_profile("home")
    profiles.set_default("work")
    monkeypatch.setattr(profiles.subprocess, "run", FakeAgy())
    assert cli.main(["list", "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["default"] == "work"
    assert [p["name"] for p in out["profiles"]] == ["home", "work"]
    assert out["profiles"][1]["usage"]["status"] == "ok"


def test_cli_list_text(home, monkeypatch, capsys):
    profiles.create_profile("work")
    profiles.set_default("work")
    monkeypatch.setattr(profiles.subprocess, "run", FakeAgy())
    assert cli.main(["list"]) == 0
    out = capsys.readouterr().out
    assert "1  work  [ACTIVE]" in out
    assert "Gemini · 5-hour" in out and "48%" in out


def test_cli_run_passes_arguments_to_agy_in_the_profile(home, monkeypatch):
    profiles.create_profile("work")
    profiles.set_default("work")
    seen = {}

    def call(argv, env):
        seen["argv"], seen["env"] = argv, env
        return 7

    monkeypatch.setattr(accounts.subprocess, "call", call)
    assert cli.main(["run", "--", "-p", "hello"]) == 7
    assert seen["argv"] == [sys.executable, "--app_data_dir=agy-swap/profiles/work", "-p", "hello"]
    assert seen["env"]["AGY_CLI_FORCE_FILE_TOKEN_STORAGE"] == "1"
    assert cli.main(["run", "--profile", "work", "usage", "--json"]) == 7
    assert seen["argv"][1:] == ["--app_data_dir=agy-swap/profiles/work", "usage", "--json"]


def test_cli_run_unknown_profile_fails(home, capsys):
    assert cli.main(["run", "-P", "nope"]) == 2
    assert "no profile named" in capsys.readouterr().err


def test_cli_run_rejects_an_agy_data_directory_override(home, capsys):
    profiles.create_profile("work")
    profiles.set_default("work")
    assert cli.main(["run", "--", "--app_data_dir=agy-swap/profiles/personal"]) == 2
    assert "select an agyswap profile" in capsys.readouterr().err


def test_cli_login_clears_the_previous_reading(home, monkeypatch):
    profiles.create_profile("work")
    profiles.usage_for("work", "agy", runner=FakeAgy())
    monkeypatch.setattr(accounts.subprocess, "call", lambda *args, **kwargs: 0)
    assert cli.main(["login", "work"]) == 0
    assert profiles.default_profile() == "work"
    assert profiles.cached_usage("work") is None


def test_cli_login_does_not_create_profile_if_agy_is_missing(home, monkeypatch, capsys):
    monkeypatch.setenv("AGY_SWAP_AGY", str(home / "missing-agy"))
    assert cli.main(["login", "work"]) == 2
    assert "does not point to an executable" in capsys.readouterr().err
    assert profiles.list_profiles() == []


def _send_status_line(argv, env, payload):
    settings = json.loads(argv[argv.index("--settings") + 1])
    assert settings["statusLine"]["stack_with_default"] is True
    result = subprocess.run(
        settings["statusLine"]["command"], shell=True, env=env,
        input=json.dumps(payload), text=True, capture_output=True, check=True,
    )
    assert not result.stdout and not result.stderr


def test_login_saves_reported_email_on_existing_slot_and_preserves_alias(home, monkeypatch):
    original = accounts.prepare_login(None, "work", 1)

    def call(argv, env):
        assert argv[1] == f"--app_data_dir=agy-swap/profiles/{original.name}"
        _send_status_line(argv, env, {"email": "Work@Example.com", "conversation_title": "private"})
        return 0

    monkeypatch.setattr(accounts.subprocess, "call", call)
    assert cli.main(["login", "1"]) == 0
    assert accounts.resolve("work@example.com") == accounts.resolve("work")
    row, = AgySwitcher().accounts_snapshot(fetch=set()).accounts
    assert (row.org_uuid, row.alias, row.email) == (original.name, "work", "work@example.com")
    assert "private" not in profiles.state_path().read_text(encoding="utf-8")


def test_login_preserves_saved_label_when_hook_has_no_email(home, monkeypatch):
    original = accounts.prepare_login("work", None, None, "work@example.com")

    def call(argv, env):
        _send_status_line(argv, env, {"email": "invalid\x1b@example.com"})
        _send_status_line(argv, env, {"agent_state": "authenticating"})
        return 130

    monkeypatch.setattr(accounts.subprocess, "call", call)
    assert cli.main(["login", "work"]) == 130
    assert accounts.resolve("work") == original


def test_explicit_email_and_newer_login_take_precedence_over_a_pending_capture(home, monkeypatch):
    accounts.prepare_login("work", None, None)

    def call(argv, env):
        if "--settings" in argv:
            _send_status_line(argv, env, {"email": "older@example.com"})
            assert cli.main(["login", "1", "--email", "newer@example.com"]) == 0
        else:
            assert "AGYSWAP_EMAIL_CAPTURE" not in env
        return 0

    monkeypatch.setattr(accounts.subprocess, "call", call)
    assert cli.main(["login", "1"]) == 0
    assert accounts.resolve("1").label == "newer@example.com"


def test_shared_email_can_be_displayed_but_requires_distinct_selectors(home, monkeypatch, capsys):
    def call(argv, env):
        _send_status_line(argv, env, {"email": "shared@example.com"})
        return 0

    monkeypatch.setattr(accounts.subprocess, "call", call)
    assert cli.main(["login", "--alias", "work"]) == 0
    assert cli.main(["login", "--alias", "personal"]) == 0
    assert [row.label for row in accounts.roster()] == ["shared@example.com", "shared@example.com"]
    assert cli.main(["switch", "shared@example.com"]) == 2
    assert "choose slot:1, slot:2 or use an alias" in capsys.readouterr().err
    assert cli.main(["switch", "slot:2"]) == 0


def test_cli_remove_requires_yes_without_a_terminal(home, monkeypatch):
    profiles.create_profile("work")
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: False, raising=False)
    assert cli.main(["remove", "work"]) == 2
    assert profiles.list_profiles() == ["work"]
    assert cli.main(["remove", "work", "--yes"]) == 0
    assert profiles.list_profiles() == []


def test_numbered_accounts_keep_their_profiles_when_switched_or_moved(home, monkeypatch, capsys):
    opened = []

    def launch(argv, env):
        opened.append(argv[1:])
        return 0

    monkeypatch.setattr(accounts.subprocess, "call", launch)
    assert cli.main(["login", "--alias", "work", "--email", "work@example.com"]) == 0
    assert cli.main(["login", "--alias", "personal", "--slot", "3"]) == 0
    work = accounts.resolve("work").name
    personal = accounts.resolve("personal").name
    assert work != personal
    assert cli.main(["switch", "3"]) == 0
    assert profiles.default_profile() == personal
    assert cli.main(["swap", "work@example.com", "personal"]) == 0
    assert cli.main(["move", "work", "2"]) == 0
    assert accounts.resolve("2").name == work
    assert accounts.resolve("1").name == personal
    assert cli.main(["disable", "personal"]) == 0
    assert cli.main(["switch"]) == 0
    assert profiles.default_profile() == work
    assert cli.main(["run", "personal", "--", "--resume"]) == 0
    assert opened[-1] == [f"--app_data_dir=agy-swap/profiles/{personal}", "--resume"]
    capsys.readouterr()
    assert cli.main(["status", "--no-usage", "--json"]) == 0
    status = json.loads(capsys.readouterr().out)
    assert status["active"] == 2 and status["account"]["alias"] == "work"


def test_legacy_named_profiles_keep_slots_and_directory_bindings(home, monkeypatch):
    profiles.create_profile("personal")
    profiles.create_profile("work")
    folder = home / "project"
    child = folder / "subdir"
    child.mkdir(parents=True)
    assert cli.main(["map", "work", str(folder)]) == 0
    assert cli.main(["remove", "1", "--yes"]) == 0
    assert accounts.resolve("2").name == "work"
    assert cli.main(["move", "2", "4"]) == 0
    monkeypatch.chdir(child)
    assert accounts.run_account(None).number == 4
    assert cli.main(["remove", "4", "--yes"]) == 0
    assert accounts.mapping_store().all() == {}


def test_legacy_numeric_name_must_be_disambiguated_before_removal(home, capsys):
    profiles.create_profile("2")
    profiles.create_profile("work")
    assert cli.main(["remove", "2", "--yes"]) == 2
    assert "use slot:2 or profile:2" in capsys.readouterr().err
    assert profiles.list_profiles() == ["2", "work"]
    assert cli.main(["remove", "profile:2", "--yes"]) == 0
    assert accounts.resolve("slot:2").name == "work"


def test_stale_removal_cannot_delete_a_replacement_profile(home):
    first = accounts.prepare_login("work", None, None, "old@example.com")
    accounts.remove(first)
    replacement = accounts.prepare_login("work", None, None, "new@example.com")
    with pytest.raises(profiles.AgySwapError, match="profile changed"):
        accounts.remove(first)
    assert accounts.resolve("new@example.com") == replacement
    assert profiles.profile_path("work").is_dir()


def test_quota_check_and_profile_removal_exclude_each_other(home):
    account = accounts.prepare_login("work", None, None)
    fake = FakeAgy()

    def run(argv, **kwargs):
        if "usage" in argv:
            with pytest.raises(profiles.AgySwapError, match="quota check is running"):
                accounts.remove(account)
        return fake(argv, **kwargs)

    assert profiles.usage_for("work", "agy", runner=run).status == "ok"
    accounts.remove(account)
    assert profiles.usage_for("work", "agy", refresh=True, runner=fake) is None
    assert len(fake.usage_calls) == 1
    assert not profiles.profile_path("work").exists()


def test_failed_removal_keeps_directory_mapping(home, monkeypatch):
    account = accounts.prepare_login("work", None, None)
    accounts.set_mapping("work", str(home))

    def fail(_path):
        raise PermissionError("profile is in use")

    monkeypatch.setattr(profiles.shutil, "rmtree", fail)
    with pytest.raises(PermissionError):
        accounts.remove(account)
    assert accounts.mapping_store().get(home)["email"] == "work"
    assert profiles.profile_path("work").is_dir()


def test_stale_directory_binding_cannot_select_a_replacement_profile(home, monkeypatch, capsys):
    original = accounts.prepare_login("work", None, None, "old@example.com")
    personal = accounts.prepare_login("personal", None, None)
    project = home / "project"
    project.mkdir()
    accounts.set_mapping("work", str(project))
    accounts.set_mapping("personal", str(home))
    (profiles.root_dir() / "cache").touch()
    with pytest.raises(FileExistsError):
        accounts.remove(original)
    assert not profiles.profile_path("work").exists()
    replacement = accounts.prepare_login("work", None, None, "replacement@example.com")
    accounts.switch("work")
    monkeypatch.chdir(project)
    assert accounts.mapping_store().get(project)["organizationUuid"] != replacement.instance
    assert accounts.run_account(None) == personal
    assert cli.main(["map"]) == 0
    assert "replacement@example.com" not in capsys.readouterr().out


def test_watch_and_list_share_quota_cache_and_manual_refresh(home, monkeypatch):
    from agy_swap.collection import AgySnapshotSource

    profiles.create_profile("work")
    runner = FakeAgy()
    monkeypatch.setattr(profiles.subprocess, "run", runner)
    source = AgySwitcher()
    assert source.accounts_snapshot(fetch=set()).accounts[0].usage.last_good is None
    assert len(runner.usage_calls) == 0
    assert collect(["work"])["work"].status == "ok"
    entry = source.accounts_snapshot().accounts[0].usage
    assert entry.last_good["scoped"][0]["pct"] == 48.0
    snapshot_source = AgySnapshotSource(source)
    snapshot_source.take(full=True, store_only=True)
    assert len(runner.usage_calls) == 1
    assert collect(["work"], refresh=True)["work"].status == "ok"
    assert len(runner.usage_calls) == 2


def test_monitor_checks_each_unread_profile_once(home, monkeypatch):
    from agy_swap.collection import AgySnapshotSource

    profiles.create_profile("work")
    profiles.create_profile("home")
    runner = FakeAgy()
    monkeypatch.setattr(profiles.subprocess, "run", runner)
    assert collect(["work"])["work"].status == "ok"
    source = AgySnapshotSource(AgySwitcher())
    rows = {acc.org_uuid: acc.usage for acc in source.take(store_only=True).accounts}
    assert rows["home"].last_good is None
    assert len(runner.usage_calls) == 1
    rows = {acc.org_uuid: acc.usage for acc in source.take().accounts}
    assert rows["home"].last_good["scoped"][0]["pct"] == 48.0
    assert len(runner.usage_calls) == 2
    profiles.clear_usage("home")
    source.take()
    assert len(runner.usage_calls) == 2


def test_relogin_invalidates_an_open_watch_snapshot(home, monkeypatch):
    from agy_swap._core.snapshot_source import SnapshotSource

    profiles.create_profile("work")
    monkeypatch.setattr(profiles.subprocess, "run", FakeAgy())
    source = SnapshotSource(AgySwitcher())
    assert source.take().accounts[0].usage.last_good is not None
    profiles.clear_usage("work")
    monkeypatch.setattr(profiles.subprocess, "run", FakeAgy(usage_code=2))
    usage = source.take().accounts[0].usage
    assert usage.last_good is None
    assert usage.last_error == "agy usage failed: exit code 2"


def test_compact_summary_prefers_live_quota_windows():
    now = time.time()
    reading = profiles.UsageReading("ok", now, [
        profiles.UsageWindow("expired", "Old window", "5h", 0, "2000-01-02T00:00:00Z"),
        profiles.UsageWindow("current", "Current window", "5h", 52, "2099-01-01T00:00:00Z"),
    ])
    assert usage_entry(reading, 1, now).last_good["summary"]["five_hour"]["pct"] == 48


def test_terminal_list_uses_cswap_bars(home, monkeypatch, capsys):
    profiles.create_profile("work")
    profiles.set_default("work")
    monkeypatch.setattr(profiles.subprocess, "run", FakeAgy())
    monkeypatch.setattr(cli.printer, "stdout_is_terminal", lambda: True)
    assert cli.main(["list"]) == 0
    output = capsys.readouterr().out
    assert "├ Gemini · 5-hour" in output
    assert "━━" in output and "48%" in output


@pytest.mark.asyncio
async def test_watch_opens_on_saved_quota_and_checks_every_account(home, monkeypatch):
    from agy_swap.tui import AgySwapApp

    old = time.time() - profiles.USAGE_CACHE_SECONDS - 1
    with monkeypatch.context() as clock:
        clock.setattr(profiles.time, "time", lambda: old)
        for name in ("personal", "work"):
            profiles.create_profile(name)
            profiles.usage_for(name, "agy", runner=FakeAgy())
    profiles.set_default("work")
    release_work, work_started = Event(), Event()
    release_personal, personal_started = Event(), Event()
    runner = FakeAgy(usage_stdout=SIGNED_IN_USAGE.replace("0.52", "0.68"))

    def run(argv, **kwargs):
        if argv[1].endswith("/work"):
            work_started.set()
            assert release_work.wait(10)
        elif argv[1].endswith("/personal"):
            personal_started.set()
            assert release_personal.wait(10)
        return runner(argv, **kwargs)

    def values(app):
        return {row.email: row.usage.last_good["summary"]["five_hour"]["pct"]
                for row in app.snapshot.accounts}

    monkeypatch.setattr(profiles.subprocess, "run", run)
    app = AgySwapApp(AgySwitcher(), start="watch")
    async with app.run_test(size=(110, 30)) as pilot:
        try:
            assert await asyncio.to_thread(work_started.wait, 5)
            assert await asyncio.to_thread(personal_started.wait, 5)
            await pilot.pause()
            assert values(app) == {"personal": 48.0, "work": 48.0}
            release_work.set()
            for _ in range(50):
                await pilot.pause(0.05)
                if values(app)["work"] == 32.0:
                    break
            assert values(app) == {"personal": 48.0, "work": 32.0}
            assert app._normal_refreshing
        finally:
            release_work.set()
            release_personal.set()
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert values(app) == {"personal": 32.0, "work": 32.0}
        checks = len(runner.usage_calls)
        app.request_refresh()
        await app.workers.wait_for_complete()
        assert len(runner.usage_calls) == checks
        assert sum(argv[1:] == ["--version"] for argv, _ in runner.calls) == 1


@pytest.mark.asyncio
async def test_watch_uses_shared_cards_and_switches_in_place(home, monkeypatch):
    from agy_swap._core.tui.dashboard import WatchScreen
    from agy_swap._core.tui.widgets import AccountCard
    from agy_swap.tui import AgySwapApp

    profiles.create_profile("work")
    profiles.create_profile("personal")
    profiles.set_default("personal")
    runner = FakeAgy()
    monkeypatch.setattr(profiles.subprocess, "run", runner)
    app = AgySwapApp(AgySwitcher(), start="watch")
    async with app.run_test(size=(110, 30)) as pilot:
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert isinstance(app.screen, WatchScreen)
        assert app.screen.active_bindings["f"].binding.show
        cards = list(app.screen.query(AccountCard))
        assert len(cards) == 2
        assert "48%" in cards[0].render().plain
        assert len(runner.usage_calls) == 2
        runner.usage_stdout = SIGNED_IN_USAGE.replace("0.52", "0.68")
        await pilot.press("f")
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert len(runner.usage_calls) == 4
        assert "Gemini · 5-hour" in app.screen.query(AccountCard).first().render().plain
        assert "32%" in app.screen.query(AccountCard).first().render().plain
        await pilot.press("s", "down", "enter")
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert profiles.default_profile() == "work"
        assert isinstance(app.screen, WatchScreen)


@pytest.mark.asyncio
async def test_open_dashboard_menu_keeps_the_displayed_profile_after_a_move(home, monkeypatch):
    from agy_swap.tui import AgySwapApp

    profiles.create_profile("personal")
    profiles.create_profile("work")
    monkeypatch.setattr(profiles.subprocess, "run", FakeAgy())
    app = AgySwapApp(AgySwitcher())
    async with app.run_test(size=(110, 30)) as pilot:
        await app.workers.wait_for_complete()
        await pilot.pause()
        await app.screen._dispatch("disable-menu")
        accounts.reorder("work", "1")
        app.request_refresh()
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert app.snapshot.accounts[0].email == "work"
        await pilot.press("enter")
        await app.workers.wait_for_complete()
        assert accounts.resolve("personal").disabled
        assert not accounts.resolve("work").disabled


def test_native_menu_shares_usage_and_manual_rotation(home, monkeypatch, capsys):
    from types import SimpleNamespace

    from agy_swap._core import menubar

    profiles.create_profile("work")
    profiles.create_profile("personal")
    profiles.set_default("personal")
    for name in ("work", "personal"):
        profiles.usage_for(name, "agy", runner=FakeAgy())
    runner = FakeAgy()
    monkeypatch.setattr(profiles.subprocess, "run", runner)
    menus = []

    class FakeApp:
        def __init__(self, _name, quit_button=None):
            self.menu = []

        def run(self):
            self.on_sync_tick(None)
            menus.append(self)

    class FakeMenuItem:
        def __init__(self, title, callback=None):
            self.title = title
            self.callback = callback
            self.items = []

        def add(self, item):
            self.items.append(item)

    class DirectThread:
        def __init__(self, target, args, daemon):
            self.target, self.args = target, args

        def start(self):
            self.target(*self.args)

    monkeypatch.setitem(sys.modules, "rumps", SimpleNamespace(
        App=FakeApp, MenuItem=FakeMenuItem,
        Timer=lambda *args: SimpleNamespace(start=lambda: None),
        rumps=SimpleNamespace(NSApp=object()),
    ))
    monkeypatch.setitem(sys.modules, "AppKit", SimpleNamespace(
        NSApplication=SimpleNamespace(sharedApplication=lambda: SimpleNamespace(setActivationPolicy_=lambda _: None)),
        NSApplicationActivationPolicyAccessory=1,
    ))
    monkeypatch.setitem(sys.modules, "agy_swap._core.update_check", None)
    monkeypatch.setattr(sys, "_framework", "Python", raising=False)
    monkeypatch.setattr(menubar.platform, "mac_ver", lambda: ("26.0", (), ""))
    monkeypatch.setattr(menubar, "threading", SimpleNamespace(Thread=DirectThread, Lock=menubar.threading.Lock))
    with monkeypatch.context() as platform_patch:
        platform_patch.setattr(sys, "platform", "darwin")
        assert cli.main(["menubar"]) == 0
    assert "plana-agyswap[menubar]" in capsys.readouterr().err
    menu = menus[0]
    items = {item.title: item for item in menu.menu if item is not None}
    assert any("Gemini · 5-hour 48%" in item for item in items)
    assert "48%" in menu.title
    assert any(title.startswith("Manual switching") for title in items)
    assert "Switch to best" not in items
    assert [item.title for item in items["Add account"].items] == ["Sign in to another account…"]
    menu.on_refresh_tick(None)
    assert runner.calls == []
    runner.usage_stdout = SIGNED_IN_USAGE.replace("0.52", "0.68")
    items["Refresh now"].callback(None)
    menu.on_sync_tick(None)
    assert len(runner.usage_calls) == 2
    assert "32%" in menu.title
    items["Rotate to next"].callback(None)
    assert profiles.default_profile() == "work"
    work = next(item for title, item in items.items() if title.startswith("2  work"))
    accounts.switch("personal")
    accounts.reorder("work", "1")
    work.callback(None)
    assert profiles.default_profile() == "work"
    assert len(runner.usage_calls) == 2


def test_format_reset():
    from datetime import datetime, timezone

    now = datetime(2026, 1, 1, tzinfo=timezone.utc)
    assert cli._format_reset("2026-01-01T01:52:00Z", now) == "resets in 1h 52m"
    assert cli._format_reset("2026-01-04T05:00:00Z", now) == "resets in 3d 5h"
    assert cli._format_reset(None, now) == ""
