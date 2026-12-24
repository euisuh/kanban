"""Cycle time, lead time and days-in-column from the move history log (`/api/flow`)."""

from __future__ import annotations

from typing import Any, Iterable

DAY = 86400


def _p(values: list[float], pct: int) -> float | None:
    """Nearest-rank percentile, in days."""
    if not values:
        return None
    rank = max(1, -(-len(values) * pct // 100))
    return round(sorted(values)[rank - 1] / DAY, 1)


def flow_stats(events: Iterable[dict[str, Any]], now: float | None = None) -> dict[str, Any]:
    """Lead time = first logged creation to latest completion. Cycle time = first entry into
    `doing` to latest completion. Only a move out of done (or a restore elsewhere) reopens a card;
    deleting a finished card keeps its times. Imported cards have no real creation time and are
    left out of lead time. Events must be in log order. Time between a delete and its restore
    counts toward no column. With `now`, time in each card's current column is included."""
    cards: dict[str, dict[str, Any]] = {}
    in_column = dict.fromkeys(("backlog", "todo", "doing", "review", "done"), 0)
    for event in events:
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
            if kind == "restore" and state.get("lead") is not None:
                continue  # restored into done: keep the original completion
            state["lead"] = event["ts"] - state["start"] if state["start"] is not None else None
            state["cycle"] = event["ts"] - state["doing"] if state["doing"] is not None else None
            state["doneAt"] = event["ts"]
        elif event["to"] is not None and (kind == "restore" or event["from"] == "done"):
            state["lead"] = state["cycle"] = None  # reopened: not finished
    if now is not None:
        for state in cards.values():
            if state["col"] in in_column and state["since"] is not None:
                in_column[state["col"]] += max(0, now - state["since"])
    def summary(key: str) -> dict[str, Any]:
        values = [s[key] for s in cards.values() if s.get(key) is not None]
        return {"count": len(values), "p50": _p(values, 50), "p85": _p(values, 85)}
    # one dot per finished card for the cycle-time scatter in the UI, oldest completion first
    samples = sorted((s["doneAt"], s["cycle"]) for s in cards.values() if s.get("cycle") is not None)
    return {
        "cycleSamples": [{"ts": ts, "days": round(sec / DAY, 2)} for ts, sec in samples],
        "leadTime": summary("lead"), "cycleTime": summary("cycle"),
        "daysInColumn": {col: round(sec / DAY, 1) for col, sec in in_column.items()},
    }


def stuck_cards(cards: list[dict[str, Any]], events: Iterable[dict[str, Any]], now: float, min_days: float = 3) -> list[dict[str, Any]]:
    """Cards not in done whose last logged column change is at least `min_days` old, oldest first."""
    since: dict[str, float] = {}
    for event in events:
        if event.get("to") is not None:
            since[event["card"]] = max(since.get(event["card"], 0), event["ts"])
    out = []
    for card in cards:
        ts = since.get(card["id"], card.get("createdAt"))  # no logged event (rotated away): at least as old as createdAt
        if card["column"] != "done" and isinstance(ts, (int, float)) and (now - ts) / DAY >= min_days:
            out.append({"id": card["id"], "title": card["title"], "column": card["column"], "days": round((now - ts) / DAY, 1)})
    return sorted(out, key=lambda c: -c["days"])
