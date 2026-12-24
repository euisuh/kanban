# Architecture and HTTP API

```
Browser ──HTTP──► app/server.py ──► app/storage.py ──► data/<user>/board.json
  │                (ThreadingHTTPServer)  (BoardStore)      (atomic writes)
  │                       │
  └── static/ ◄───────────┘  index.html + app.js + styles.css (no build step)
```

- **`app/server.py`** — one `BaseHTTPRequestHandler`. It routes a handful of JSON endpoints, serves the static files, handles HTTP Basic Auth, and validates multipart image uploads (MIME allowlist, magic-byte check, 10 MB cap). Card text is rendered with `textContent` or HTML-escaped, and JSON and static responses carry `X-Content-Type-Options: nosniff`.
- **`app/storage.py`** — `BoardStore` owns the JSON file. Every write goes to a temp file in the same directory, is fsynced, then `os.replace`d over `board.json`, so an interrupted save cannot leave a truncated board behind. Each mutation holds an `RLock` across its load and save, so concurrent requests handled by the threading server do not lose each other's changes (covered by `tests/test_concurrency.py`). The lock is per process: run one server process per data directory. If `board.json` is not valid JSON the server answers 500 and leaves the file untouched.
- **Per-user routing** — with multi-user auth, the authenticated username selects `data/<username>/board.json`. A single private credential keeps the legacy board file. Resolved paths are checked against the data root, so a crafted username cannot escape it. Without auth, everything falls back to a single `KANBAN_DATA` file.

### HTTP API

| Method | Path | Purpose |
| --- | --- | --- |
| `GET` | `/api/board` | Full board: columns, cards, settings |
| `GET` | `/api/events` | Server-sent board revision notifications (3 streams per board) |
| `GET` | `/api/history` | Log of card creations, restores, column moves and deletions: `[{card, from, to, ts, kind}]` with `kind` one of `create`, `move`, `delete`, `restore`, `import` (Trello merges and batch adds). Defaults to the last 1000 events; `?since=<ts>&limit=N` (max 10000). Reads only the current `history.jsonl`: the log rolls over at 5 MB (generations `.1` to `.4` are kept) and those are read only by `/api/flow` and `/api/stuck` |
| `GET` | `/api/stuck` | Open cards idle in their column for at least `?min_days=N` (default 3, 0 to 36500), oldest first: `[{id, title, column, days}]`. Reads every history generation; a card with no logged event is aged from its `createdAt` |
| `GET` | `/api/flow` | Lead time and cycle time (count, p50, p85 in days) and total card-days per column (including time in each card's current column), computed from the whole history log (all `history.jsonl*` generations), plus `cycleSamples` (`[{ts, days}]`, one per finished card) that the UI plots. `python -m app.cli flow` prints it |
| `POST` | `/api/cards/batch` | Add up to 500 cards with caller-chosen IDs in one save (`If-Match` required); existing IDs are skipped |
| `GET` | `/api/board/export` | Download board JSON |
| `POST` | `/api/board/import?mode=merge` | Add new cards from a Trello export after preview |
| `POST` | `/api/board/import` | Replace the board with a JSON backup using its observed `If-Match` (16 MiB, 1 MiB for demo) |
| `GET` | `/healthz` | Check whether the server is responding, without auth |
| `POST` | `/api/cards` | Create a card |
| `PATCH` | `/api/cards/<id>` | Update title, notes, project, priority, column, order |
| `DELETE` | `/api/cards/<id>` | Delete a card with the observed board ETag |
| `POST` | `/api/cards/restore` | Restore a deleted card and its position |
| `PATCH` | `/api/board/move` | Move a card and reorder its destination using its observed `If-Match` |
| `PATCH` | `/api/board/settings` | Update settings (background type/value/fit) |
| `POST` | `/api/upload` | Upload a background image (multipart) |

For a move, send `{"id":"card-id","column":"doing","beforeId":null}`. Use a destination card ID to insert before it, or `null` to append. The response contains position updates for cards changed in that write. A stale destination card rejects the entire move.

For conditional card edits, send the quoted `ETag` from `GET /api/board` as `If-Match` on the card PATCH. If that card changed after the observed revision, the server returns `409`. Clients can fetch the current board and retry against its ETag. Card PATCH without the header is last-write-wins; move, delete and import require it and return `428` otherwise. The event endpoint sends the revision as the event ID and data. Reconnecting clients can send `Last-Event-ID` and fetch the latest snapshot after a notification.

Card DELETE requires the quoted board `ETag` as `If-Match`. A missing header returns `428`. A stale card revision returns `409` and keeps the card. After deletion, Undo sends the original card to `/api/cards/restore` with an optional `beforeId`. Card validation and placement succeed together or leave the board unchanged.

Send `Content-Type: application/json` for card and board bodies, and multipart form data for uploads. Browser writes must come from the board's origin. CLI requests may omit `Origin`.

Errors are JSON `{"error": "..."}`: `400` for invalid input, `403` for a cross-origin write, `404` for an unknown card ID, `413` for an upload over 10 MB or a request that exceeds a board or upload quota, and `500` for a server-side failure such as an unreadable board file. Input limits: title 200 characters, notes 10,000, project 64, JSON request body 1 MiB (16 MiB for imports). The `title`, `notes`, and `project` fields must be strings.

```bash
curl -X POST -H 'Content-Type: application/json' localhost:8080/api/cards -d '{"title":"Fix login bug","project":"Auth","priority":1,"column":"todo"}'
# add -H 'If-Match: "<ETag from GET /api/board>"' to fail with 409 instead of overwriting a newer edit
curl -X PATCH -H 'Content-Type: application/json' localhost:8080/api/cards/CARD_ID -d '{"column":"doing"}'
```

