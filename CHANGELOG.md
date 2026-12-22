# Changelog

Changes are grouped using [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).
Releases use [Semantic Versioning](https://semver.org/).

## [Unreleased]

## [1.0.0]

### Added

- Five-column Kanban board with touch drag, swipe navigation, filters, and quick-add.
- Custom image backgrounds with presets, file uploads, and adjustable scrim.
- Separate public demo mount, per-user boards, and optional HTTP Basic Auth.
- Workflow insights with a Monte Carlo completion forecast and historical deadlines.
- JSON board backup and restore, plus a CLI for adding cards and exporting Markdown.
- Versioned container release workflow and an HTTP health endpoint.

### Fixed

- Concurrent server writes use atomic JSON replacement and per-board locks.
- Public demo data and uploads use reserved paths. Upload quota checks reclaim unused files.
- Historical deadline checks use the workload unfinished at each checkpoint.
- Cancelled drags discard the move. Delayed saves preserve subsequent drafts.

[Unreleased]: https://github.com/euisuh/kanban/compare/v1.0.0...HEAD
[1.0.0]: https://github.com/euisuh/kanban/releases/tag/v1.0.0
