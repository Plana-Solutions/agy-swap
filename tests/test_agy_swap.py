"""Tests for the Antigravity profile switcher (``agy_swap``).

``agy`` is never run: every call goes through a fake runner that records the
argv and environment and answers like agy 1.5.22 does.
"""

from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path

import pytest

from agy_swap import cli, profiles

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
    assert len(signed_out.usage_calls) == 2


def test_older_inflight_success_does_not_replace_sign_out(home, monkeypatch):
    profiles.create_profile("work")
    success = FakeAgy()
    signed_out = FakeAgy(usage_code=1, usage_stderr="Please sign in")
    now = time.time()
    monkeypatch.setattr(profiles.time, "time", lambda: now)

    def run(argv, **kwargs):
        if "usage" in argv:
            monkeypatch.setattr(profiles.time, "time", lambda: now + 1)
            profiles.usage_for("work", "agy", refresh=True, runner=signed_out)
        return success(argv, **kwargs)

    assert profiles.usage_for("work", "agy", runner=run).status == "ok"
    assert profiles.usage_for("work", "agy", runner=signed_out).status == "signed_out"
    assert len(signed_out.usage_calls) == 2


def test_state_never_holds_more_than_readings_and_default(home):
    profiles.create_profile("work")
    profiles.set_default("work")
    profiles.usage_for("work", "agy", runner=FakeAgy())
    state = json.loads(profiles.state_path().read_text())
    assert set(state) == {"default", "usage"}
    assert set(state["usage"]["work"]) == {"status", "checked_at", "windows", "message"}


def test_remove_profile_clears_default_and_cache(home):
    profiles.create_profile("work")
    profiles.set_default("work")
    profiles.usage_for("work", "agy", runner=FakeAgy())
    profiles.remove_profile("work")
    assert profiles.list_profiles() == []
    assert profiles.default_profile() is None
    assert "work" not in profiles.load_state().get("usage", {})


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
    assert "* work" in out
    assert "Gemini · 5-hour" in out and "52.0% left" in out


def test_cli_run_passes_arguments_to_agy_in_the_profile(home, monkeypatch):
    profiles.create_profile("work")
    profiles.set_default("work")
    seen = {}

    def call(argv, env):
        seen["argv"], seen["env"] = argv, env
        return 7

    monkeypatch.setattr(cli.subprocess, "call", call)
    assert cli.main(["run", "--", "-p", "hello"]) == 7
    assert seen["argv"] == [sys.executable, "--app_data_dir=agy-swap/profiles/work", "-p", "hello"]
    assert seen["env"]["AGY_CLI_FORCE_FILE_TOKEN_STORAGE"] == "1"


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
    monkeypatch.setattr(cli.subprocess, "call", lambda *args, **kwargs: 0)
    assert cli.main(["login", "work"]) == 0
    assert profiles.default_profile() == "work"
    assert profiles.cached_usage("work") is None


def test_cli_login_does_not_create_profile_if_agy_is_missing(home, monkeypatch, capsys):
    monkeypatch.setenv("AGY_SWAP_AGY", str(home / "missing-agy"))
    assert cli.main(["login", "work"]) == 2
    assert "does not point to an executable" in capsys.readouterr().err
    assert profiles.list_profiles() == []


def test_cli_remove_requires_yes_without_a_terminal(home, monkeypatch):
    profiles.create_profile("work")
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: False, raising=False)
    assert cli.main(["remove", "work"]) == 2
    assert profiles.list_profiles() == ["work"]
    assert cli.main(["remove", "work", "--yes"]) == 0
    assert profiles.list_profiles() == []


def test_format_reset():
    from datetime import datetime, timezone

    now = datetime(2026, 1, 1, tzinfo=timezone.utc)
    assert cli._format_reset("2026-01-01T01:52:00Z", now) == "resets in 1h 52m"
    assert cli._format_reset("2026-01-04T05:00:00Z", now) == "resets in 3d 5h"
    assert cli._format_reset(None, now) == ""
