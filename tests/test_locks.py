"""Advisory file lock recovery and ownership checks."""

from __future__ import annotations

import json
from datetime import datetime, timedelta

import pytest

from ivw.errors import InvVolError
from ivw.locks import file_lock


def test_lock_blocks_concurrent_holder(tmp_path):
    lock = tmp_path / "work.lock"
    with file_lock(lock):
        with pytest.raises(InvVolError) as error:
            with file_lock(lock):
                pass
        assert error.value.code == "HOLDINGS_BUSY"
    assert not lock.exists()


def test_stale_lock_is_reclaimed(tmp_path):
    lock = tmp_path / "work.lock"
    old = {
        "pid": 999999,
        "created_at": (datetime.now().astimezone() - timedelta(hours=1)).isoformat(timespec="seconds"),
        "token": "stale",
    }
    lock.write_text(json.dumps(old), encoding="utf-8")
    with file_lock(lock):
        assert json.loads(lock.read_text(encoding="utf-8"))["token"] != "stale"
    assert not lock.exists()


def test_release_does_not_remove_another_holders_lock(tmp_path):
    lock = tmp_path / "work.lock"
    replacement = json.dumps({
        "pid": 12345,
        "created_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "token": "other",
    })
    with file_lock(lock):
        lock.write_text(replacement, encoding="utf-8")
    assert lock.read_text(encoding="utf-8") == replacement
