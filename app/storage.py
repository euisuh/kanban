from __future__ import annotations

import json
import math
import os
import re
import tempfile
import time
import uuid
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from threading import Condition, RLock
from typing import Any, Iterator


DEFAULT_COLUMNS = [
    {"id": "backlog", "title": "Backlog",     "accent": "#7c8a99"},
    {"id": "todo",    "title": "To Do",        "accent": "#2b93e0"},
    {"id": "doing",   "title": "In Progress",  "accent": "#e08a2f"},
    {"id": "review",  "title": "In Review",    "accent": "#8a6cd1"},
    {"id": "done",    "title": "Done",         "accent": "#2f9268"},
]

COLUMN_IDS = tuple(column["id"] for column in DEFAULT_COLUMNS)
HISTORY_DEFAULT_LIMIT = 1000
HISTORY_MAX_BYTES = 5 * 1024 * 1024  # past this the log moves to history.jsonl.1 (older ones shift to .2 ... .N)
HISTORY_GENERATIONS = 4
HISTORY_MAX_LIMIT = 10000

UPLOAD_BACKGROUND_RE = re.compile(r"^/uploads/[0-9a-fA-F]+\.(?:jpg|jpeg|png|webp|gif)$")
PRESET_ID_RE = re.compile(r"^[a-z0-9_-]{1,32}$")
CARD_ID_RE = re.compile(r"[A-Za-z0-9_-]{1,64}")


def default_board() -> dict[str, Any]:
    now = int(time.time())
    return {
        "settings": {"background": {"type": "none", "value": "", "fit": "cover"}},
        "columns": DEFAULT_COLUMNS,
        "cards": [
            {
                "id": "welcome",
                "title": "Make the board yours",
                "notes": "Add cards, drag them between columns, and keep the JSON file backed up.",
                "project": "",
                "priority": 4,
                "column": "backlog",
                "sortIndex": 0,
                "createdAt": now,
                "updatedAt": now,
            }
        ],
    }


def _priority(value: Any) -> int:
    if not isinstance(value, int) or isinstance(value, bool):
        raise ValueError("Priority must be 1–4")
    if value not in (1, 2, 3, 4):
        raise ValueError("Priority must be 1–4")
    return value


LIMITS = {"title": 200, "notes": 10_000, "project": 64}
DEMO_MAX_CARDS = 200
DEMO_MAX_BYTES = 1024 * 1024


class BoardQuotaError(ValueError):
    pass


class CardNotFound(KeyError):
    pass


class BoardConflict(Exception):
    pass


def _text(value: Any, field: str) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{field} must be a string")
    value = value.strip()
    if len(value) > LIMITS[field]:
        raise ValueError(f"{field} too long (max {LIMITS[field]} characters)")
    return value


def _sort_index(value: Any) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise ValueError("sortIndex must be a non-negative integer")
    return value


def _validate_card(card: Any) -> str:
    if not isinstance(card, dict):
        raise ValueError("Card object required")
    card_id = card.get("id")
    if not isinstance(card_id, str) or not CARD_ID_RE.fullmatch(card_id):
        raise ValueError("Invalid card ID")
    if card.get("column") not in COLUMN_IDS:
        raise ValueError("Unknown card column")
    if not _text(card.get("title"), "title"):
        raise ValueError("Card title is required")
    _text(card.get("notes", ""), "notes")
    _text(card.get("project", ""), "project")
    _priority(card.get("priority", 4))
    _sort_index(card.get("sortIndex", 0))
    for field in ("createdAt", "updatedAt", "completedAt"):
        if field in card and (type(card[field]) is not int or card[field] <= 0):
            raise ValueError(f"Invalid {field}")
    if "due" in card:
        _validate_due(card["due"])
    return card_id


def _validate_due(value: Any) -> None:
    if not isinstance(value, str) or len(value) > 35 or datetime.fromisoformat(value).tzinfo is None:
        raise ValueError("Invalid due date")


def _scrim(value: Any) -> int:
    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError("Background scrim must be finite")
    return max(0, min(80, int(value))) if type(value) in (int, float) else 30


