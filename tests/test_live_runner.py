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


def test_script_help_runs_offline():
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), "--help"],
        capture_output=True, text=True, check=False,
    )
    assert proc.returncode == 0
    assert "IVW scheduled live runner" in proc.stdout
