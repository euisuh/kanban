import json
from pathlib import Path

import pytest

from app import storage
from app.flow import flow_stats
from app.storage import BoardConflict, BoardQuotaError, BoardStore


def test_store_creates_default_board(tmp_path: Path) -> None:
    store = BoardStore(tmp_path / "board.json")

    board = store.load()

    assert [column["id"] for column in board["columns"]] == ["backlog", "todo", "doing", "review", "done"]
    assert board["cards"][0]["title"] == "Make the board yours"


def test_card_conflict_survives_reopening_store(tmp_path):
    path = tmp_path / "board.json"
    store = BoardStore(path)
    base = store.load()["revision"]
    store.update_card("welcome", {"notes": "Saved"}, if_match=f'"{base}"')
    reopened = BoardStore(path)
    with pytest.raises(BoardConflict):
        reopened.update_card("welcome", {"notes": "Stale"}, if_match=f'"{base}"')
    assert reopened.load()["cards"][0]["notes"] == "Saved"
    assert (tmp_path / "board.json").exists()


def test_demo_limits_preserve_existing_data_and_allow_shrinking(tmp_path, monkeypatch):
    path = tmp_path / "board.json"
    store = BoardStore(path, demo=True)
    monkeypatch.setattr(storage, "DEMO_MAX_CARDS", 2)
    card = store.create_card("Demo", "📌" * 20, "todo")
    before = path.read_bytes()
    with pytest.raises(BoardQuotaError, match="card limit"):
        store.create_card("Extra", "", "todo")
    monkeypatch.setattr(storage, "DEMO_MAX_BYTES", len(before) - 1)
    with pytest.raises(BoardQuotaError, match="stored bytes"):
        store.update_card(card["id"], {"notes": "📌" * 21})
    assert path.read_bytes() == before
    store.delete_card(card["id"], if_match='"{}"'.format(store.load()["revision"]))
    assert path.stat().st_size < len(before) - 1


def test_card_lifecycle_persists(tmp_path: Path) -> None:
    store = BoardStore(tmp_path / "board.json")

    card = store.create_card("Ship it", "Deploy to homeserver", "backlog")
    moved = store.update_card(card["id"], {"column": "doing", "notes": "Docker first"})

    assert moved["column"] == "doing"
    assert BoardStore(tmp_path / "board.json").load()["cards"][-1]["notes"] == "Docker first"

    store.delete_card(card["id"], if_match='"{}"'.format(store.load()["revision"]))

    assert card["id"] not in {item["id"] for item in store.load()["cards"]}


def test_rejects_invalid_card(tmp_path: Path) -> None:
    store = BoardStore(tmp_path / "board.json")

    with pytest.raises(ValueError):
        store.create_card("", "", "backlog")

    with pytest.raises(ValueError):
        store.create_card("Nope", "", "missing")


def test_card_has_project_and_priority_defaults(tmp_path: Path) -> None:
    store = BoardStore(tmp_path / "board.json")
    card = store.create_card("Task", "", "backlog")
    assert card["project"] == ""
    assert card["priority"] == 4


def test_card_create_accepts_project_and_priority(tmp_path: Path) -> None:
    store = BoardStore(tmp_path / "board.json")
    card = store.create_card("Task", "", "backlog", project="Auth", priority=1)
    assert card["project"] == "Auth"
    assert card["priority"] == 1
    assert card["sortIndex"] == 1


def test_update_card_project_and_priority(tmp_path: Path) -> None:
    store = BoardStore(tmp_path / "board.json")
    card = store.create_card("Task", "", "backlog")
    updated = store.update_card(card["id"], {"project": "Design", "priority": 2, "sortIndex": 0})
    assert updated["project"] == "Design"
    assert updated["priority"] == 2
    assert updated["sortIndex"] == 0


