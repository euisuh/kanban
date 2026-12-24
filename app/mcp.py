"""MCP server (stdio, JSON-RPC) so an agent can use a running board next to a human.

    python -m app.mcp --url http://127.0.0.1:8080 [--user NAME]   (password: KANBAN_MCP_PASSWORD)

Writes go through the HTTP API, so the server's If-Match checks protect against overwrites.
"""

import argparse
import json
import os
import sys
from urllib.error import HTTPError
from urllib.request import HTTPBasicAuthHandler, HTTPPasswordMgrWithDefaultRealm, Request, build_opener

from .cli import parse_quick_add

PROTOCOLS = ("2025-06-18", "2025-03-26", "2024-11-05")

TOOLS = {
    "list_cards": ("List cards (optionally one column) with the board revision.",
                   {"column": {"type": "string"}}, []),
    "add_card": ("Add a card. Title may use '@Project p1 | notes'; default column is the first.",
                 {"card": {"type": "string"}, "column": {"type": "string"}}, ["card"]),
    "move_card": ("Move a card. Pass `revision` from list_cards so a concurrent human edit returns a conflict.",
                  {"id": {"type": "string"}, "column": {"type": "string"}, "beforeId": {"type": "string"},
                   "revision": {"type": "string"}}, ["id", "column"]),
    "stuck_cards": ("Open cards that have sat in their column for at least `min_days` (default 3), oldest first.",
                    {"min_days": {"type": "number"}}, []),
    "search_cards": ("Cards whose title, notes or project contain `query` (case-insensitive).",
                     {"query": {"type": "string"}}, ["query"]),
    "flow_stats": ("Lead time, cycle time and days per column from the move history.", {}, []),
}


class Board:
    def __init__(self, base, user=None, password=""):
        self.base = base.rstrip("/")
        passwords = HTTPPasswordMgrWithDefaultRealm()
        if user:
            passwords.add_password(None, self.base + "/", user, password)
        self.opener = build_opener(HTTPBasicAuthHandler(passwords))

    def call(self, method, path, body=None, if_match=None):
        headers = {"Content-Type": "application/json"}
        if if_match:
            headers["If-Match"] = if_match
        req = Request(self.base + path, None if body is None else json.dumps(body).encode(), headers, method=method)
        with self.opener.open(req, timeout=10) as response:
            return json.load(response), response.headers.get("ETag")


def run_tool(board, name, args):
    if name == "list_cards":
        data, etag = board.call("GET", "/api/board")
        cards = [c for c in data["cards"] if args.get("column") in (None, c["column"])]
        fields = ("id", "title", "column", "project", "priority", "sortIndex")
        return {"revision": etag, "cards": [{k: c[k] for k in fields if k in c} for c in cards]}
    if name == "add_card":
        card = parse_quick_add(args["card"])
        card["column"] = args.get("column") or board.call("GET", "/api/board")[0]["columns"][0]["id"]
        return board.call("POST", "/api/cards", card)[0]
    if name == "move_card":
        move = {k: args[k] for k in ("id", "column", "beforeId") if k in args}
        if_match = args.get("revision")
        fetched = not if_match
        if fetched:
            if_match = board.call("GET", "/api/board")[1]
        out = {"moved": board.call("PATCH", "/api/board/move", move, if_match)[0]}
        if fetched:
            out["warning"] = f"No revision given: moved against fresh revision {if_match}, so no conflict protection. Pass `revision` from list_cards."
        return out
    if name == "stuck_cards":
        return board.call("GET", f"/api/stuck?min_days={float(args.get('min_days', 3))}")[0]  # server reads every history generation
    if name == "search_cards":
        query = args["query"].lower()
        cards = board.call("GET", "/api/board")[0]["cards"]
        return [{k: c.get(k) for k in ("id", "title", "column", "project")} for c in cards
                if query in f"{c['title']} {c.get('notes', '')} {c.get('project', '')}".lower()]
    if name == "flow_stats":
        return board.call("GET", "/api/flow")[0]
    raise KeyError(name)


def handle(board, msg):
    """One JSON-RPC message in, response dict (or None for notifications) out."""
    method, ident = msg.get("method"), msg.get("id")
    if ident is None:
        return None
    try:
        if method == "initialize":
            asked = (msg.get("params") or {}).get("protocolVersion")
            result = {"protocolVersion": asked if asked in PROTOCOLS else PROTOCOLS[0],
                      "capabilities": {"tools": {}}, "serverInfo": {"name": "kanban", "version": "0.1.0"}}
        elif method == "ping":
            result = {}
        elif method == "tools/list":
            result = {"tools": [{"name": n, "description": d, "inputSchema": {"type": "object", "properties": p, "required": r}}
                                for n, (d, p, r) in TOOLS.items()]}
        elif method == "tools/call":
            params = msg.get("params")
            if not isinstance(params, dict):
                return {"jsonrpc": "2.0", "id": ident, "error": {"code": -32602, "message": "Invalid params"}}
            if params.get("name") not in TOOLS:
                return {"jsonrpc": "2.0", "id": ident, "error": {"code": -32602, "message": "Unknown tool"}}
            try:
                out, error = run_tool(board, params["name"], params.get("arguments") or {}), False
            except HTTPError as exc:
                try:
                    detail = json.load(exc).get("error", exc.reason)
                except ValueError:
                    detail = exc.reason
                out, error = f"HTTP {exc.code}: {detail}", True  # 409 = card changed: re-run list_cards
            except (OSError, KeyError, TypeError, ValueError) as exc:
                out, error = f"{type(exc).__name__}: {exc}", True
            text = out if isinstance(out, str) else json.dumps(out)
            result = {"content": [{"type": "text", "text": text}], "isError": error}
        else:
            return {"jsonrpc": "2.0", "id": ident, "error": {"code": -32601, "message": "Method not found"}}
    except (AttributeError, TypeError):
        return {"jsonrpc": "2.0", "id": ident, "error": {"code": -32600, "message": "Invalid request"}}
    return {"jsonrpc": "2.0", "id": ident, "result": result}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://127.0.0.1:8080", help="Board URL, including any mount path")
    parser.add_argument("--user", help="Basic Auth username; password from KANBAN_MCP_PASSWORD")
    args = parser.parse_args()
    board = Board(args.url, args.user, os.environ.get("KANBAN_MCP_PASSWORD", ""))
    for line in sys.stdin:
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        reply = handle(board, msg) if isinstance(msg, dict) else None
        if reply:
            print(json.dumps(reply), flush=True)


if __name__ == "__main__":
    main()
