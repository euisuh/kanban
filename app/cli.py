"""Add cards, import or export task lists, and preview Trello migrations."""

import argparse
from getpass import getpass
import json
import math
from pathlib import Path
import re
from urllib.error import HTTPError
from urllib.request import HTTPBasicAuthHandler, HTTPPasswordMgrWithDefaultRealm, Request, build_opener

from .storage import COLUMN_IDS, LIMITS, _validate_card, default_board


def parse_quick_add(raw):
    text, _, notes = raw.partition("|")
    projects = re.findall(r"@(\S+)", text)
    text = re.sub(r"@(\S+)", "", text)
    priorities = re.findall(r"\bp([1-4])\b", text, re.IGNORECASE)
    text = re.sub(r"\bp[1-4]\b", "", text, flags=re.IGNORECASE)
    return {
        "title": " ".join(text.split()),
        "notes": notes.strip(),
        "project": projects[-1] if projects else "",
        "priority": int(priorities[-1]) if priorities else 3,
    }


def _markdown_text(value):
    return re.sub(r"([^\w\s])", r"\\\1", " ".join(value.split()))


def markdown(board):
    lines = ["# Kanban"]
    for column in board["columns"]:
        lines.extend(("", f"## {_markdown_text(column['title'])}", ""))
        cards = sorted(
            (card for card in board["cards"] if card["column"] == column["id"]),
            key=lambda card: (card["sortIndex"], card["createdAt"]),
        )
        for card in cards:
            mark = "x" if column["id"] == "done" else " "
            project = f" · {_markdown_text(card['project'])}" if card["project"] else ""
            lines.append(f"- [{mark}] {_markdown_text(card['title'])}{project} · P{card['priority']}")
            if card["notes"]:
                lines.append(f"  {_markdown_text(card['notes'])}")
    return "\n".join(lines).rstrip() + "\n"


def trello_preview(source, mappings):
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

    pending = []
    ids = set()
    for item in source["cards"]:
        if not isinstance(item, dict):
            raise ValueError("Invalid Trello card")
        if item.get("closed") is True:
            continue
        list_id = item.get("idList")
        if not isinstance(list_id, str) or list_id not in lists:
            raise ValueError("Trello card refers to a missing list")
        index, name, closed = lists[list_id]
        if closed:
            continue
        position = item.get("pos", 0)
        if type(position) not in (int, float) or (type(position) is float and not math.isfinite(position)):
            raise ValueError("Invalid Trello card position")
        card = {
            "id": item.get("id"), "title": item.get("name"), "notes": item.get("desc", ""),
            "column": columns.get(name, "backlog"),
        }
        card_id = _validate_card(card)
        if card_id in ids:
            raise ValueError("Duplicate Trello card ID")
        ids.add(card_id)
        pending.append((index, position, card))

    board = default_board()
    board["cards"] = []
    for sort_index, (_, _, card) in enumerate(sorted(pending, key=lambda item: item[:2])):
        board["cards"].append({**card, "sortIndex": sort_index})
    return board


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://127.0.0.1:8080", help="Board URL, including any mount path")
    parser.add_argument("--user", help="Basic Auth username (prompts for the password)")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("add").add_argument("card", help="Title @Project p1 | notes")
    commands.add_parser("export").add_argument("--format", choices=["md", "json"], default="md")
    import_command = commands.add_parser("import")
    import_command.add_argument("--from", dest="source", choices=["markdown"], required=True)
    import_command.add_argument("file", type=Path)
    preview = commands.add_parser("preview-trello", help="Convert a Trello JSON export to a Kanban backup")
    preview.add_argument("file", type=Path)
    preview.add_argument("--list", dest="mappings", action="append", default=[], metavar="NAME=COLUMN")
    args = parser.parse_args()
    if args.command == "preview-trello":
        try:
            source = json.loads(args.file.read_text(encoding="utf-8-sig"))
            print(json.dumps(trello_preview(source, args.mappings), indent=2))
        except (OSError, ValueError) as exc:
            parser.exit(1, f"{exc}\n")
        return
    base = args.url.rstrip("/")
    passwords = HTTPPasswordMgrWithDefaultRealm()
    if args.user:
        passwords.add_password(None, base + "/", args.user, getpass())
    opener = build_opener(HTTPBasicAuthHandler(passwords))
    imported = 0
    try:
        if args.command == "import":
            tasks = []
            fence = ""
            for number, line in enumerate(args.file.read_text(encoding="utf-8-sig").splitlines(), 1):
                marker = re.match(r" {0,3}(`{3,}|~{3,})(.*)", line)
                if marker and not fence:
                    fence = marker[1]
                    continue
                if fence:
                    if marker and marker[1].startswith(fence) and not marker[2].strip():
                        fence = ""
                    continue
                match = re.fullmatch(r" {0,3}(?:[-*+]|[0-9]+[.)])[ \t]+\[([ xX])\][ \t]+(.+)", line)
                if match is None:
                    continue
                checked, title = match.groups()
                title = title.strip()
                if not title or len(title) > LIMITS["title"]:
                    parser.exit(1, f"{args.file}:{number}: task title must be 1–{LIMITS['title']} characters\n")
                tasks.append({"title": title, "column": "done" if checked != " " else "backlog"})
            if not tasks:
                parser.exit(1, "No Markdown tasks found\n")
            for task in tasks:
                req = Request(base + "/api/cards", json.dumps(task).encode(), {"Content-Type": "application/json"})
                with opener.open(req, timeout=10):
                    imported += 1
            print(f"Imported {imported} cards")
        elif args.command == "add":
            card = parse_quick_add(args.card)
            with opener.open(base + "/api/board", timeout=10) as response:
                card["column"] = json.load(response)["columns"][0]["id"]
            data = json.dumps(card).encode()
            req = Request(base + "/api/cards", data, {"Content-Type": "application/json"})
            with opener.open(req, timeout=10) as response:
                print(json.load(response)["id"])
        else:
            with opener.open(base + "/api/board/export", timeout=10) as response:
                board = json.load(response)
            print(markdown(board) if args.format == "md" else json.dumps(board, indent=2) + "\n", end="")
    except HTTPError as exc:
        try:
            message = json.load(exc).get("error", exc.reason)
        except ValueError:
            message = exc.reason
        if imported:
            print(f"Imported {imported} cards before failure")
        parser.exit(1, f"HTTP {exc.code}: {message}\n")
    except (OSError, UnicodeError) as exc:
        if imported:
            print(f"Imported {imported} cards before failure")
        parser.exit(1, f"{exc}\n")


if __name__ == "__main__":
    main()
