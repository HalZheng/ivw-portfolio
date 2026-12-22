"""README preset numbers must match the committed machine-readable copy."""

from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _readme_rows() -> dict[str, dict[str, float | None]]:
    text = (ROOT / "README.md").read_text(encoding="utf-8")
    section = text.split("## 内置预设与怎么选", 1)[1].split("**为什么默认", 1)[0]
    rows: dict[str, dict[str, float | None]] = {}
    for line in section.splitlines():
        if not line.startswith("|"):
            continue
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        match = re.search(r"`([a-z0-9-]+)`", cells[0])
        if not match or len(cells) < 5:
            continue
        def number(cell: str) -> float | None:
            match = re.search(r"-?\d+(?:\.\d+)?", cell)
            return float(match.group(0)) if match else None

        rows[match.group(1)] = {
            "annual_pct": number(cells[2]),
            "max_drawdown_pct": number(cells[3]),
            "v4": number(cells[4]),
        }
    return rows


def test_readme_preset_table_matches_committed_results():
    recorded = json.loads((ROOT / "docs" / "preset-results.json").read_text(encoding="utf-8"))
    rows = _readme_rows()
    assert rows == recorded["presets"]
    assert set(rows) == {
        path.stem for path in (ROOT / "config" / "presets").glob("*.yaml")
    }