def _valid_background_value(bg_type: str, value: str) -> bool:
    if bg_type == "none":
        return value == ""
    if bg_type == "upload":
        return UPLOAD_BACKGROUND_RE.fullmatch(value) is not None
    if bg_type == "url":
        from urllib.parse import urlparse
        parsed = urlparse(value)
        return parsed.scheme in ("http", "https") and bool(parsed.netloc)
    if bg_type == "preset":
        return bool(PRESET_ID_RE.fullmatch(value))
    return False


@dataclass
class BoardStore:
    path: Path
    demo: bool = False

    def __post_init__(self) -> None:
        self.lock = RLock()
        self._changed = Condition(self.lock)
        self._revision: int | None = None

    def load(self) -> dict[str, Any]:
        with self.lock:
            if not self.path.exists():
                board = default_board()
                return self.save(board)

            try:
                with self.path.open("r", encoding="utf-8") as handle:
                    board = json.load(handle)
            except json.JSONDecodeError as exc:
                # Refuse to continue: any later save would overwrite the damaged file.
                raise RuntimeError(f"{self.path} is not valid JSON; fix or restore it") from exc

            try:
                revision = board.get("revision", 0)
                card_revisions = board.get("cardRevisions", {})
                if type(revision) is not int or revision < 0 or not isinstance(card_revisions, dict):
                    raise ValueError("Invalid board revision")
                if any(type(value) is not int or not 0 <= value <= revision for value in card_revisions.values()):
                    raise ValueError("Invalid card revision")
                return {**self._normalized(board), "revision": revision, "cardRevisions": card_revisions}
            except (AttributeError, TypeError, ValueError, OverflowError) as exc:
                raise RuntimeError(f"{self.path}: invalid board data") from exc

    def save(self, board: dict[str, Any], *, replace: bool = False, restored: str | None = None, imported: bool = False) -> dict[str, Any]:
        with self.lock:
            board = self._normalized(board)
            existed = self.path.exists()
            previous = self.load() if existed else {"revision": 0, "cards": [], "cardRevisions": {}}
            revision = max(previous["revision"], self._revision or 0) + 1
            old_cards = {} if replace else {card["id"]: card for card in previous["cards"]}
            board["revision"] = revision
            board["cardRevisions"] = {
                card["id"]: previous["cardRevisions"].get(card["id"], 0)
                if card == old_cards.get(card["id"]) else revision
                for card in board["cards"]
            }
            serialized = None
            if self.demo:
                serialized = json.dumps(board, indent=2, sort_keys=True, allow_nan=False) + "\n"
                size = len(serialized.encode("utf-8"))
                # Let existing oversized demo boards shrink.
                if size > DEMO_MAX_BYTES and (
                    not self.path.exists() or size >= self.path.stat().st_size
                ):
                    raise BoardQuotaError(f"Demo board exceeds {DEMO_MAX_BYTES} stored bytes")
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp_name = tempfile.mkstemp(
                prefix=f".{self.path.name}.",
                suffix=".tmp",
                dir=str(self.path.parent),
            )
            try:
                with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
                    if serialized is None:
                        json.dump(board, handle, indent=2, sort_keys=True, allow_nan=False)
                        handle.write("\n")
                    else:
                        handle.write(serialized)
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(tmp_name, self.path)
            finally:
                if os.path.exists(tmp_name):
                    os.unlink(tmp_name)
            self._revision = board["revision"]
            if not self.demo:
                old_ids = {c["id"] for c in previous["cards"]}
                if replace and old_ids and old_ids.isdisjoint(c["id"] for c in board["cards"]):
                    # A different board: old IDs mean nothing here. Archive the log where
                    # iter_history never reads it, and log the new cards as imports.
                    self._archive_history()
                    self._log_moves([], board["cards"], imported=True)
                elif existed:  # a new file's first save is not a creation event; an empty board's is
                    self._log_moves(previous["cards"], board["cards"], restored, imported or replace)  # a restore is an import, never a creation
            self._changed.notify_all()
            return board

    @property
    def history_path(self) -> Path:
        return self.path.with_name("history.jsonl")

    def _log_moves(self, old: list[dict[str, Any]], new: list[dict[str, Any]], restored: str | None = None, imported: bool = False) -> None:
        """Append (card, from, to, ts, kind) for creations, restores, column moves and deletions. Best effort."""
        before = {card["id"]: card["column"] for card in old}
        after = {card["id"]: card["column"] for card in new}
        now = int(time.time())
        events = [
            {
                "card": cid, "from": before.get(cid), "to": after.get(cid), "ts": now,
                "kind": "restore" if cid == restored else ("import" if imported else "create") if cid not in before
                else "delete" if cid not in after else "move",
            }
            for cid in before.keys() | after.keys() if before.get(cid) != after.get(cid)
        ]
        if events:
            try:
                if self.history_path.exists() and self.history_path.stat().st_size > HISTORY_MAX_BYTES:
                    self._rotate_history()  # keep one previous generation
                with self.history_path.open("a", encoding="utf-8") as handle:
                    handle.write("".join(json.dumps(event, sort_keys=True) + "\n" for event in events))
            except OSError:
                pass  # history must never fail a board write

    def _rotate_history(self) -> None:
        """Size cap: shift .1 -> .2 ... up to HISTORY_GENERATIONS, current log becomes .1 (all read by iter_history)."""
        try:
            for n in range(HISTORY_GENERATIONS - 1, 0, -1):
                src = self.history_path.with_name(f"history.jsonl.{n}")
                if src.exists():
                    os.replace(src, self.history_path.with_name(f"history.jsonl.{n + 1}"))
            os.replace(self.history_path, self.history_path.with_name("history.jsonl.1"))
        except OSError:
            pass  # no log yet, or best effort

    def _archive_history(self) -> None:
        """A restored disjoint board: park the old log as history.jsonl.replaced.<ns>, never read again."""
        try:
            for n in range(1, HISTORY_GENERATIONS + 1):
                self.history_path.with_name(f"history.jsonl.{n}").unlink(missing_ok=True)
            os.replace(self.history_path, self.history_path.with_name(f"history.jsonl.replaced.{time.time_ns()}"))
        except OSError:
            pass  # no log yet, or best effort

    def iter_history(self) -> Iterator[dict[str, Any]]:
        """Every logged event, oldest first: history.jsonl.N ... .1, then history.jsonl. One pass, no list."""
        older = [self.history_path.with_name(f"history.jsonl.{n}") for n in range(HISTORY_GENERATIONS, 0, -1)]
        for path in (*older, self.history_path):
            try:
                handle = path.open("r", encoding="utf-8", errors="replace")
            except OSError:
                continue
            with handle:
                for line in handle:
                    try:
                        event = json.loads(line)
                    except ValueError:
                        continue  # torn line
                    ts = event.get("ts") if isinstance(event, dict) else None
                    if not isinstance(ts, bool) and isinstance(ts, (int, float)) and all(k in event for k in ("card", "from", "to")):
                        yield event

    def history(self, since: int = 0, limit: int = HISTORY_DEFAULT_LIMIT) -> list[dict[str, Any]]:
        """Last `limit` events with ts >= since, read backwards from the end of the log.

        Reads outside the board lock; appends are best effort."""
        events: list[dict[str, Any]] = []
        try:
            handle = self.history_path.open("rb")
        except FileNotFoundError:
            return events
        with handle:
            pos = handle.seek(0, os.SEEK_END)
            buf = b""
            while pos > 0 and limit and len(events) < limit:
                step = min(65536, pos)
                pos -= step
                handle.seek(pos)
                lines = (handle.read(step) + buf).split(b"\n")
                if pos:
                    buf = lines.pop(0)  # first line may be cut by the chunk edge
                for line in reversed(lines):
                    try:
                        event = json.loads(line)
                    except ValueError:
                        continue  # skip a torn line
                    ts = event.get("ts") if isinstance(event, dict) else None
                    if isinstance(ts, bool) or not isinstance(ts, (int, float)):
                        continue
                    if ts < since:
                        return events[::-1]
                    events.append(event)
                    if len(events) >= limit:
                        break
        return events[::-1]

    @property
    def revision(self) -> int:
        with self.lock:
            return self.load()["revision"] if self._revision is None else self._revision

    def wait_for_revision(self, last_seen: str | None, timeout: float) -> int:
        with self._changed:
            self._revision = self.load()["revision"]  # re-sync if the file was restored externally
            self._changed.wait_for(lambda: str(self._revision) != last_seen, timeout)
            return self._revision

    # Mutators hold the lock across load+save; RLock makes the inner load/save re-entrant.
    def import_board(self, board: dict[str, Any], *, if_match: str) -> dict[str, Any]:
        columns, cards, settings = (board.get(key) for key in ("columns", "cards", "settings"))
        if not isinstance(columns, list) or not columns or not isinstance(cards, list) or not isinstance(settings, dict):
            raise ValueError("Backup requires columns, cards, and settings")
        if tuple(column.get("id") if isinstance(column, dict) else None for column in columns) != COLUMN_IDS:
            raise ValueError("Backup must use the five fixed columns in order")
        if self.demo and len(cards) > DEMO_MAX_CARDS:
            raise BoardQuotaError(f"Demo board exceeds its {DEMO_MAX_CARDS}-card limit")
        card_ids = set()
        for card in cards:
            card_id = _validate_card(card)
            if card_id in card_ids:
                raise ValueError("Duplicate card ID in backup")
            card_ids.add(card_id)
        bg = settings.get("background")
        if not isinstance(bg, dict) or not isinstance(bg.get("value"), str) or not _valid_background_value(
            bg.get("type"), bg["value"]
        ):
            raise ValueError("Invalid background in backup")
        if self.demo and bg["type"] == "url":
            raise ValueError("Remote backgrounds are disabled on the demo board")
        scrim = bg.get("scrim", 30)
        if type(scrim) not in (int, float) or not 0 <= scrim <= 80:
            raise ValueError("Invalid background scrim in backup")
        if bg.get("fit", "cover") not in ("cover", "contain", "center"):
            raise ValueError("Invalid background fit in backup")
        with self.lock:
            self._check_board_revision(self.load(), if_match)
            return self.save(board, replace=True)

    @staticmethod
    def _check_board_revision(board: dict[str, Any], if_match: str) -> None:
        if if_match != f'"{board["revision"]}"':
            raise BoardConflict("Board changed. Refresh the board and review the import again.")

    def merge_cards(self, cards: list[dict[str, Any]], *, if_match: str | None = None) -> tuple[list[str], int]:
        with self.lock:
            board = self.load() if self.path.exists() else {**default_board(), "revision": 0}
            if if_match is not None:
                self._check_board_revision(board, if_match)
            existing = {card["id"] for card in board["cards"]}
            additions = [card for card in cards if card["id"] not in existing]
            if self.demo and len(board["cards"]) + len(additions) > DEMO_MAX_CARDS:
                raise BoardQuotaError(f"Demo board exceeds its {DEMO_MAX_CARDS}-card limit")
            if if_match is not None and additions:
                next_index = dict.fromkeys(COLUMN_IDS, 0)
                for card in board["cards"]:
                    column = card["column"]
                    next_index[column] = max(next_index[column], card["sortIndex"] + 1)
                for card in additions:
                    column = card["column"]
                    board["cards"].append({**card, "sortIndex": next_index[column]})
                    next_index[column] += 1
                board = self.save(board, imported=True)
            return [card["id"] for card in additions], board["revision"]

    def create_card(self, title: str, notes: str, column: str, project: str = "", priority: int = 4) -> dict[str, Any]:
        with self.lock:
            title = _text(title, "title")
            notes = _text(notes, "notes")
            project = _text(project, "project")
            if not title:
                raise ValueError("Card title is required")
            priority = _priority(priority)

            board = self.load()
            self._require_column(board, column)
            if self.demo and len(board["cards"]) >= DEMO_MAX_CARDS:
                raise BoardQuotaError(f"Demo board has reached its {DEMO_MAX_CARDS}-card limit")
            now = int(time.time())
            sort_index = max((card.get("sortIndex", 0) for card in board["cards"] if card["column"] == column), default=-1) + 1
            card = {
                "id": uuid.uuid4().hex,
                "title": title,
                "notes": notes,
                "project": project,
                "priority": priority,
                "column": column,
                "sortIndex": sort_index,
                "createdAt": now,
                "updatedAt": now,
            }
            if column == "done":
                card["completedAt"] = now
            board["cards"].append(card)
            self.save(board)
            return card

    def restore_card(self, raw: Any, before_id: str | None = None) -> str:
        """Re-insert a deleted card at its destination in a single save."""
        card_id = _validate_card(raw)
        with self.lock:
            initialized = self.path.exists()
            board = self.load() if initialized else default_board()
            if any(card["id"] == card_id for card in board["cards"]):
                raise ValueError("Card already exists")
            if self.demo and len(board["cards"]) >= DEMO_MAX_CARDS:
                raise BoardQuotaError(f"Demo board has reached its {DEMO_MAX_CARDS}-card limit")
            card = {**raw, "sortIndex": raw.get("sortIndex", 0)}
            self._place_card(board, card, card["column"], before_id, int(time.time()),
                             append_if_missing=initialized)
            board["cards"].append(card)
            self.save(board, restored=card_id)
            return card_id

    @staticmethod
    def _check_card_revision(board: dict[str, Any], card_id: str, if_match: str) -> None:
        match = re.fullmatch(r'"([0-9]{1,20})"', if_match)
        if not match or not board["cardRevisions"].get(card_id, 0) <= int(match[1]) <= board["revision"]:
            raise BoardConflict("Card changed. Review the latest version and try again.")

    def update_card(self, card_id: str, patch: dict[str, Any], *, if_match: str | None = None) -> dict[str, Any]:
        with self.lock:
            board = self.load()
            card = self._find_card(board, card_id)
            if if_match is not None:
                self._check_card_revision(board, card_id, if_match)

            if "title" in patch:
                title = _text(patch["title"], "title")
                if not title:
                    raise ValueError("Card title is required")
                card["title"] = title
            if "notes" in patch:
                card["notes"] = _text(patch["notes"], "notes")
            if "project" in patch:
                card["project"] = _text(patch["project"], "project")
            if "priority" in patch:
                card["priority"] = _priority(patch["priority"])
            now = int(time.time())
            if "column" in patch:
                column = str(patch["column"])
                self._require_column(board, column)
                if column != card["column"] and "sortIndex" not in patch:
                    card["sortIndex"] = max(
                        (item["sortIndex"] for item in board["cards"] if item["column"] == column), default=-1
                    ) + 1
                self._set_column(card, column, now)
            if "sortIndex" in patch:
                card["sortIndex"] = _sort_index(patch["sortIndex"])
            card["updatedAt"] = now
            self.save(board)
            return card

    def move_card(self, move: dict[str, Any], *, if_match: str | None = None) -> list[dict[str, Any]]:
        card_id, column, before_id = (move.get(key) for key in ("id", "column", "beforeId"))
        if not isinstance(card_id, str) or not isinstance(column, str):
            raise ValueError("Card id and column are required")
        with self.lock:
            board = self.load()
            self._require_column(board, column)
            card = self._find_card(board, card_id)
            if if_match is not None:
                self._check_card_revision(board, card_id, if_match)
            now = int(time.time())
            changed = self._place_card(board, card, column, before_id, now)
            if any(item is card for item in changed):
                card["updatedAt"] = now
            if changed:
                self.save(board)
            return [
                {
                    "id": item["id"], "column": column, "sortIndex": item["sortIndex"],
                    "updatedAt": item["updatedAt"], "completedAt": item.get("completedAt"),
                }
                for item in changed
            ]

    def _place_card(
        self, board: dict[str, Any], card: dict[str, Any], column: str, before_id: str | None, now: int,
        *, append_if_missing: bool = False,
    ) -> list[dict[str, Any]]:
        if before_id is not None and (not isinstance(before_id, str) or before_id == card["id"]):
            raise ValueError("Invalid destination card")
        ordered = sorted(
            (item for item in board["cards"] if item["column"] == column and item is not card),
            key=lambda item: (item["sortIndex"], item["createdAt"]),
        )
        index = len(ordered)
        if before_id is not None:
            for index, item in enumerate(ordered):
                if item["id"] == before_id:
                    break
            else:
                if not append_if_missing:
                    raise ValueError("Destination card is no longer in this column")
                index = len(ordered)
        ordered.insert(index, card)
        changed = []
        for sort_index, item in enumerate(ordered):
            if item["column"] == column and item["sortIndex"] == sort_index:
                continue
            self._set_column(item, column, now)
            item["sortIndex"] = sort_index
            changed.append(item)
        return changed

    @staticmethod
    def _set_column(card: dict[str, Any], column: str, now: int) -> None:
        if card["column"] == column:
            return
        card["column"] = column
        if column == "done":
            card["completedAt"] = now
        else:
            card.pop("completedAt", None)

    def update_settings(self, patch: dict[str, Any]) -> dict[str, Any]:
        with self.lock:
            board = self.load()
            settings = board.get("settings") or {}
            if "background" in patch:
                bg = patch["background"]
                if not isinstance(bg, dict):
                    raise ValueError("background must be an object")
                bg_type = str(bg.get("type", "none"))
                if bg_type not in ("none", "url", "upload", "preset"):
                    raise ValueError("background.type must be none, url, upload, or preset")
                if self.demo and bg_type == "url":
                    raise ValueError("Remote backgrounds are disabled on the demo board")
                fit = str(bg.get("fit", "cover"))
                if fit not in ("cover", "contain", "center"):
                    raise ValueError("background.fit must be cover, contain, or center")
                value = str(bg.get("value", "")).strip()
                if not _valid_background_value(bg_type, value):
                    raise ValueError("background.value must be http(s), /uploads/<hex>.<ext>, or a preset id")
                scrim = _scrim(bg.get("scrim", 30))
                settings["background"] = {
                    "type": bg_type,
                    "value": value,
                    "fit": fit,
                    "scrim": scrim,
                }
            board["settings"] = settings
            board = self.save(board)
            return board["settings"]

    def delete_card(self, card_id: str, *, if_match: str) -> None:
        with self.lock:
            board = self.load()
            card = self._find_card(board, card_id)
            self._check_card_revision(board, card_id, if_match)
            board["cards"].remove(card)
            self.save(board)

    def _normalized(self, board: dict[str, Any]) -> dict[str, Any]:
        columns = board.get("columns") or DEFAULT_COLUMNS
        stored_ids = tuple(column.get("id") if isinstance(column, dict) else None for column in columns)
        if stored_ids != tuple(column_id for column_id in COLUMN_IDS if column_id in stored_ids):
            raise ValueError("Board must use supported columns in order")
        columns = [column.copy() for column in DEFAULT_COLUMNS]
        cards = []
        now = int(time.time())
        for index, raw in enumerate(board.get("cards", [])):
            card = {
                "id": str(raw.get("id") or uuid.uuid4().hex),
                "title": str(raw.get("title") or "Untitled").strip() or "Untitled",
                "notes": str(raw.get("notes") or "").strip(),
                "project": str(raw.get("project") or "").strip(),
                "priority": int(raw["priority"]) if raw.get("priority") in (1, 2, 3, 4) else 4,
                "column": str(raw.get("column") or columns[0]["id"]),
                "sortIndex": (
                    raw.get("sortIndex")
                    if isinstance(raw.get("sortIndex"), int) and not isinstance(raw.get("sortIndex"), bool)
                    else index
                ),
                "createdAt": int(raw.get("createdAt") or now),
                "updatedAt": int(raw.get("updatedAt") or now),
            }
            if card["column"] not in COLUMN_IDS:
                card["column"] = columns[0]["id"]
            completed_at = raw.get("completedAt")
            if card["column"] == "done" and type(completed_at) is int and completed_at > 0:
                card["completedAt"] = completed_at
            if "due" in raw:
                _validate_due(raw["due"])
                card["due"] = raw["due"]
            cards.append(card)
        bg_raw = (board.get("settings") or {}).get("background") or {}
        bg_type = bg_raw.get("type", "none") if bg_raw.get("type") in ("none", "url", "upload", "preset") else "none"
        fit = bg_raw.get("fit", "cover") if bg_raw.get("fit") in ("cover", "contain", "center") else "cover"
        scrim = _scrim(bg_raw.get("scrim", 30))
        value = str(bg_raw.get("value") or "")
        if self.demo and bg_type == "url":
            bg_type, value = "none", ""
        settings = {"background": {"type": bg_type, "value": value, "fit": fit, "scrim": scrim}}
        return {"settings": settings, "columns": columns, "cards": cards}

    def _find_card(self, board: dict[str, Any], card_id: str) -> dict[str, Any]:
        for card in board["cards"]:
            if card["id"] == card_id:
                return card
        raise CardNotFound(card_id)

    def _require_column(self, board: dict[str, Any], column: str) -> None:
        if column not in {item["id"] for item in board["columns"]}:
            raise ValueError("Unknown column")
