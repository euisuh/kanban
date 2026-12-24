import json
from pathlib import Path

from app.cli import parse_quick_add

CASES = json.loads((Path(__file__).parent / "quick_add_cases.json").read_text(encoding="utf-8"))


def test_quick_add_matches_shared_cases():
    for case in CASES:
        assert parse_quick_add(case["raw"]) == {k: v for k, v in case.items() if k != "raw"}, case["raw"]
