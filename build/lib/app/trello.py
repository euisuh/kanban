"""Convert Trello exports for local previews and board merges."""

import math
import re

from datetime import datetime

from .storage import CARD_ID_RE, COLUMN_IDS, LIMITS, _validate_card, _validate_due


def convert_trello(source, mappings):
    if not isinstance(source, dict) or any(not isinstance(source.get(key), list) for key in ("lists", "cards")):
        raise ValueError("Trello export requires lists and cards")
    columns = {}
    for mapping in mappings:
        name, _, column = mapping.rpartition("=")
        if not name or column not in COLUMN_IDS or name in columns:
            raise ValueError(f"Invalid list mapping: {mapping}")
        columns[name] = column
    lists = {}
    for index, item in enumerate(source["lists"]):
        if not isinstance(item, dict) or any(not isinstance(item.get(key), str) for key in ("id", "name")):
            raise ValueError("Invalid Trello list")
        if item["id"] in lists:
            raise ValueError("Duplicate Trello list ID")
        lists[item["id"]] = (index, item["name"], item.get("closed") is True)
    if columns.keys() - {name for _, name, closed in lists.values() if not closed}:
        raise ValueError("A mapping names a missing or archived Trello list")

    checklists = source.get("checklists", [])
    if not isinstance(checklists, list):
        raise ValueError("Invalid Trello checklists")
    by_card = {}
    for checklist in checklists:
        if not isinstance(checklist, dict) or not isinstance(checklist.get("idCard"), str):
            raise ValueError("Invalid Trello checklist")
        name, items = checklist.get("name"), checklist.get("checkItems")
        if not isinstance(name, str) or not isinstance(items, list):
            raise ValueError("Invalid Trello checklist")
        lines = [name.replace("\n", " ").replace("\r", " ")]
        for entry in items:
            if not isinstance(entry, dict) or not isinstance(entry.get("name"), str):
                raise ValueError("Invalid Trello checklist item")
            mark = "x" if entry.get("state") == "complete" else " "
            label = " ".join(entry["name"].splitlines())
            lines.append(f"- [{mark}] {label}")
        by_card.setdefault(checklist["idCard"], []).append("\n".join(lines))

    pending = []
    warnings = {}
    truncated = set()
    skipped = 0
    ids = set()
    for item in source["cards"]:
        if not isinstance(item, dict):
            raise ValueError("Invalid Trello card")
        if item.get("closed") is True:
            skipped += 1
            continue
        list_id = item.get("idList")
        if not isinstance(list_id, str) or list_id not in lists:
            raise ValueError("Trello card refers to a missing list")
        index, name, closed = lists[list_id]
        if closed:
            skipped += 1
            continue
        position = item.get("pos", 0)
        if type(position) not in (int, float) or (type(position) is float and not math.isfinite(position)):
            raise ValueError("Invalid Trello card position")
        title, notes = item.get("name"), item.get("desc", "")
        if not isinstance(title, str) or not isinstance(notes, str):
            raise ValueError("Invalid Trello card title or description")
        title, notes = title.strip(), notes.strip()
        card_id = item.get("id")
        if not isinstance(card_id, str) or not CARD_ID_RE.fullmatch(card_id):
            raise ValueError("Invalid card ID")
        issues = []
        sections = []
        if not title:
            title = "Untitled"
            issues.append("empty title replaced with Untitled")
        if len(title) > LIMITS["title"]:
            sections.append("Title continued: " + title[LIMITS["title"]:])
            title = title[:LIMITS["title"]].rstrip()
            issues.append("title overflow moved to notes")
            truncated.add(card_id)
        labels = item.get("labels", [])
        if not isinstance(labels, list) or any(
            not isinstance(label, dict) or not isinstance(label.get("name", ""), str) for label in labels
        ):
            raise ValueError("Invalid Trello labels")
        names = [label["name"].strip() for label in labels if label.get("name", "").strip()]
        project = names[0] if names else ""
        if len(project) > LIMITS["project"]:
            sections.append("Project: " + project)
            project = project[:LIMITS["project"]].rstrip()
            issues.append("project shortened")
            truncated.add(card_id)
        if len(names) > 1:
            sections.append("Additional labels: " + ", ".join(names[1:]))
        notes = "\n\n".join(filter(None, [*sections, notes, *by_card.get(card_id, [])]))
        if len(notes) > LIMITS["notes"]:
            marker = "…[truncated]"
            notes = notes[:LIMITS["notes"] - len(marker)] + marker
            issues.append("notes truncated")
            truncated.add(card_id)
        card = {"id": card_id, "title": title, "notes": notes, "project": project,
                "column": columns.get(name, "backlog")}
        if re.fullmatch(r"[0-9a-fA-F]{24}", card_id) and int(card_id[:8], 16):
            card["createdAt"] = int(card_id[:8], 16)
        if item.get("due") is not None:
            try:
                _validate_due(item["due"])
                card["due"] = item["due"]
            except ValueError:
                issues.append("invalid due date dropped")
        if card["column"] == "done":
            try:  # best available completion time; lets the forecast see imported work
                stamp = int(datetime.fromisoformat(item["dateLastActivity"].replace("Z", "+00:00")).timestamp())
                if stamp > 0:
                    card["completedAt"] = stamp
            except (KeyError, AttributeError, ValueError, OverflowError, OSError):
                pass
        _validate_card(card)
        if issues:
            warnings[card_id] = "; ".join(issues)
        if card_id in ids:
            raise ValueError("Duplicate Trello card ID")
        ids.add(card_id)
        pending.append((index, position, card))

    cards = [
        {**card, "sortIndex": sort_index}
        for sort_index, (_, _, card) in enumerate(sorted(pending, key=lambda item: item[:2]))
    ]
    return cards, skipped, truncated, warnings
