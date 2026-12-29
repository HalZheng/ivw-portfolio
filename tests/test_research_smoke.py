"""External-validation scripts are versioned, importable and syntactically valid."""

from __future__ import annotations

import sys
from pathlib import Path

RESEARCH = Path(__file__).resolve().parents[1] / "research" / "validation"
sys.path.insert(0, str(RESEARCH))

import smoke  # noqa: E402


def test_pbo_helper_smoke():
    returns = smoke.synthetic_returns()
    result = smoke.cscv_pbo(returns, S=8)
    assert result["n_splits"] == 70
    assert result["n_variants"] == 3
    assert result["pbo"] < 0.2
    assert result["top_pick"].get("guard-cash-4", 0) >= 50


def test_all_versioned_research_scripts_compile():
    scripts = sorted([*RESEARCH.glob("*.py"), *RESEARCH.glob("window2019/*.py")])
    assert len(scripts) >= 14
    for path in scripts:
        compile(path.read_text(encoding="utf-8"), str(path), "exec")


def test_committed_result_summaries_exist():
    results = RESEARCH / "results"
    for name in (
        "pbo_dsr.log", "increment_bootstrap.log", "cross_market_v2_v3.log",
        "history_2005_2014_v2_v3.log", "v4_external.log", "external_validation.json",
        "erp_external.log", "erp_external.json",
    ):
        assert (results / name).is_file()
