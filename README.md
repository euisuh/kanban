# Kanban

[![CI](https://github.com/euisuh/kanban/actions/workflows/ci.yml/badge.svg)](https://github.com/euisuh/kanban/actions/workflows/ci.yml)

Minimal self-hosted task board. The goal: something anyone can run in under a minute, with no database, no heavy framework, and no accounts to manage. Board state lives in a single JSON file.

The server is **Python standard library only** — `http.server`, no Flask, no Django, no build step. The frontend uses HTML, CSS, and vanilla JavaScript. There is nothing to compile and nothing to install beyond Python itself.

![Kanban board](docs/screenshots/board.png)

## Features

- **Move cards** — drag with mouse or touch, or open a card with Enter and change its Status
- **Workflow insights** — see the busiest stage, a browser-only Monte Carlo delivery forecast, and how often its historical deadlines were met
- **Quick-add** — add tasks from the top bar with inline syntax: `Fix login bug @Auth p1 | happens on Safari`
- **Filters** — search cards by text, filter by project tag or priority
- **Card detail** — click any card to edit its title, notes, project, and priority
- **Live sync** — updates appear across tabs and devices on the same board. Concurrent edits to different fields merge, and overlapping edits ask before overwriting.
- **Board backup** — export or restore a JSON backup from Board settings
- **Keyboard** — press `/` to search, `n` to quick-add, and `Escape` to dismiss a dialog or cancel a drag
- **Custom background** — set a background image from an HTTPS URL or file upload. Demo boards support presets and uploads.
- **Mobile-friendly** — responsive layout, touch drag, swipe to switch columns
- **Optional auth** — protect the board with HTTP Basic Auth via one environment variable
- **Per-user boards** — each authenticated user gets their own `board.json`
- **Demo mode** — expose a separate public demo board at a different URL without revealing your real data

## Screenshots

<details>
<summary>Card detail</summary>

![Card detail](docs/screenshots/card-modal.png)

</details>

<details>
<summary>Background settings</summary>

![Background settings](docs/screenshots/settings-panel.png)

</details>

<details>
<summary>Mobile</summary>

![Mobile view](docs/screenshots/mobile.png)

</details>

## Architecture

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
| `GET` | `/api/history` | Log of card creations, restores, column moves and deletions: `[{card, from, to, ts, kind}]` with `kind` one of `create`, `move`, `delete`, `restore`, `import` (Trello merges and batch adds). Defaults to the last 1000 events; `?since=<ts>&limit=N` (max 10000). Reads only the current `history.jsonl`: the log rolls over to `history.jsonl.1` at 5 MB or when a backup with a different card set replaces the board, and `.1` is read only by `/api/flow` |
| `GET` | `/api/flow` | Lead time and cycle time (count, p50, p85 in days) and total card-days per column (including time in each card's current column), computed from the whole history log (`history.jsonl.1` and `history.jsonl`), plus `cycleSamples` (`[{ts, days}]`, one per finished card) that the UI plots. `python -m app.cli flow` prints it |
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

## Quick start

Clone the repo, build the container, and run it on localhost with a persistent Docker volume.

```bash
docker build -t kanban-local .
docker run -d --name kanban -p 127.0.0.1:8097:8080 -v kanban-data:/data kanban-local
```

Open [http://localhost:8097](http://localhost:8097). The volume stores the board, per-user boards, and uploads across container replacements. If you configured authentication or other settings in a local `.env` file, pass [`--env-file .env`](https://docs.docker.com/reference/cli/docker/container/run/#env) before the image name in `docker run`.

For Compose, use the same local image. Compose reads the optional `.env` file and prepares ownership of the top-level `./data` directory.

```bash
KANBAN_IMAGE=kanban-local docker compose up -d --pull never
```

For a deployed release, set `KANBAN_IMAGE` to the `ghcr.io/euisuh/kanban@sha256:…` reference in the release workflow summary. Both Compose services use that digest.

## Running locally (without Docker)

No dependencies beyond Python 3.12+:

```bash
python -m app.server
```

Open [http://localhost:8080](http://localhost:8080). The board file is created on first request.

## Configuration

Set options in `.env` (Docker) or the environment (local):

| Variable | Default | Description |
| --- | --- | --- |
| `KANBAN_CREDENTIAL` | — | `username:password` to protect the board. Use a nonempty password. Omit to run without auth. |
| `KANBAN_CREDENTIALS` | — | Comma-separated `user:pass` pairs with nonempty passwords. Each user gets their own board. |
| `KANBAN_DEMO_CREDENTIAL` | — | Explicitly opt in with `username:password`. Use a distinct username and a nonempty password. |
| `KANBAN_HOST` | `127.0.0.1` | Bind address (the Docker image sets `0.0.0.0`). |
| `KANBAN_PORT` | `8080` | Bind port. |
| `KANBAN_DATA_ROOT` | `data` | Root directory for per-user board files. The container uses `/data`. |
| `KANBAN_DATA` | `data/board.json` | Board file used without auth or with one private credential. |
| `KANBAN_UPLOADS` | `data/.uploads` | Upload root outside the application static files. The container uses `/data/.uploads`. |
| `KANBAN_BASE_PATH` | — | Serve the board under a sub-path (e.g. `/kanban`) behind a reverse proxy. |
| `KANBAN_DEMO_RESET_MINUTES` | `0` | Restore the demo board and delete its uploads this often (checked on request). `0` disables. |
| `KANBAN_DEMO_BASE_PATH` | — | Sub-path that exposes the demo board publicly. Requires an explicit demo credential and a different path from the private mount. |
| `KANBAN_ORIGIN` | `http://<Host>` | Browser origin for writes. Set to the external origin for HTTPS proxies, including any non-default port and omitting the trailing slash. The server answers `421` to any request whose `Host` is not loopback, `KANBAN_HOST` or this origin's host (DNS-rebinding guard). |

For example, set `KANBAN_ORIGIN=https://board.example` behind the sample TLS proxy. Forward mounted paths intact. A mount URL such as `/kanban/demo` redirects to `/kanban/demo/`.

Demo access is disabled until configured. The public mount and authenticated demo credential share `KANBAN_DATA_ROOT/.demo/board.json` and `KANBAN_UPLOADS/.demo/`. Upgrades initialize a fresh demo. Keep the former username's data private. Demo boards are limited to 200 cards, 1 MiB per import request, and 1 MiB of serialized JSON, including settings. An existing oversized demo board can shrink through edits or deletions. Private boards have no board-size quota. The server handles up to 128 concurrent requests. Live sync uses at most 32 of them (4 for the demo board) and 3 per board. A fourth open tab on one board gets a 503 for live sync and falls back to refreshing every 3 seconds. A request must deliver its request line and headers within 10 seconds in total, so a trickling client cannot hold a slot; a reverse proxy with its own header timeout is still advisable on a public host.

Uploads have a 10-second body deadline, a 10 MB request limit, and a quota of 100 files or 100 MiB per board. Authenticated uploads are stored under `KANBAN_UPLOADS/.users/<username>/`. For upgrades, re-upload older backgrounds or copy only files with known ownership into the appropriate owner directory. With auth disabled, the single board stores its files directly in the configured upload root. Replacing or removing an uploaded background deletes its previous file after the board is saved. At quota, the server reclaims unreferenced files in that board's upload directory. If a pending upload has been reclaimed, select it again.

## Data

Open **Board settings → Export JSON** to download the current board. **Import JSON** replaces the board after confirmation. A backup contains cards, columns, timestamps, and settings. Imports require all five column IDs in order and restore the built-in titles and colors. If an older board file uses custom IDs, stop the server, back up the file, and map its column IDs and card assignments to `backlog`, `todo`, `doing`, `review`, and `done` before restarting. Uploaded image files live separately. An import with a missing image resets the background. For a full backup or a board larger than the 16 MiB import limit, stop the server and copy the board data and upload directories together.

### CLI

Run from a checkout against a running board. Use `--url` for a different port or mount and `--user` to prompt for a Basic Auth password.

```bash
python -m app.cli add 'Fix login bug @Auth p1 | happens on Safari'
python -m app.cli import --from markdown tasks.md
python -m app.cli export --format md > TODO.md
python -m app.cli --url http://127.0.0.1:8097 export --format json > board.json
```

Markdown import appends cards for checkbox list lines in a UTF-8 file, using the line text as the title. Unchecked tasks go to Backlog and checked tasks go to Done with the import date as their completion date. Cards go to `POST /api/cards/batch` (500 per request) with IDs derived from the file name, title and occurrence (override the file name with `--namespace`), so repeating an import after a failure, or of the same file from another path, adds only the missing cards. Editing a title makes it a new card.

### MCP server

`python -m app.mcp --url http://127.0.0.1:8080` speaks MCP over stdio so an agent can use a running board alongside a human. Tools: `list_cards` (returns the board `revision`), `add_card`, `move_card` and `flow_stats`. Writes go through the HTTP API; pass the `revision` from `list_cards` to `move_card` and a card a human changed since then returns `HTTP 409` instead of being overwritten. With Basic Auth, add `--user NAME` and set `KANBAN_MCP_PASSWORD`.

### Import a Trello board

In **Board settings → Import JSON**, select a Trello board export, then review the counts before selecting **Merge Trello cards**. The merge appends active cards to Backlog and skips archived cards, archived lists, and IDs already on the board. The first named label becomes the project. Additional labels and checklists go into notes. The card modal displays imported due dates, and 24-digit hexadecimal Trello IDs supply creation timestamps. Attachments stay in Trello.

For custom list mapping, generate a Kanban JSON backup locally.

```bash
python -m app.cli preview-trello trello.json --list 'In Progress=doing' --list 'Finished=done' > preview.json
```

Unmapped lists go to Backlog. Empty titles become `Untitled`. Titles that exceed the limit continue in notes, and shortened notes end with `…[truncated]`. The CLI reports adjustments per card on stderr. Importing the generated Kanban backup replaces the board, so export the current board first if you want to reverse that replacement. Keep uploaded background files separately.

API clients can POST the Trello export to `/api/board/import?mode=merge&dry-run=1` for counts and an ETag. Repeat `map=<list name>=<column>` to place a Trello list in a column other than Backlog; cards mapped to `done` take `completedAt` from `dateLastActivity`, and the import dialog has a picker per list. A card with an invalid `due` loses only that date. Apply the same export to `/api/board/import?mode=merge` with that ETag in `If-Match`. A stale ETag returns HTTP 409. Backup replacement likewise requires the ETag from the board the client observed before confirming.

## Project structure

```
app/
  server.py      # HTTP routing, auth, uploads, static file serving
  cli.py         # HTTP quick-add and Markdown/JSON export
  mcp.py         # MCP stdio server for agents
  storage.py     # BoardStore — atomic JSON reads/writes, validation
  static/        # index.html, app.js, board-flow.mjs, styles.css
tests/
  test_server.py     # endpoint, auth, upload, and path-safety tests
  test_storage.py    # board normalisation and atomic-write tests
  test_concurrency.py # concurrent writers, corrupt-file handling, input limits
nginx/           # sample TLS reverse proxy config
docs/            # screenshots, demo deployment
Dockerfile       # python:3.12-slim, non-root user
```

## Tests

```bash
python -m pytest
node --test tests/board-flow.test.mjs
```

The Python tests require `pytest` and permission to bind localhost. The frontend tests use Node’s built-in test runner. CI runs both suites, a browser smoke test, a server boot check, a fresh Compose write check, and a standalone volume recreation test. To run the browser smoke test locally, install Playwright and its Chromium browser and run `python -m pytest tests/browser_smoke.py`.

## Nginx (optional)

A sample TLS reverse proxy config is at [`nginx/kanban.conf.example`](nginx/kanban.conf.example).

## Workflow insights

Open **Workflow insights** above the board. It counts cards in To Do, In Progress, and In Review, including cards hidden by filters. The busiest stage shows where cards are accumulating. Once at least three current Done cards have a recorded completion within 28 days, the board estimates how long the active work would take to clear. The estimate assumes no new work and similar throughput. Reopening or deleting a card removes it from the count. Completion dates start recording after upgrade, so existing Done cards enter the calculation when completed again. The browser computes these figures from the board data it already has. Opening the panel also fetches `/api/flow` and plots each finished card as a dot (completion date against cycle time) with p50 and p85 lines; it stays hidden until two cards have finished.

The Monte Carlo forecast samples daily completion counts from those 28 days, including days with zero completions. It shows the earliest deadline that at least 85% of 500 simulations meet, up to 90 days. The historical backtest repeats the simulation at weekly checkpoints over the past eight weeks. It estimates each checkpoint's workload using the creation and completion dates of cards currently active or completed with a recorded date, then measures later completions against that workload. The approximation uses creation as the start of work and cannot reconstruct time spent in Backlog, deleted cards, or earlier completions of reopened cards. A checkpoint needs three prior completions and a deadline that has already elapsed. All calculations stay in the browser, with no additional requests or stored forecast history.

## Limitations

These are deliberate trade-offs for a single-file, no-database board — worth knowing before you deploy it:

- **HTTP Basic Auth only.** No sessions, no password reset, no OAuth. Passwords come from environment variables. Run it behind TLS.
- **JSON file, not a database.** The whole file is rewritten on every change. Writes are serialised within one server process only; do not point two processes at the same data directory.
- **Stage history is a raw event log.** `history.jsonl` sits next to `board.json` and records moves from now on; `/api/flow` and `python -m app.cli flow` summarize it, the UI plots a cycle-time scatter with p50/p85 lines under Workflow insights. Lead time starts at the logged creation, so cards that predate the log and imported or batch-added cards are excluded; deleting a finished card keeps its times, moving it out of Done reopens it; cycle time starts at the first move into In Progress. Time between a delete and its restore counts toward no column. It is skipped on the demo board. Restoring a backup of the same cards keeps the log; a backup with a different card set rotates it to `history.jsonl.1`, replacing any older `.1`. There are no comments, attachments, or assignees.** Imported due dates are read-only.
- **Fixed columns.** The five columns (Backlog / To Do / In Progress / In Review / Done) are defined in code and are not editable from the UI.
- **Backups are your job.** Deleting `data/` deletes the board.
- **`http.server` is not a hardened production server.** It is fine on a private network or behind nginx; do not expose it directly to the internet.

## Contributing

Issues and pull requests are welcome.

1. `python -m pytest` and `node --test tests/board-flow.test.mjs` must pass.
2. Server changes belong in `app/server.py` (routing/auth) or `app/storage.py` (persistence/validation); keep the split.
3. Keep the stdlib-only constraint on the backend and the no-build-step constraint on the frontend. A new dependency needs a reason a few lines of stdlib cannot cover.
4. Commits follow [Conventional Commits](https://www.conventionalcommits.org/).

## Releases

Version tags such as `v1.0.0` run CI and then publish the tested Linux amd64 image to GHCR with a matching GitHub release. Publication is serialized. Only the highest published stable version is promoted to `latest`. The workflow summary provides the digest for Compose deployments. After the first publish, set the GHCR package visibility to public to enable anonymous pulls. See the [changelog](CHANGELOG.md) and [demo deployment guide](docs/demo.md).

## Author

Built and maintained by [Euisuh Jeong](https://github.com/euisuh) as a self-hosted replacement for a hosted task board, running on a personal homelab.

## License

MIT — see [LICENSE](LICENSE).
