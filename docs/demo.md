# Public demo deployment

Set `KANBAN_DEMO_RESET_MINUTES=60` to reset visitor edits and remove generated demo uploads on the first request after each hour. Keep board files outside the demo upload directory.

1. Deploy a tested release behind your TLS proxy. Set `KANBAN_IMAGE` to its digest reference from the release workflow summary. Set `KANBAN_DEMO_BASE_PATH=/kanban/demo`, configure a distinct `KANBAN_DEMO_CREDENTIAL` through the host's existing secret configuration, and set `KANBAN_ORIGIN` to the public origin.
2. Forward the full demo path to Kanban and verify that the demo mount works anonymously. Verify that the private board still requires its own credentials. Demo data uses the reserved `.demo` directories under the board and upload roots.
3. Populate the demo using public sample tasks. Export its JSON to a file outside the application's data directory, such as `/srv/kanban/demo-seed.json`. Use a preset background so the seed has no dependency on uploaded files.
4. Schedule the seed restore against the loopback demo endpoint. This uses the same atomic board import as the UI and leaves the private board accessible throughout the reset.

Demo imports are capped at 1 MiB and 200 cards. Use a preset or an uploaded image for the demo background. The demo rejects remote image URLs and its Content Security Policy limits images to the same origin and local data previews.

Run this script from cron with the host-local paths and port. A concurrent edit returns HTTP 409 and the next scheduled run can try again.

```sh
set -eu
url=http://127.0.0.1:8097/kanban/demo/api/board
etag=$(curl -fsSI --max-time 30 "$url" | awk 'tolower($1) == "etag:" {sub(/\r$/, "", $2); print $2}')
test -n "$etag"
curl -fsS --max-time 30 -H 'Content-Type: application/json' -H "If-Match: $etag" \
  --data-binary @/srv/kanban/demo-seed.json "$url/import" >/dev/null
```

After checking the reset on the deployed host, add the verified public demo URL below the README badge.
