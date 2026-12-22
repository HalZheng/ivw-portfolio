"""Short-lived advisory file locks with stale-lock recovery.

A crash between ``touch`` and ``unlink`` must not leave a permanent lock: the
lock file carries a PID, creation time and unique token, and locks older than
the lease are reclaimed.  On POSIX a dead PID is reclaimed immediately; on
Windows the lease is the fallback because there is no portable liveness probe.
Reclaiming and releasing both verify the lock still holds the same payload,
so a slow process cannot delete a lock another process just re-created.
"""

from __future__ import annotations

import json
import os
import uuid
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Iterator

from .errors import fail

LOCK_STALE_SECONDS = 300


def _alive(pid: object) -> bool:
    if os.name != "posix" or not isinstance(pid, int) or pid <= 0:
        return True
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except (PermissionError, OSError):
        return True
    return True


def _read(lock: Path) -> str | None:
    try:
        return lock.read_text(encoding="utf-8")
    except OSError:
        return None


def _stale(lock: Path, stale_after: float, raw: str | None = None) -> bool:
    if raw is None:
        raw = _read(lock)
    try:
        parsed = json.loads(str(raw))
        created = datetime.fromisoformat(str(parsed["created_at"]))
        if created.tzinfo is None:
            created = created.astimezone()
        age = (datetime.now().astimezone() - created).total_seconds()
        return age > stale_after or not _alive(parsed.get("pid"))
    except (OSError, ValueError, KeyError, TypeError):
        try:
            return (datetime.now() - datetime.fromtimestamp(lock.stat().st_mtime)).total_seconds() > stale_after
        except OSError:
            return False


@contextmanager
def file_lock(
    path: str | Path,
    *,
    stale_after: float = LOCK_STALE_SECONDS,
    busy_code: str = "HOLDINGS_BUSY",
    busy_message: str = "another update is in progress",
) -> Iterator[None]:
    """Hold ``path`` as an exclusive lock, reclaiming expired locks."""
    lock = Path(path)
    lock.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps({
        "pid": os.getpid(),
        "created_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "token": uuid.uuid4().hex,
    })
    acquired = False
    for _ in range(3):
        try:
            handle = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            with os.fdopen(handle, "w", encoding="utf-8") as stream:
                stream.write(payload)
            acquired = True
            break
        except FileExistsError:
            raw = _read(lock)
            if raw is None:
                continue
            if not _stale(lock, stale_after, raw):
                fail(busy_code, busy_message)
            # Only delete the exact stale payload we inspected; if another
            # process already reclaimed and re-created the lock, retry.
            if _read(lock) != raw:
                continue
            try:
                lock.unlink(missing_ok=True)
            except OSError:
                continue
    if not acquired:
        fail(busy_code, busy_message)
    try:
        yield
    finally:
        if _read(lock) == payload:
            lock.unlink(missing_ok=True)
