"""Scheduled runner script command construction (offline)."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "live_run.py"


def _print_commands(*args: str) -> dict:
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), *args, "--print-command"],
        capture_output=True, text=True, check=True,
    )
    return json.loads(proc.stdout)


def test_daily_commands_for_deliver_modes(tmp_path):
    root = str(tmp_path.resolve())
    push = _print_commands(
        "--role", "daily", "--deliver", "push", "--as-of", "2026-12-25",
        "--account", "alpha", "--root", root, "--ivw", "/venv/bin/ivw",
    )
    assert push["date"] == "2026-12-25"
    assert push["commands"] == [[
        "/venv/bin/ivw", "--root", root, "ops", "--as-of", "2026-12-25",
        "--deliver", "push", "--code-policy", "auto", "--allow-missing",
        "--account", "alpha",
    ]]
    chat = _print_commands(
        "--role", "daily", "--deliver", "chat", "--as-of", "2026-12-25",
        "--root", root, "--ivw", "/venv/bin/ivw", "--force",
        "--no-allow-missing", "--code-policy", "check",
    )
    assert chat["commands"][0][3:] == [
        "ops", "--as-of", "2026-12-25", "--deliver", "chat",
        "--code-policy", "check", "--force",
    ]


def test_morning_preflight_then_morning_commands(tmp_path):
    root = str(tmp_path.resolve())
    chat = _print_commands(
        "--role", "morning", "--deliver", "chat", "--as-of", "2026-02-02",
        "--account", "alpha", "--root", root, "--ivw", "/venv/bin/ivw",
    )
    preflight, morning = chat["commands"]
    assert preflight[3:] == [
        "preflight", "--mode", "morning", "--code-policy", "auto", "--account", "alpha",
    ]
    assert "--as-of" not in preflight
    assert morning[3:] == ["morning", "--as-of", "2026-02-02", "--account", "alpha", "--dry-run"]

    default_date = _print_commands(
        "--role", "morning", "--deliver", "push", "--root", root,
        "--ivw", "/venv/bin/ivw",
    )
    preflight, morning = default_date["commands"]
    assert "--as-of" not in preflight
    assert "--dry-run" not in morning
    assert "--all" in morning and "--as-of" in morning


def test_morning_enumerates_real_accounts_and_skips_demo(tmp_path):
    root = tmp_path.resolve()
    for account_id in ("alpha", "beta", "demo"):
        directory = root / "accounts" / account_id
        directory.mkdir(parents=True)
        (directory / "account.yaml").write_text(f"id: {account_id}\n", encoding="utf-8")
    out = _print_commands(
        "--role", "morning", "--deliver", "push", "--as-of", "2026-02-02",
        "--root", str(root), "--ivw", "/venv/bin/ivw",
    )
    commands = out["commands"]
    assert len(commands) == 3
    assert commands[0][3:] == ["preflight", "--mode", "morning", "--code-policy", "auto"]
    assert commands[1][3:] == ["morning", "--as-of", "2026-02-02", "--account", "alpha"]
    assert commands[2][3:] == ["morning", "--as-of", "2026-02-02", "--account", "beta"]
    assert all("demo" not in " ".join(command) for command in commands)


def test_restart_retry_detection():
    import importlib.util

    spec = importlib.util.spec_from_file_location("ivw_live_run", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module._needs_restart_retry(1, '{"blocked_code": "CODE_UPDATED_RESTART_REQUIRED"}', "")
    assert module._needs_restart_retry(1, "", "CODE_UPDATED_RESTART_REQUIRED: updated")
    assert not module._needs_restart_retry(0, '{"status": "ok"}', "")
    assert not module._needs_restart_retry(0, '{"blocked_code": "CODE_UPDATED_RESTART_REQUIRED"}', "")


def test_script_help_runs_offline():
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), "--help"],
        capture_output=True, text=True, check=False,
    )
    assert proc.returncode == 0
    assert "IVW scheduled live runner" in proc.stdout
