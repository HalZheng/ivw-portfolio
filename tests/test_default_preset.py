"""The default preset decision is recorded and checkable, not score-only."""

from __future__ import annotations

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


def _observation_count(preset: str) -> int:
    """Count local forward observation records when the runtime ledger exists."""
    base = ROOT / "out" / "forward" / preset
    if not base.is_dir():
        return 0
    return sum(
        1 for path in base.iterdir()
        if path.is_dir() and (path / "record.json").is_file()
    )


def test_default_preset_record_matches_external_results():
    decision = _load(ROOT / "docs" / "default-preset.json")
    external = _load((ROOT / "docs" / decision["rule"]["external_results"]).resolve())

    assert (ROOT / "config" / "presets" / f"{decision['default_preset']}.yaml").is_file()
    assert decision["rule"]["baseline_preset"] == external["consistency"]["baseline"]
    assert decision["rule"]["external_checks"] == list(external["cross_market"])

    for check in decision["rule"]["external_checks"]:
        delta = round(
            external["cross_market"][check][external["consistency"]["candidate"]]
            - external["cross_market"][check][external["consistency"]["baseline"]],
            2,
        )
        assert delta == external["consistency"]["delta"][check]
    expected = all(value >= 0 for value in external["consistency"]["delta"].values())
    assert external["consistency"]["all_not_worse"] is expected


def test_evidence_numbers_are_backed_by_documented_tables_and_results():
    decision = _load(ROOT / "docs" / "default-preset.json")
    evidence = decision["evidence"]
    candidate = decision["default_preset"]
    baseline = decision["rule"]["baseline_preset"]

    preset_results = _load(ROOT / "docs" / "preset-results.json")["presets"]
    candidates = _candidates_rows()
    assert evidence["in_sample"]["2021-01-04..2026-11-30"][candidate] == candidates[candidate]["v4"]
    assert evidence["in_sample"]["2021-01-04..2026-11-30"][baseline] == candidates[baseline]["v4"]
    assert candidates[candidate]["v4"] == preset_results[candidate]["v4"]
    assert candidates[baseline]["v4"] == preset_results[baseline]["v4"]

    for field in ("stress", "small_account"):
        assert evidence[field][candidate] == candidates[candidate][field]
        assert evidence[field][baseline] == candidates[baseline][field]

    for window, label in (
        ("2021-01-04..2026-11-30", "2021-01"),
        ("2020-09..2026-11-30", "2020-09"),
    ):
        row = evidence["in_sample"][window]
        candidate_row = _window_row(label, candidate)
        baseline_row = _window_row(label, baseline)
        assert row[candidate] == candidate_row["v4"]
        assert row[baseline] == baseline_row["v4"]
        assert row["rank_first"] is (candidate_row["v4"] >= baseline_row["v4"])
        assert row["rank_first"] is True


def test_prospective_observation_count_matches_local_ledger():
    decision = _load(ROOT / "docs" / "default-preset.json")
    preset = decision["default_preset"]
    assert decision["evidence"]["prospective_observations"] == _observation_count(preset)


def test_exception_is_explicit_and_complete():
    decision = _load(ROOT / "docs" / "default-preset.json")
    external = _load((ROOT / "docs" / decision["rule"]["external_results"]).resolve())
    evidence = decision["evidence"]

    if external["consistency"]["all_not_worse"] and (
        evidence["prospective_observations"] >= decision["rule"]["require_prospective_observations_min"]
    ):
        return

    assert decision["exception"]["granted"] is True
    conditions = decision["rule"]["exception_conditions"]
    assert set(conditions) == set(decision["exception"]["conditions"])
    assert all(decision["exception"]["conditions"].values())
    assert evidence["prospective_observation_started"] is True
    assert decision["default_preset"] in CANDIDATES
    assert all(row["rank_first"] for row in evidence["in_sample"].values())
    for field in ("stress", "small_account"):
        assert evidence[field][decision["default_preset"]] > evidence[field][
            decision["rule"]["baseline_preset"]
        ]
