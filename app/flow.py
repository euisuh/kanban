"""Cycle time, lead time and days-in-column from the move history log (`/api/flow`)."""

from __future__ import annotations

from typing import Any

DAY = 86400


def _p(values: list[float], pct: int) -> float | None:
    """Nearest-rank percentile, in days."""
    if not values:
        return None
    rank = max(1, -(-len(values) * pct // 100))
    return round(sorted(values)[rank - 1] / DAY, 1)


def flow_stats(events: list[dict[str, Any]]) -> dict[str, Any]:
    """Lead time = first logged creation to latest completion. Cycle time = first entry into
    `doing` to latest completion. Time between a delete and its restore counts toward no column.
    Cards that predate the log have no creation event and are left out of lead time."""
    cards: dict[str, dict[str, Any]] = {}
    in_column = dict.fromkeys(("backlog", "todo", "doing", "review", "done"), 0)
    for event in sorted(events, key=lambda e: e["ts"]):
        state = cards.setdefault(event["card"], {"since": None, "col": None, "start": None, "doing": None})
        kind = event.get("kind") or ("create" if event["from"] is None else "delete" if event["to"] is None else "move")
        if state["col"] in in_column and state["since"] is not None:
            in_column[state["col"]] += event["ts"] - state["since"]
        state["col"], state["since"] = event["to"], event["ts"]
        if kind == "create" and state["start"] is None:
            state["start"] = event["ts"]  # a restore keeps the original start
        if event["to"] == "doing" and state["doing"] is None:
            state["doing"] = event["ts"]
        if event["to"] == "done":
            state["lead"] = event["ts"] - state["start"] if state["start"] is not None else None
            state["cycle"] = event["ts"] - state["doing"] if state["doing"] is not None else None
        elif event["from"] == "done":
            state["lead"] = state["cycle"] = None  # reopened: not finished
    def summary(key: str) -> dict[str, Any]:
        values = [s[key] for s in cards.values() if s.get(key) is not None]
        return {"count": len(values), "p50": _p(values, 50), "p85": _p(values, 85)}
    return {
        "leadTime": summary("lead"), "cycleTime": summary("cycle"),
        "daysInColumn": {col: round(sec / DAY, 1) for col, sec in in_column.items()},
    }