def test_invalid_priority_rejected(tmp_path: Path) -> None:
    store = BoardStore(tmp_path / "board.json")
    card = store.create_card("Task", "", "backlog")
    with pytest.raises(ValueError):
        store.update_card(card["id"], {"priority": 5})
    with pytest.raises(ValueError):
        store.update_card(card["id"], {"priority": "1"})


def test_create_card_rejects_invalid_priority(tmp_path: Path) -> None:
    store = BoardStore(tmp_path / "board.json")
    with pytest.raises(ValueError):
        store.create_card("Task", "", "backlog", priority=0)
    with pytest.raises(ValueError):
        store.create_card("Task", "", "backlog", priority=99)
    with pytest.raises(ValueError):
        store.create_card("Task", "", "backlog", priority="1")  # type: ignore[arg-type]


def test_settings_default(tmp_path: Path) -> None:
    store = BoardStore(tmp_path / "board.json")
    board = store.load()
    assert board["settings"]["background"]["type"] == "none"


def test_update_settings(tmp_path: Path) -> None:
    store = BoardStore(tmp_path / "board.json")
    settings = store.update_settings({"background": {"type": "url", "value": "https://example.com/bg.jpg", "fit": "cover"}})
    assert settings["background"]["type"] == "url"
    board = store.load()
    assert board["settings"]["background"]["value"] == "https://example.com/bg.jpg"


def test_update_settings_rejects_unsafe_background_urls(tmp_path: Path) -> None:
    store = BoardStore(tmp_path / "board.json")
    store.update_settings({"background": {"type": "upload", "value": "/uploads/abcdef123456.png", "fit": "cover"}})

    with pytest.raises(ValueError):
        store.update_settings({"background": {"type": "url", "value": "javascript:alert(1)", "fit": "cover"}})
    with pytest.raises(ValueError):
        store.update_settings({"background": {"type": "url", "value": "/uploads/abcdef123456.png", "fit": "cover"}})
    with pytest.raises(ValueError):
        store.update_settings({"background": {"type": "upload", "value": "/uploads/not-hex.png", "fit": "cover"}})


def test_move_reorders_in_one_save_and_rejects_stale_anchor(tmp_path, monkeypatch):
    store = BoardStore(tmp_path / "board.json")
    first = store.create_card("First", "", "done")
    second = store.create_card("Second", "", "done")
    original = store.path.read_bytes()
    with pytest.raises(ValueError, match="no longer in this column"):
        store.move_card({"id": "welcome", "column": "done", "beforeId": "missing"})
    assert store.path.read_bytes() == original

    writes = []
    save = store.save

    def record_save(board):
        writes.append(board)
        return save(board)

    monkeypatch.setattr(store, "save", record_save)
    positions = store.move_card({"id": "welcome", "column": "done", "beforeId": first["id"]})
    assert len(writes) == 1
    assert [(card["id"], card["sortIndex"]) for card in positions] == [
        ("welcome", 0), (first["id"], 1), (second["id"], 2),
    ]
    cards = store.load()["cards"]
    assert cards[0]["completedAt"] > 0
    assert cards[1]["completedAt"] == first["completedAt"]
    assert "completedAt" not in store.update_card("welcome", {"column": "doing"})


def test_invalid_restore_does_not_initialize_board(tmp_path):
    path = tmp_path / "board.json"
    store = BoardStore(path)
    with pytest.raises(ValueError, match="Destination card"):
        store.restore_card({"id": "undo", "title": "Undo", "column": "todo"}, "missing")
    assert not path.exists()


@pytest.mark.parametrize("revision", ["1", True, -1, 2])
def test_rejects_invalid_card_revision_metadata(tmp_path, revision):
    store = BoardStore(tmp_path / "board.json")
    board = store.load()
    board["cardRevisions"]["welcome"] = revision
    store.path.write_text(json.dumps(board))
    with pytest.raises(RuntimeError, match="invalid board data"):
        store.load()


