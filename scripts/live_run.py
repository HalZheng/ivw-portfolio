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
          (push or rendered dry-run message). Stops if preflight is blocked.

All results are logged under ``out/logs/<role>-<date>.log`` and JSON under
``out/logs/<role>-<date>.json`` so non-interactive schedulers keep an audit trail.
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
    morning = [*base, "morning", "--as-of", date]
    morning.extend(account if account else ["--all"])
    if args.deliver in {"chat", "none"}:
        morning.append("--dry-run")
    return [preflight, morning], date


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


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="IVW scheduled live runner")
    parser.add_argument("--role", choices=["daily", "morning"], required=True)
    parser.add_argument("--deliver", choices=["push", "chat", "none"], default="push")
    parser.add_argument("--account", help="single account id (default: all accounts)")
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

    for index, command in enumerate(commands):
        label = "ops" if args.role == "daily" else ("preflight" if index == 0 else "morning")
        code, stdout, stderr = _run(command)
        _append_log(log_path, label, command, code, stdout, stderr)
        try:
            parsed = json.loads(stdout) if stdout.strip() else None
        except json.JSONDecodeError:
            parsed = None
        results[label] = {"returncode": code, "result": parsed}
        if parsed is None and stdout.strip():
            results[label]["stdout"] = stdout
        if code != 0:
            if stderr.strip():
                print(stderr.rstrip(), file=sys.stderr)
            if stdout.strip():
                print(stdout.rstrip())
            json_path.parent.mkdir(parents=True, exist_ok=True)
            json_path.write_text(json.dumps(results, ensure_ascii=False, indent=2) + "\n",
                                 encoding="utf-8")
            return code
        if args.role == "morning" and index == 0 and isinstance(parsed, dict):
            status = parsed.get("status")
            if status == "not_session":
                results["stopped"] = "not_session"
                json_path.parent.mkdir(parents=True, exist_ok=True)
                json_path.write_text(json.dumps(results, ensure_ascii=False, indent=2) + "\n",
                                     encoding="utf-8")
                print(stdout.rstrip())
                return 0
            if status == "blocked":
                results["stopped"] = "preflight_blocked"
                json_path.parent.mkdir(parents=True, exist_ok=True)
                json_path.write_text(json.dumps(results, ensure_ascii=False, indent=2) + "\n",
                                     encoding="utf-8")
                print(stdout.rstrip())
                return 1
    json_path.parent.mkdir(parents=True, exist_ok=True)
    json_path.write_text(json.dumps(results, ensure_ascii=False, indent=2) + "\n",
                         encoding="utf-8")
    last = results.get("morning") or results.get("ops") or {}
    if isinstance(last, dict) and last.get("result") is not None:
        print(json.dumps(last["result"], ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
