"""The default preset is the floor; a challenger must pass out-of-sample gates.

There is no exception clause: ``docs/default-preset.json`` cannot grant a preset
the default role while an external check is worse than the rule baseline. The
dividend leg of the floor is chosen by index construction rules (a prior), and
the record states that external checks do not cover it.
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

from ivw.backtest import load_backtest_config
from ivw.config import load_account, load_strategy_spec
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


def _floor_evidence_rows() -> dict[str, dict[str, float]]:
    """Parse the floor evidence table in docs/DEFAULT-PRESET.md."""
    text = (ROOT / "docs" / "DEFAULT-PRESET.md").read_text(encoding="utf-8")
    table = text.split("| 窗口 | v4 | 压力 v4 | 5 万 v4 |", 1)[1]
    rows: dict[str, dict[str, float]] = {}
    started = False
    for line in table.splitlines():
        if not line.startswith("|"):
            if started:
                break
            continue
        if "---" in line:
            continue
        started = True
        cells = _cells(line)
        window = cells[0].strip()
        if not re.fullmatch(r"\d{4}-\d{2}(?:-\d{2})?\.\.\d{4}-\d{2}-\d{2}", window):
            continue
        rows[window] = {
            "v4": float(cells[1]),
            "stress": float(cells[2]),
            "small_account": float(cells[3]),
        }
    return rows


def _preset_universe(path: Path) -> tuple[str, ...]:
    text = path.read_text(encoding="utf-8")
    match = re.search(r"^universe:\s*\[([^\]]+)\]", text, re.MULTILINE)
    assert match, "preset must declare an inline universe list"
    return tuple(item.strip().strip("'\"") for item in match.group(1).split(","))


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
    decision = _load(ROOT / "docs" / "default-preset.json")
    rule = decision["rule"]

    assert "exception" not in decision
    assert "exception" not in rule
    assert rule["exceptions_allowed"] is False
    assert decision["role"] == "floor"
    assert decision["default_preset"] == rule["floor_preset"]
    assert "promotion" not in decision  # no challenger has been promoted
    assert decision["default_preset"] in CANDIDATES

    floor = decision["default_preset"]
    preset_path = ROOT / "config" / "presets" / f"{floor}.yaml"
    assert preset_path.is_file()
    spec = load_strategy_spec(ROOT, floor)
    config = load_backtest_config(ROOT / "config" / "backtest.yaml")
    account = load_account(ROOT, "demo")[0]
    assert config.preset == floor == account.preset
    assert config.universe == spec.universe == _preset_universe(preset_path)

    # The floor is the guard-4 rule with the 515450 dividend leg (index rules prior).
    assert rule["floor_rule"] == "guard-4"
    assert rule["floor_dividend_leg"] == "515450"
    assert rule["floor_dividend_leg"] in spec.universe
    base = load_strategy_spec(ROOT, rule["floor_rule"])
    assert spec.strategy == base.strategy and spec.schedule == base.schedule
    assert "30%" in rule["floor_basis"] and "515450" in rule["floor_basis"]
    # External checks compare the guard-4 rule; they do not cover 515450.
    assert rule["external_baseline"] == rule["floor_rule"]
    assert "不覆盖" in rule["external_scope"]


def test_floor_evidence_is_backed_by_documented_tables():
    decision = _load(ROOT / "docs" / "default-preset.json")
    floor = decision["rule"]["floor_preset"]
    evidence = decision["evidence"]["floor"]
    assert _floor_evidence_rows() == evidence

    candidates = _candidates_rows()
    current = evidence["2021-01-04..2026-11-30"]
    assert candidates[floor] == current
    preset_results = _load(ROOT / "docs" / "preset-results.json")["presets"]
    assert preset_results[floor]["v4"] == current["v4"]


def test_rejected_challengers_are_backed_by_external_results():
    decision = _load(ROOT / "docs" / "default-preset.json")
    rule = decision["rule"]
    external = _load((ROOT / "docs" / rule["external_results"]).resolve())
    baseline = rule["external_baseline"]

    assert external["consistency"]["baseline"] == baseline
    assert rule["external_checks"] == list(external["cross_market"])
    requirements = rule["promotion_requires"]
    assert requirements["prospective_observations_min"] == 756
    assert requirements["independent_pre_window_sessions_min"] == 756
    assert requirements["external_not_worse_on_all_checks"] is True
    assert requirements["neighbour_parameters_keep_sign"] is True

    rejected = decision["rejected_challengers"]
    assert "guard-cash-4" in rejected, "the downgraded challenger must stay recorded"
    preset_results = _load(ROOT / "docs" / "preset-results.json")["presets"]
    for preset, record in rejected.items():
        assert preset != decision["default_preset"]
        deltas = {}
        for check in rule["external_checks"]:
            table = external["cross_market"][check]
            deltas[check] = round(table[preset] - table[baseline], 2)
        assert record["external_delta_vs_baseline"] == deltas
        if any(value < 0 for value in deltas.values()):
            assert "external_not_worse_on_all_checks" in record["failed_requirements"]
        assert record["in_sample_v4"]["2021-01-04..2026-11-30"] == preset_results[preset]["v4"]


def test_forward_observations_are_reconciled_and_only_decide_fidelity():
    decision = _load(ROOT / "docs" / "default-preset.json")
    rule = decision["rule"]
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