def test_history_reads_backwards_across_chunks_and_honours_since(tmp_path):
    from app.storage import BoardStore
    store = BoardStore(tmp_path / "board.json")
    store.create_card("seed", "", "todo")
    lines = [json.dumps({"card": f"c{i}", "from": None, "to": "todo", "ts": 1000 + i}) for i in range(3000)]
    store.history_path.write_text("\n".join(lines) + "\n{torn", encoding="utf-8")  # > one 64 KiB chunk
    assert [e["ts"] for e in store.history(0, 3)] == [3997, 3998, 3999]
    assert len(store.history(0, 10000)) == 3000
    assert [e["ts"] for e in store.history(3998, 10000)] == [3998, 3999]
    assert store.history(0, 0) == []


def test_history_log_rolls_over_past_size_cap(tmp_path, monkeypatch):
    from app import storage
    store = storage.BoardStore(tmp_path / "board.json")
    store.create_card("seed", "", "todo")
    store.create_card("first", "", "todo")
    monkeypatch.setattr(storage, "HISTORY_MAX_BYTES", 1)
    store.create_card("second", "", "todo")
    assert store.history_path.with_name("history.jsonl.1").exists()
    assert len(store.history()) == 1


def test_flow_stats_lead_cycle_and_restore():
    from app.flow import DAY, flow_stats
    ev = lambda card, frm, to, day, kind: {"card": card, "from": frm, "to": to, "ts": day * DAY, "kind": kind}
    stats = flow_stats([
        ev("a", None, "todo", 0, "create"), ev("a", "todo", "doing", 1, "move"),
        ev("a", "doing", None, 2, "delete"), ev("a", None, "doing", 5, "restore"),  # gap not counted
        ev("a", "doing", "done", 7, "move"),
        ev("b", None, "todo", 0, "create"),  # unfinished
    ])
    assert stats["leadTime"] == {"count": 1, "p50": 7.0, "p85": 7.0}
    assert stats["cycleTime"]["p85"] == 6.0
    assert stats["daysInColumn"]["doing"] == 3.0 and stats["daysInColumn"]["todo"] == 1.0
    assert flow_stats([])["leadTime"] == {"count": 0, "p50": None, "p85": None}
    assert stats["cycleSamples"] == [{"ts": 7 * DAY, "days": 6.0}]
    assert flow_stats([])["cycleSamples"] == []


def test_flow_stats_delete_keeps_times_and_restore_keeps_completion():
    from app.flow import DAY, flow_stats
    ev = lambda frm, to, day, kind: {"card": "a", "from": frm, "to": to, "ts": day * DAY, "kind": kind}
    base = [ev(None, "todo", 0, "create"), ev("todo", "doing", 1, "move"), ev("doing", "done", 3, "move")]
    deleted = flow_stats(base + [ev("done", None, 9, "delete")])
    assert deleted["leadTime"]["count"] == 1 and deleted["cycleTime"]["p50"] == 2.0
    back = flow_stats(base + [ev("done", None, 9, "delete"), ev(None, "done", 10, "restore")])
    assert back["leadTime"]["p50"] == 3.0
    assert flow_stats(base + [ev("done", "doing", 9, "move")])["leadTime"]["count"] == 0
    assert flow_stats(base + [ev("done", None, 9, "delete"), ev(None, "doing", 10, "restore")])["leadTime"]["count"] == 0


def test_flow_stats_counts_time_in_current_column():
    from app.flow import DAY, flow_stats
    events = [{"card": "a", "from": None, "to": "doing", "ts": 0, "kind": "create"}]
    assert flow_stats(events)["daysInColumn"]["doing"] == 0
    assert flow_stats(events, now=30 * DAY)["daysInColumn"]["doing"] == 30.0


def test_merged_done_cards_do_not_get_zero_lead_time(tmp_path):
    from app.flow import flow_stats
    store = BoardStore(tmp_path / "board.json")
    store.create_card("seed", "", "todo")
    cards = [{"id": f"imp{i}", "title": "t", "column": "done", "createdAt": 1600000000, "completedAt": 1650000000}
             for i in range(3)]
    store.merge_cards(cards, if_match=f'"{store.revision}"')
    assert [e["kind"] for e in store.iter_history() if e["card"].startswith("imp")] == ["import"] * 3
    assert flow_stats(store.iter_history())["leadTime"]["count"] == 0


