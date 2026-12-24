# Changelog

Changes are grouped using [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).
Releases use [Semantic Versioning](https://semver.org/).

## Unreleased

- MCP `stuck_cards` now uses `GET /api/stuck`, computed from every history generation; added MCP `search_cards`.
- History log keeps four generations instead of one.
- Removed Google Fonts; the UI uses the system font stack and CSP no longer allows external styles or fonts.
- CI boot smoke test uses a temp data root; Compose step clears a stale `data` dir.

### Fixed

- Restoring a backup that overlaps the current board no longer logs its done cards as creations (lead time 0). Each replaced history log is kept under a timestamped name.
- Quick-add ignores `@` inside words such as `bob@example.com` in the CLI, MCP server and web UI; one shared case table tests both parsers.
- MCP `initialize` negotiates the protocol version; `move_card` without `revision` warns; non-object `params` returns -32602.
- Restoring a backup with a different board no longer feeds the old board's events into flow stats; overlapping backups keep the log and record deletions.
- `POST /api/cards/restore` returns an `ETag`.
- The delivery forecast is seeded by the board revision, so it only changes when the board does.
- Live sync backs off (3 s up to 60 s) when slots are full instead of refetching the board.
- Markdown import IDs use the file name, not its absolute path; `--namespace` overrides it.
- The theme choice persists and follows `prefers-color-scheme` on first visit.

### Added

- `kanban-board` packaging (`pyproject.toml`; `kanban-server`, `kanban`, `kanban-mcp` commands), `SECURITY.md`, MCP `stuck_cards` tool, `docs/api.md`.
- MCP stdio server (`python -m app.mcp`) with `list_cards`, `add_card`, `move_card` and `flow_stats`; `move_card` honours If-Match revisions.
- Five-column Kanban board with touch drag, swipe navigation, filters, and quick-add.
- Custom image backgrounds with presets, file uploads, and adjustable scrim.
- Separate public demo mount, per-user boards, and optional HTTP Basic Auth.
- Workflow insights with a Monte Carlo completion forecast and historical deadlines.
- JSON board backup and restore, plus a CLI for adding cards and exporting Markdown.
- Versioned container release workflow and an HTTP health endpoint.
- Keyboard card moves through the card editor and CLI import for Markdown task lists.
- Board imports enforce the five fixed columns and restore their built-in metadata.
- Standalone Docker persists private boards and uploads. Releases publish the image tested in CI.

- Concurrent server writes use atomic JSON replacement and per-board locks.
- Public demo data and uploads use reserved paths. Upload quota checks reclaim unused files.
- Historical deadline checks use the workload unfinished at each checkpoint.
- Cancelled drags discard the move. Delayed saves preserve subsequent drafts.
