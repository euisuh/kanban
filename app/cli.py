"""Add cards, import or export task lists, and preview Trello migrations."""

import argparse
from getpass import getpass
import json
from pathlib import Path
import re
import sys
from urllib.error import HTTPError
from urllib.request import HTTPBasicAuthHandler, HTTPPasswordMgrWithDefaultRealm, Request, build_opener

from .storage import LIMITS, default_board
from .trello import convert_trello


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
    cards, _, _, warnings = convert_trello(source, mappings)
    for card_id, warning in warnings.items():
        print(f"Trello card {card_id}: {warning}", file=sys.stderr)
    return {**default_board(), "cards": cards}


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
