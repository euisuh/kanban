# Kanban

[![CI](https://github.com/euisuh/kanban/actions/workflows/ci.yml/badge.svg)](https://github.com/euisuh/kanban/actions/workflows/ci.yml)

Minimal self-hosted task board. The goal: something anyone can run in under a minute, with no database, no heavy framework, and no accounts to manage. Board state lives in a single JSON file.

The server is **Python standard library only** — `http.server`, no Flask, no Django, no build step. The frontend is one HTML file, one CSS file, and one vanilla JS file. There is nothing to compile and nothing to install beyond Python itself.

![Kanban board](docs/screenshots/board.png)

## Features

- **Drag and drop** — move cards between columns with mouse or touch
- **Workflow insights** — see the busiest stage, a browser-only Monte Carlo delivery forecast, and how often its historical deadlines were met
- **Quick-add** — add tasks from the top bar with inline syntax: `Fix login bug @Auth p1 | happens on Safari`
- **Filters** — search cards by text, filter by project tag or priority
- **Card detail** — click any card to edit title, notes, project, and priority; auto-saves
- **Custom background** — set a background image from a URL or file upload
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
| `POST` | `/api/cards` | Create a card |
| `PATCH` | `/api/cards/<id>` | Update title, notes, project, priority, column, order |
| `DELETE` | `/api/cards/<id>` | Delete a card |
| `PATCH` | `/api/board/move` | Move a card and reorder its destination in one write |
| `PATCH` | `/api/board/settings` | Update settings (background type/value/fit) |
| `POST` | `/api/upload` | Upload a background image (multipart) |

For a move, send `{"id":"card-id","column":"doing","beforeId":null}`. Use a destination card ID to insert before it, or `null` to append. The response contains position updates for cards changed in that write. A stale destination card rejects the entire move.

Send `Content-Type: application/json` for card and board bodies, and multipart form data for uploads. Browser writes must come from the board's origin. CLI requests may omit `Origin`.

Errors are JSON `{"error": "..."}`: `400` for invalid input, `403` for a cross-origin write, `404` for an unknown card ID, `413` for an upload over 10 MB or a request that exceeds a board or upload quota, and `500` for a server-side failure such as an unreadable board file. Input limits: title 200 characters, notes 10,000, project 64, JSON request body 1 MB. The `title`, `notes`, and `project` fields must be strings.

```bash
curl -X POST -H 'Content-Type: application/json' localhost:8080/api/cards -d '{"title":"Fix login bug","project":"Auth","priority":1,"column":"todo"}'
curl -X PATCH -H 'Content-Type: application/json' localhost:8080/api/cards/CARD_ID -d '{"column":"doing"}'
```

## Quick start

```bash
git clone https://github.com/euisuh/kanban.git
cd kanban
cp .env.example .env
# edit .env — set KANBAN_CREDENTIAL=yourname:yourpassword
docker compose up -d --build
```

Open [http://localhost:8097](http://localhost:8097).

Compose prepares ownership of the top-level `./data` directory before starting the server as UID 10001. Board files and uploads stay in that directory across container rebuilds.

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
| `KANBAN_DATA_ROOT` | `data` | Root directory for per-user board files. |
| `KANBAN_DATA` | `data/board.json` | Board file used without auth or with one private credential. |
| `KANBAN_UPLOADS` | `data/.uploads` | Upload root outside the application static files. Compose uses `/data/.uploads`. |
| `KANBAN_BASE_PATH` | — | Serve the board under a sub-path (e.g. `/kanban`) behind a reverse proxy. |
| `KANBAN_DEMO_BASE_PATH` | — | Sub-path that exposes the demo board publicly. Requires an explicit demo credential and a different path from the private mount. |
| `KANBAN_ORIGIN` | `http://<Host>` | Browser origin for writes. Set to the external origin for HTTPS proxies, including any non-default port and omitting the trailing slash. |

For example, set `KANBAN_ORIGIN=https://board.example` behind the sample TLS proxy. Forward mounted paths intact. A mount URL such as `/kanban/demo` redirects to `/kanban/demo/`.

Demo access is disabled until configured. Demo boards are limited to 200 cards and 1 MiB of serialized JSON, including settings. An existing oversized demo board can shrink through edits or deletions. Private boards have no board-size quota.

Uploads have a 10-second body deadline, a 10 MB request limit, and a quota of 100 files or 100 MiB per board. Authenticated uploads are stored under `KANBAN_UPLOADS/.users/<username>/`. For upgrades, re-upload older backgrounds or copy only files with known ownership into the appropriate owner directory. With auth disabled, the single board stores its files directly in the configured upload root.

## Data

Back up `./data/board.json` or the per-user board files under `./data/<username>/`, along with the upload root, to preserve your board and uploaded backgrounds.

```bash
cp data/board.json ~/kanban-backup.json
```

## Project structure

```
app/
  server.py      # HTTP routing, auth, uploads, static file serving
  storage.py     # BoardStore — atomic JSON reads/writes, validation
  static/        # index.html, app.js, board-flow.mjs, styles.css
tests/
  test_server.py     # endpoint, auth, upload, and path-safety tests
  test_storage.py    # board normalisation and atomic-write tests
  test_concurrency.py # concurrent writers, corrupt-file handling, input limits
nginx/           # sample TLS reverse proxy config
docs/            # screenshots, design notes
Dockerfile       # python:3.12-slim, non-root user
```

## Tests

```bash
python -m pytest
node --test tests/board-flow.test.mjs
```

The Python tests require `pytest` and permission to bind localhost. The frontend tests use Node’s built-in test runner. CI runs both suites, a server boot check, and a fresh Compose build and write check.

## Nginx (optional)

A sample TLS reverse proxy config is at [`nginx/kanban.conf.example`](nginx/kanban.conf.example).

## Workflow insights

Open **Workflow insights** above the board. It counts cards in To Do, In Progress, and In Review, including cards hidden by filters. The busiest stage shows where cards are accumulating. Once at least three current Done cards have a recorded completion within 28 days, the board estimates how long the active work would take to clear at that pace. The estimate assumes no new work and similar throughput. Reopening or deleting a card removes it from the count. Completion dates start recording after upgrade, so existing Done cards enter the calculation when completed again. The browser computes these figures from the board data it already has.

The Monte Carlo forecast samples daily completion counts from those 28 days, including days with zero completions. It shows the earliest deadline that at least 85% of 500 simulations meet, up to 90 days. The historical backtest repeats the simulation at weekly checkpoints over the past eight weeks for today's workload size. It counts how many eligible deadlines were met with the subsequent completions still on the board. A checkpoint needs three prior completions and a deadline that has already elapsed. All calculations stay in the browser, with no additional requests or stored forecast history.

## Limitations

These are deliberate trade-offs for a single-file, no-database board — worth knowing before you deploy it:

- **HTTP Basic Auth only.** No sessions, no password reset, no OAuth. Passwords come from environment variables. Run it behind TLS.
- **No real-time sync.** Two browsers editing the same card will overwrite each other; the last write wins. There is no websocket and no polling.
- **JSON file, not a database.** The whole file is rewritten on every change. Writes are serialised within one server process only; do not point two processes at the same data directory.
- **No card history, undo, comments, attachments, due dates, or assignees.**
- **Fixed columns.** The five columns (Backlog / To Do / In Progress / In Review / Done) are defined in code and are not editable from the UI.
- **Backups are your job.** Deleting `data/` deletes the board.
- **`http.server` is not a hardened production server.** It is fine on a private network or behind nginx; do not expose it directly to the internet.

## Contributing

Issues and pull requests are welcome.

1. `python -m pytest` must pass — the suite is dependency-free and runs in seconds.
2. Server changes belong in `app/server.py` (routing/auth) or `app/storage.py` (persistence/validation); keep the split.
3. Keep the stdlib-only constraint on the backend and the no-build-step constraint on the frontend. A new dependency needs a reason a few lines of stdlib cannot cover.
4. Commits follow [Conventional Commits](https://www.conventionalcommits.org/).

## Author

Built and maintained by [Euisuh Jeong](https://github.com/euisuh) as a self-hosted replacement for a hosted task board, running on a personal homelab.

## License

MIT — see [LICENSE](LICENSE).
