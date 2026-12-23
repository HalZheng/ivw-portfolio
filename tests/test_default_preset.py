"""The default preset is the floor; a challenger must pass out-of-sample gates.

There is no exception clause: ``docs/default-preset.json`` cannot grant a preset
the default role while an external check is worse than the floor. Forward
observations adjudicate implementation fidelity and the drawdown bound, never
return significance (a ~0.9pp/yr edge is not detectable in 756 sessions).
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

from ivw.observe import CANDIDATES

ROOT = Path(__file__).resolve().parents[1]


def _load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _cells(line: str) -> list[str]:
    return [cell.strip().replace("*", "") for cell in line.strip().strip("|").split("|")]


def _candidates_rows() -> dict[str, dict[str, float]]:
    """Parse the current v4 summary table in docs/CANDIDATES.md."""
    text = (ROOT / "docs" / "CANDIDATES.md").read_text(encoding="utf-8")
    table = text.split("| 预设 | 红利腿 | 近期 v4 | 压力 v4 | 5 万 v4 | 年化 | 最大回撤 |", 1)[1]
    rows: dict[str, dict[str, float]] = {}
    started = False
    for line in table.splitlines():
        if not line.startswith("|"):
            if started:
                break
            continue
        started = True
        cells = _cells(line)
        match = re.search(r"^`([a-z0-9-]+)`", cells[0])
        if not match or "—" in cells[2]:
            continue
        rows[match.group(1)] = {
            "v4": float(cells[2]),
            "stress": float(cells[3]),
            "small_account": float(cells[4]),
        }
    return rows


def _window_row(window: str, preset: str) -> dict[str, float]:
    """Parse one row of the 2026-12-21 v4 table in docs/ASSET-ALTERNATIVES.md."""
    text = (ROOT / "docs" / "ASSET-ALTERNATIVES.md").read_text(encoding="utf-8")
    section = text.split("### 4.4", 1)[1]
    current = ""
    for line in section.splitlines():
        if not line.startswith("|") or "方案" in line:
            continue
        cells = _cells(line)
        if "2021-01" in cells[1]:
            current = "2021-01"
        elif "2020-09" in cells[1]:
            current = "2020-09"
        if not cells[0].startswith(f"`{preset}`") or current != window:
            continue
        return {"v4": float(cells[2]), "stress": float(cells[3]), "small_account": float(cells[4])}
    raise AssertionError(f"row not found for {preset} in window {window}")


def _observation_count(decision: dict) -> int | None:
    """Count forward observation records in the local ledger, or None when absent."""
    base = ROOT / decision["rule"]["prospective_ledger"]
    if not base.is_dir():
        return None
    return sum(
        1 for path in base.iterdir()
        if path.is_dir() and (path / "record.json").is_file()
    )


def test_default_preset_is_the_floor_and_no_exception_clause_exists():
    text = (ROOT / "docs" / "default-preset.json").read_text(encoding="utf-8")
    decision = json.loads(text)
    rule = decision["rule"]

    assert "exception" not in decision
    assert "exception" not in rule
    assert rule["exceptions_allowed"] is False
    assert decision["role"] == "floor"
    assert decision["default_preset"] == rule["floor_preset"]
    assert decision["default_preset"] in CANDIDATES
    # The default is the floor itself; a challenger could only replace it via a
    # recorded promotion that meets every requirement listed in promotion_requires.
    assert "promotion" not in decision
    assert (ROOT / "config" / "presets" / f"{decision['default_preset']}.yaml").is_file()


def test_floor_evidence_is_backed_by_documented_tables():
    decision = _load(ROOT / "docs" / "default-preset.json")
    floor = decision["rule"]["floor_preset"]
    evidence = decision["evidence"]["floor"]
    candidates = _candidates_rows()
    preset_results = _load(ROOT / "docs" / "preset-results.json")["presets"]

    for window, label in (
        ("2021-01-04..2026-11-30", "2021-01"),
        ("2020-09..2026-11-30", "2020-09"),
    ):
        row = evidence[window]
        documented = _window_row(label, floor)
        for field in ("v4", "stress", "small_account"):
            assert row[field] == documented[field]

    for field in ("v4", "stress", "small_account"):
        assert evidence["2021-01-04..2026-11-30"][field] == candidates[floor][field]
    assert candidates[floor]["v4"] == preset_results[floor]["v4"]


def test_rejected_challengers_are_backed_by_external_results():
    decision = _load(ROOT / "docs" / "default-preset.json")
    rule = decision["rule"]
    external = _load((ROOT / "docs" / rule["external_results"]).resolve())
    floor = rule["external_baseline"]

    assert floor == decision["default_preset"]
    assert external["consistency"]["baseline"] == floor
    assert rule["external_checks"] == list(external["cross_market"])
    requirements = rule["promotion_requires"]
    assert requirements["prospective_observations_min"] == 756
    assert requirements["independent_pre_window_sessions_min"] == 756
    assert requirements["external_not_worse_on_all_checks"] is True
    assert requirements["neighbour_parameters_keep_sign"] is True

    rejected = decision["rejected_challengers"]
    assert rejected, "the downgraded guard-cash-4 must stay recorded, not deleted"
    for preset, record in rejected.items():
        assert preset != decision["default_preset"]
        deltas = {}
        for check in rule["external_checks"]:
            table = external["cross_market"][check]
            deltas[check] = round(table[preset] - table[floor], 2)
        assert record["external_delta_vs_floor"] == deltas
        if any(value < 0 for value in deltas.values()):
            assert "external_not_worse_on_all_checks" in record["failed_requirements"]
        if record["in_sample_v4"]["2021-01-04..2026-11-30"] != _window_row(
            "2021-01", preset
        )["v4"]:
            raise AssertionError("in-sample score does not match documented table")
        assert record["in_sample_v4"]["2020-09..2026-11-30"] == _window_row(
            "2020-09", preset
        )["v4"]


def test_forward_observations_are_reconciled_and_only_decide_fidelity():
    decision = _load(ROOT / "docs" / "default-preset.json")
    rule = decision["rule"]
    # Forward observation never certifies return significance: the edge being
    # tested (~0.9pp/yr) needs decades, not 756 sessions.
    assert rule["forward_verdict"] == ["implementation_fidelity", "drawdown_bound"]
    assert rule["forward_never_decides"] == "return_significance"

    recorded = decision["evidence"]["prospective_observations"]
    manifest = _load(ROOT / "docs" / "forward-manifest.json")
    entries = [
        entry for entry in manifest.get("records", [])
        if entry.get("preset") == decision["default_preset"]
    ]
    assert recorded == len(entries), (
        "update evidence.prospective_observations in docs/default-preset.json to "
        f"{len(entries)} to match docs/forward-manifest.json"
    )
    for entry in entries:
        assert entry.get("record_hash") and entry.get("date") and entry.get("snapshot_id")

    actual = _observation_count(decision)
    if actual is None:
        return  # full ledger is local-only; manifest still verifies the committed count
    assert actual == len(entries), (
        "local out/forward records and docs/forward-manifest.json disagree; "
        "rerun `ivw observe` to refresh the manifest before committing it"
    )
    for entry in entries:
        record = ROOT / rule["prospective_ledger"] / entry["date"] / "record.json"
        if record.exists():
            assert entry["record_hash"] == hashlib.sha256(record.read_bytes()).hexdigest()
