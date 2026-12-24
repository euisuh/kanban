from app.flow import DAY, stuck_cards


def test_stuck_cards_lists_old_open_cards_only():
    cards = [{"id": "a", "title": "A", "column": "doing"}, {"id": "b", "title": "B", "column": "done"},
             {"id": "c", "title": "C", "column": "todo"}, {"id": "d", "title": "D", "column": "todo"}]
    events = [{"card": "a", "from": None, "to": "todo", "ts": 0}, {"card": "a", "from": "todo", "to": "doing", "ts": 2 * DAY},
              {"card": "b", "from": None, "to": "done", "ts": 0}, {"card": "c", "from": None, "to": "todo", "ts": 9 * DAY}]
    assert stuck_cards(cards, events, 10 * DAY) == [{"id": "a", "title": "A", "column": "doing", "days": 8.0}]
    assert [c["id"] for c in stuck_cards(cards, events, 10 * DAY, min_days=1)] == ["a", "c"]


def test_stuck_cards_without_events_fall_back_to_created_at():
    cards = [{"id": "x", "title": "X", "column": "doing", "createdAt": 0}]
    assert [c["id"] for c in stuck_cards(cards, [], 10 * DAY)] == ["x"]
