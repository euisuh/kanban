# Changelog

Changes are grouped using [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).
Releases use [Semantic Versioning](https://semver.org/).

## Unreleased

### Added

- Five-column Kanban board with touch drag, swipe navigation, filters, and quick-add.
- Custom image backgrounds with presets, file uploads, and adjustable scrim.
- Separate public demo mount, per-user boards, and optional HTTP Basic Auth.
- Workflow insights with a Monte Carlo completion forecast and historical deadlines.
- JSON board backup and restore, plus a CLI for adding cards and exporting Markdown.
- Versioned container release workflow and an HTTP health endpoint.
- Keyboard card moves through the card editor and CLI import for Markdown task lists.

### Fixed

- Board imports enforce the five fixed columns and restore their built-in metadata.
- Standalone Docker persists private boards and uploads. Releases publish the image tested in CI.

- Concurrent server writes use atomic JSON replacement and per-board locks.
- Public demo data and uploads use reserved paths. Upload quota checks reclaim unused files.
- Historical deadline checks use the workload unfinished at each checkpoint.
- Cancelled drags discard the move. Delayed saves preserve subsequent drafts.
