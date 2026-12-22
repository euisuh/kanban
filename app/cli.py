"""Add cards and export Markdown through the running board's HTTP API."""

import argparse
from getpass import getpass
import json
import re
from urllib.error import HTTPError, URLError
from urllib.request import HTTPBasicAuthHandler, HTTPPasswordMgrWithDefaultRealm, Request, build_opener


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


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://127.0.0.1:8080", help="Board URL, including any mount path")
    parser.add_argument("--user", help="Basic Auth username (prompts for the password)")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("add").add_argument("card", help="Title @Project p1 | notes")
    commands.add_parser("export").add_argument("--format", choices=["md", "json"], default="md")
    args = parser.parse_args()
    base = args.url.rstrip("/")
    passwords = HTTPPasswordMgrWithDefaultRealm()
    if args.user:
        passwords.add_password(None, base + "/", args.user, getpass())
    opener = build_opener(HTTPBasicAuthHandler(passwords))
    try:
        if args.command == "add":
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
        parser.exit(1, f"HTTP {exc.code}: {message}\n")
    except URLError as exc:
        parser.exit(1, f"{exc.reason}\n")


if __name__ == "__main__":
    main()
