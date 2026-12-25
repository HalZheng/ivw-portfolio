#!/usr/bin/env python3
"""Cross-platform scheduled runner for IVW live accounts (stdlib only).

Examples (Windows Task Scheduler / cron / cloud VM):
  python scripts/live_run.py --role daily --deliver push --allow-missing
  python scripts/live_run.py --role morning --deliver push
  python scripts/live_run.py --role daily --deliver chat --account alpha

Roles:
  daily   after-close run: ``ivw ops`` (preflight -> sync/seed/quotes/snapshot ->
          plan/notify or rendered chat message).
  morning execution-day 09:00: ``ivw preflight --mode morning`` then ``ivw morning``
          per real account (the tracked demo account is skipped when other accounts
          exist). Stops if preflight is blocked or not a session.

When an auto ``git pull`` updated ``src/`` or ``pyproject.toml`` the CLI returns
``CODE_UPDATED_RESTART_REQUIRED``; this runner retries the same command once in a
fresh process so the new code is used. Logs and JSON results are written under
``out/logs/<role>-<date>.log|json``.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

SHANGHAI = ZoneInfo("Asia/Shanghai")


def _now() -> datetime:
    return datetime.now(SHANGHAI)


def _default_root() -> Path:
    return Path(__file__).resolve().parents[1]


def _discover_accounts(root: Path) -> list[str]:
    accounts_dir = root / "accounts"
    if not accounts_dir.is_dir():
        return []
    names = sorted(
        path.name for path in accounts_dir.iterdir()
        if path.is_dir() and (path / "account.yaml").exists()
    )
    if len(names) > 1:
        names = [name for name in names if name != "demo"]
    return names


def _build_commands(args: argparse.Namespace) -> tuple[list[list[str]], str]:
    root = Path(args.root).resolve()
    date = args.as_of or _now().date().isoformat()
    prefix = [args.ivw] if args.ivw else [sys.executable, "-m", "ivw"]
    base = [*prefix, "--root", str(root)]
    account = ["--account", args.account] if args.account else []
    if args.role == "daily":
        command = [*base, "ops", "--as-of", date, "--deliver", args.deliver,
                   "--code-policy", args.code_policy]
        if args.allow_missing:
            command.append("--allow-missing")
        if args.force:
            command.append("--force")
        command.extend(account)
        return [command], date
    preflight = [*base, "preflight", "--mode", "morning", "--code-policy", args.code_policy]
    preflight.extend(account)
    targets = [args.account] if args.account else _discover_accounts(root)
    morning_commands: list[list[str]] = []
    if targets:
        for target in targets:
            command = [*base, "morning", "--as-of", date, "--account", target]
            if args.deliver in {"chat", "none"}:
                command.append("--dry-run")
            morning_commands.append(command)
    else:
        command = [*base, "morning", "--as-of", date, "--all"]
        if args.deliver in {"chat", "none"}:
            command.append("--dry-run")
        morning_commands.append(command)
    return [preflight, *morning_commands], date


def _append_log(path: Path, title: str, command: list[str], returncode: int,
                stdout: str, stderr: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        f"[{_now().isoformat(timespec='seconds')}] {title}",
        "command: " + " ".join(command),
        f"returncode: {returncode}",
    ]
    if stdout.strip():
        lines.extend(["stdout:", stdout.rstrip()])
    if stderr.strip():
        lines.extend(["stderr:", stderr.rstrip()])
    with path.open("a", encoding="utf-8") as handle:
        handle.write("\n".join(lines) + "\n\n")


def _run(command: list[str]) -> tuple[int, str, str]:
    proc = subprocess.run(command, capture_output=True, text=True, check=False)
    return proc.returncode, proc.stdout, proc.stderr


def _parse(stdout: str) -> object | None:
    if not stdout.strip():
        return None
    try:
        return json.loads(stdout)
    except json.JSONDecodeError:
        return None


def _needs_restart_retry(code: int, stdout: str, stderr: str) -> bool:
    return code != 0 and (
        "CODE_UPDATED_RESTART_REQUIRED" in (stdout or "")
        or "CODE_UPDATED_RESTART_REQUIRED" in (stderr or "")
    )


def _run_step(
    command: list[str], label: str, log_path: Path,
) -> tuple[int, str, str, object | None]:
    code, stdout, stderr = _run(command)
    _append_log(log_path, label, command, code, stdout, stderr)
    parsed = _parse(stdout)
    if _needs_restart_retry(code, stdout, stderr):
        _append_log(log_path, f"{label}:retry_after_code_update", command, code, stdout, stderr)
        code, stdout, stderr = _run(command)
        _append_log(log_path, label, command, code, stdout, stderr)
        parsed = _parse(stdout)
    return code, stdout, stderr, parsed


def _entry(command: list[str], code: int, stdout: str, parsed: object | None) -> dict:
    item: dict[str, object] = {"command": command, "returncode": code, "result": parsed}
    if parsed is None and stdout.strip():
        item["stdout"] = stdout
    return item


def _save_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="IVW scheduled live runner")
    parser.add_argument("--role", choices=["daily", "morning"], required=True)
    parser.add_argument("--deliver", choices=["push", "chat", "none"], default="push")
    parser.add_argument("--account", help="single account id (default: all real accounts)")
    parser.add_argument("--as-of", help="date override (default: today Asia/Shanghai)")
    parser.add_argument("--allow-missing", action="store_true", default=True,
                        help="pass --allow-missing to ops (default: on)")
    parser.add_argument("--no-allow-missing", dest="allow_missing", action="store_false")
    parser.add_argument("--code-policy", choices=["off", "check", "auto"], default="auto")
    parser.add_argument("--force", action="store_true",
                        help="chat delivery: re-emit run_due events for the date")
    parser.add_argument("--root", default=str(_default_root()))
    parser.add_argument("--ivw", help="override the ivw executable (default: python -m ivw)")
    parser.add_argument("--log-dir", help="default: <root>/out/logs")
    parser.add_argument("--print-command", action="store_true",
                        help="print planned commands as JSON and exit without running")
    args = parser.parse_args(argv)

    commands, date = _build_commands(args)
    if args.print_command:
        print(json.dumps({"date": date, "commands": commands}, ensure_ascii=False, indent=2))
        return 0

    log_dir = Path(args.log_dir) if args.log_dir else Path(args.root).resolve() / "out" / "logs"
    log_path = log_dir / f"{args.role}-{date}.log"
    json_path = log_dir / f"{args.role}-{date}.json"
    results: dict[str, object] = {"role": args.role, "date": date, "deliver": args.deliver}

    if args.role == "daily":
        command = commands[0]
        code, stdout, stderr, parsed = _run_step(command, "ops", log_path)
        results["ops"] = _entry(command, code, stdout, parsed)
        _save_json(json_path, results)
        if code != 0:
            if stderr.strip():
                print(stderr.rstrip(), file=sys.stderr)
            if stdout.strip():
                print(stdout.rstrip())
            return code
        if parsed is not None:
            print(json.dumps(parsed, ensure_ascii=False, indent=2))
        return 0

    preflight_command = commands[0]
    code, stdout, stderr, parsed = _run_step(preflight_command, "preflight", log_path)
    results["preflight"] = _entry(preflight_command, code, stdout, parsed)
    if code != 0:
        if stderr.strip():
            print(stderr.rstrip(), file=sys.stderr)
        if stdout.strip():
            print(stdout.rstrip())
        _save_json(json_path, results)
        return code
    status = parsed.get("status") if isinstance(parsed, dict) else None
    if status in {"not_session", "blocked"}:
        results["stopped"] = "not_session" if status == "not_session" else "preflight_blocked"
        _save_json(json_path, results)
        if stdout.strip():
            print(stdout.rstrip())
        return 0 if status == "not_session" else 1

    entries: list[dict] = []
    any_failed = False
    for command in commands[1:]:
        code, stdout, stderr, parsed = _run_step(command, "morning", log_path)
        entries.append(_entry(command, code, stdout, parsed))
        if code != 0:
            any_failed = True
            if stderr.strip():
                print(stderr.rstrip(), file=sys.stderr)
    results["morning"] = entries[0] if len(entries) == 1 else entries
    _save_json(json_path, results)
    for item in entries:
        result = item.get("result")
        if isinstance(result, dict):
            print(json.dumps(result, ensure_ascii=False, indent=2))
        elif item.get("stdout"):
            print(str(item["stdout"]).rstrip())
    return 1 if any_failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