def test_history_keeps_several_generations_and_flow_sees_oldest(tmp_path, monkeypatch):
    store = BoardStore(tmp_path / "board.json")
    first = store.create_card("first", "", "doing")
    store.move_card({"id": first["id"], "column": "done"})
    monkeypatch.setattr(storage, "HISTORY_MAX_BYTES", 1)
    for i in range(3):
        store.create_card(f"c{i}", "", "todo")  # each write rotates
    assert tmp_path.joinpath("history.jsonl.3").exists()  # first card's events are two generations back
    assert flow_stats(store.iter_history())["cycleTime"]["count"] == 1


def test_flow_reads_rotated_log_and_backup_restore_keeps_history(tmp_path, monkeypatch):
    store = BoardStore(tmp_path / "board.json")
    store.create_card("seed", "", "todo")
    card = store.create_card("one", "", "todo")
    monkeypatch.setattr(storage, "HISTORY_MAX_BYTES", 1)
    store.create_card("two", "", "todo")  # rotates: `one` creation now lives in history.jsonl.1
    assert {e["card"] for e in store.iter_history()} >= {card["id"]}
    monkeypatch.undo()
    backup = store.load()
    before = list(store.iter_history())
    store.import_board(backup, if_match=f'"{store.revision}"')  # same card IDs: log survives
    assert list(store.iter_history()) == before
    other = {**backup, "cards": backup["cards"][:1]}
    store.import_board(other, if_match=f'"{store.revision}"')  # overlapping IDs: normal diff, log kept
    assert not store.history_path.with_name("history.jsonl.replaced").exists()
    assert [e["kind"] for e in store.iter_history()][-1] == "delete"


def test_import_of_disjoint_board_resets_flow_stats(tmp_path):
    from app.flow import DAY, flow_stats
    store = BoardStore(tmp_path / "board.json")
    store.create_card("seed", "", "todo")
    card = store.create_card("old", "", "doing")
    store.update_card(card["id"], {"column": "done"})
    backup = store.load()
    fresh = {**backup, "cards": [{"id": "fresh", "title": "new", "column": "todo"}]}
    store.import_board(fresh, if_match=f'"{store.revision}"')
    assert list(tmp_path.glob("history.jsonl.replaced.*"))
    events = list(store.iter_history())
    assert {e["card"] for e in events} == {"fresh"} and events[0]["kind"] == "import"
    stats = flow_stats(events, now=events[0]["ts"] + 10 * DAY)
    assert stats["cycleTime"]["count"] == 0 and stats["daysInColumn"]["todo"] == 10.0
    assert stats["daysInColumn"]["done"] == 0.0


def test_overlapping_restore_excludes_done_cards_from_lead_time(tmp_path):
    from app.flow import flow_stats
    store = BoardStore(tmp_path / "board.json")
    backup = store.load()  # keeps the welcome card, so IDs overlap
    backup["cards"].append({"id": "old1", "title": "old", "column": "done"})
    store.import_board(backup, if_match=f'"{store.revision}"')
    events = list(store.iter_history())
    assert [e["kind"] for e in events if e["card"] == "old1"] == ["import"]
    assert flow_stats(events)["leadTime"]["count"] == 0


def test_second_disjoint_restore_keeps_first_archive(tmp_path):
    store = BoardStore(tmp_path / "board.json")
    store.create_card("seed", "", "todo")
    for name in ("a", "b"):
        store.import_board({**store.load(), "cards": [{"id": name, "title": name, "column": "todo"}]}, if_match=f'"{store.revision}"')
    assert len(list(tmp_path.glob("history.jsonl.replaced.*"))) == 2
