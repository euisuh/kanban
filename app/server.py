from __future__ import annotations

import base64
from email import policy
from email.parser import BytesParser
from functools import lru_cache
import json
import math
import mimetypes
import os
import re
import secrets
import time
import uuid
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import socket
from threading import BoundedSemaphore, Lock, Timer
from time import monotonic
from urllib.parse import parse_qs, quote, unquote, urlparse

from .flow import flow_stats, stuck_cards
from .storage import _validate_card, BoardConflict, BoardQuotaError, BoardStore, default_board, CardNotFound, DEMO_MAX_BYTES, HISTORY_DEFAULT_LIMIT, HISTORY_MAX_LIMIT, UPLOAD_BACKGROUND_RE
from .trello import convert_trello


ROOT = Path(__file__).resolve().parent
STATIC = ROOT / "static"
DEFAULT_UPLOADS = "data/.uploads"
ALLOWED_UPLOAD_MIME = {"image/jpeg", "image/png", "image/webp", "image/gif"}
MAX_UPLOAD_BYTES = 10 * 1024 * 1024  # 10 MB
MAX_UPLOAD_STORAGE_BYTES = 100 * 1024 * 1024  # per board
MAX_UPLOAD_FILES = 100
GENERATED_UPLOAD_RE = re.compile(r"[0-9a-f]{32}\.(?:jpg|png|webp|gif)")
UPLOAD_GRACE_SECONDS = 600  # quota cleanup spares uploads newer than this
REQUEST_TIMEOUT = 10  # seconds
MAX_JSON_BYTES = 1024 * 1024  # 1 MiB
MAX_IMPORT_BYTES = 16 * MAX_JSON_BYTES
MAX_REQUESTS = 128
MAX_BATCH_CARDS = 500
_event_slots = BoundedSemaphore(32)
_demo_event_slots = BoundedSemaphore(4)
EVENTS_PER_BOARD = 3
_board_event_slots: dict[str, BoundedSemaphore] = {}

_MIME_TO_EXT = {
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
    "image/gif": ".gif",
}


def _is_valid_image_bytes(data: bytes) -> bool:
    if data[:3] == b"\xff\xd8\xff":
        return True  # JPEG
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return True  # PNG
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return True  # GIF
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return True  # WEBP
    return False


class UploadConfigurationError(RuntimeError):
    pass


def _uploads_root(username: str) -> Path:
    root = Path(os.environ.get("KANBAN_UPLOADS", DEFAULT_UPLOADS)).resolve()
    if root.is_relative_to(STATIC):
        raise UploadConfigurationError("Upload storage must be outside the static directory")
    owner = root / ".demo" if _is_demo(username) else (root / ".users" / username if username else root)
    if owner.resolve() != owner:
        raise UploadConfigurationError("Upload storage may not use symlinked owner directories")
    return owner


_upload_lock = Lock()


_demo_reset_at: dict[str, float] = {}


def _reset_demo_if_due(key: str, store: BoardStore, uploads: Path) -> None:
    """Restore the public demo board every KANBAN_DEMO_RESET_MINUTES (unset/0 = never)."""
    try:
        minutes = float(os.environ.get("KANBAN_DEMO_RESET_MINUTES", "0"))
    except ValueError:
        return
    if not math.isfinite(minutes) or minutes <= 0:
        return
    with _store_cache_lock:
        if monotonic() - _demo_reset_at.get(key, 0) < minutes * 60:
            return
        _demo_reset_at[key] = math.inf
    try:
        with _upload_lock:
            store.save(default_board())
            if uploads.is_dir() and not uploads.is_symlink():
                for entry in uploads.iterdir():
                    if GENERATED_UPLOAD_RE.fullmatch(entry.name) and not entry.is_symlink() and entry.is_file():
                        entry.unlink(missing_ok=True)
    finally:
        with _store_cache_lock:
            _demo_reset_at[key] = monotonic()


def _background_upload(settings: dict) -> str:
    bg = settings.get("background")
    if isinstance(bg, dict) and bg.get("type") == "upload":
        value = bg.get("value")
        if isinstance(value, str) and UPLOAD_BACKGROUND_RE.fullmatch(value.strip()):
            return value.strip().removeprefix("/uploads/")
    return ""


def _remove_replaced_upload(uploads: Path, previous: str, settings: dict) -> None:
    if previous and previous != _background_upload(settings):
        try:
            (uploads / previous).unlink(missing_ok=True)
        except OSError as exc:
            print(f"Could not remove replaced upload: {exc}")


def _base_path() -> str:
    raw = os.environ.get("KANBAN_BASE_PATH", "").strip()
    if not raw or raw == "/":
        return ""
    return "/" + raw.strip("/")


def _demo_base_path() -> str:
    raw = os.environ.get("KANBAN_DEMO_BASE_PATH", "").strip()
    if not raw or raw == "/":
        return ""
    return "/" + raw.strip("/")


def _known_base_paths() -> tuple[str, ...]:
    return tuple(sorted(filter(None, (_demo_base_path(), _base_path())), key=len, reverse=True))


def _mount_for(path: str) -> str:
    return next(
        (base for base in _known_base_paths() if path == base or path.startswith(base + "/")),
        "",
    )


def _strip_base_path(path: str) -> str:
    return path[len(_mount_for(path)):] or "/"


_USERNAME_RE = re.compile(r'^[A-Za-z0-9_-]{1,64}$')

# Module-level store cache so concurrent requests share one lock per user.
_store_cache: dict[str, BoardStore] = {}
_store_cache_lock = Lock()


def _parse_credentials() -> dict[str, str] | None:
    return _parse_credentials_cached(
        os.environ.get("KANBAN_CREDENTIALS", ""), os.environ.get("KANBAN_CREDENTIAL", "")
    )


@lru_cache(maxsize=8)  # keyed on the raw env values: parsed and warned about once, not per request
def _parse_credentials_cached(raw: str, single: str) -> dict[str, str] | None:
    """Return {username: password} dict, or None if no credential env vars set.

    Returns None  → no-auth mode (open access).
    Returns {}    → credentials configured but all malformed → fail closed.
    Returns {...} → valid credentials.
    """
    if raw:
        result: dict[str, str] = {}
        for entry in raw.split(","):
            entry = entry.strip()
            if ":" not in entry:
                print("WARNING: malformed KANBAN_CREDENTIALS entry (no colon), skipping")
                continue
            username, password = entry.split(":", 1)
            if not password:
                raise ValueError("KANBAN_CREDENTIALS passwords must be nonempty")
            if not username:
                print("WARNING: empty username in KANBAN_CREDENTIALS entry, skipping")
                continue
            if not _USERNAME_RE.match(username):
                print(f"WARNING: invalid username {username!r} in KANBAN_CREDENTIALS, skipping")
                continue
            if username in result:
                print(f"WARNING: duplicate username {username!r} in KANBAN_CREDENTIALS, last entry wins")
            result[username] = password
        return result  # may be empty dict → fail closed
    # backward compat: single credential
    if single:
        if ":" not in single:
            print("WARNING: malformed KANBAN_CREDENTIAL (no colon) — auth disabled, fail closed")
            return {}
        username, password = single.split(":", 1)
        if not password.strip():
            raise ValueError("KANBAN_CREDENTIAL password must be nonempty")
        if not username or not _USERNAME_RE.match(username):
            print("WARNING: invalid username in KANBAN_CREDENTIAL — fail closed")
            return {}
        return {username: password}
    return None  # no credential vars set → no-auth mode


def _parse_demo_credential() -> tuple[str, str] | None:
    raw = os.environ.get("KANBAN_DEMO_CREDENTIAL", "")
    if not raw:
        return None
    if ":" not in raw:
        print("WARNING: malformed KANBAN_DEMO_CREDENTIAL (no colon), skipping")
        return None
    username, password = raw.split(":", 1)
    if not password or not _USERNAME_RE.fullmatch(username):
        print("WARNING: invalid KANBAN_DEMO_CREDENTIAL, skipping")
        return None
    return username, password


def _validate_config() -> None:
    demo = _parse_demo_credential()
    demo_path = _demo_base_path()
    if (demo_path or os.environ.get("KANBAN_DEMO_CREDENTIAL")) and demo is None:
        raise ValueError("Set a valid KANBAN_DEMO_CREDENTIAL to enable the demo")
    usernames = list(_parse_credentials() or {})
    if demo:
        usernames.append(demo[0])
    if len({name.casefold() for name in usernames}) != len(usernames):
        raise ValueError("Board usernames must be distinct, including the demo username")
    if demo:
        root = Path(os.environ.get("KANBAN_DATA_ROOT", "data")).resolve()
        demo_board = (root / ".demo" / "board.json").resolve()
        demo_uploads = _uploads_root(demo[0])
        if demo_board.is_relative_to(demo_uploads) or demo_uploads.is_relative_to(demo_board):
            raise ValueError("Demo and private board and upload paths must be distinct")
        private_users = list(_parse_credentials() or {}) if os.environ.get("KANBAN_CREDENTIALS") else [""]
        for username in private_users:
            private_board = (
                root / username / "board.json" if username
                else Path(os.environ.get("KANBAN_DATA", "data/board.json"))
            ).resolve()
            if private_board.is_relative_to(demo_board.parent):
                raise ValueError("Demo and private board files must be distinct")
            if (private_board.is_relative_to(demo_uploads) or demo_uploads.is_relative_to(private_board)
                    or demo_board.is_relative_to(_uploads_root(username))):
                raise ValueError("Demo and private board and upload paths must be distinct")
    if demo_path and demo_path == _base_path():
        raise ValueError("Demo and private base paths must be distinct")
    _uploads_root("")


def _parse_multipart(data: bytes, boundary: bytes) -> tuple[bytes, str, str]:
    message = BytesParser(policy=policy.default).parsebytes(
        b"Content-Type: multipart/form-data; boundary="
        + boundary
        + b"\r\nMIME-Version: 1.0\r\n\r\n"
        + data
    )
    if not message.is_multipart():
        return b"", "application/octet-stream", ".bin"

    first_readable_part = None
    for part in message.iter_parts():
        payload = part.get_payload(decode=True)
        if payload is None:
            continue
        mime = part.get_content_type().lower()
        parsed = (payload, mime, _MIME_TO_EXT.get(mime, ".bin"))
        if part.get_filename() or part.get_param("name", header="content-disposition") == "file":
            return parsed
        if first_readable_part is None:
            first_readable_part = parsed
    return first_readable_part or (b"", "application/octet-stream", ".bin")


def _is_demo(username: str) -> bool:
    demo = _parse_demo_credential()
    return bool(demo and username == demo[0])


class KanbanServer(ThreadingHTTPServer):
    def __init__(self, *args, **kwargs):
        self._request_slots = BoundedSemaphore(MAX_REQUESTS)
        super().__init__(*args, **kwargs)

    def process_request(self, request, client_address):
        if not self._request_slots.acquire(blocking=False):
            try:
                request.setblocking(False)
                request.send(b"HTTP/1.0 503 Service Unavailable\r\nContent-Length: 0\r\n\r\n")
            except OSError:
                pass
            finally:
                self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self._request_slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._request_slots.release()


class KanbanHandler(BaseHTTPRequestHandler):
    # Override in tests to control where board files land.
    data_root: Path | None = None
    demo_request = False

    def setup(self) -> None:
        self.request.settimeout(REQUEST_TIMEOUT)
        super().setup()

    def _request_username(self) -> str | None:
        parsed = urlparse(self.path)
        mount = _mount_for(parsed.path)
        if mount and mount == _demo_base_path():
            demo = _parse_demo_credential()
            if demo is None or any(
                name.casefold() == demo[0].casefold() for name in (_parse_credentials() or {})
            ):
                self._json(HTTPStatus.SERVICE_UNAVAILABLE, {"error": "Demo unavailable"})
                return None
            self.demo_request = True
            return demo[0]
        username = self._authorized()
        self.demo_request = username is not None and _is_demo(username)
        return username

    def _get_store(self, username: str) -> BoardStore:
        demo = _is_demo(username)
        if demo or (username and os.environ.get("KANBAN_CREDENTIALS")):
            root = (self.__class__.data_root or Path(
                os.environ.get("KANBAN_DATA_ROOT", "data")
            )).resolve()
            owner = root / (".demo" if demo else username)
            board_path = (owner / "board.json").resolve()
            # Reject symlinks that could alias another board.
            if board_path != owner / "board.json":
                raise ValueError("Invalid username")
            cache_key = str(board_path)
            with _store_cache_lock:
                if cache_key not in _store_cache:
                    _store_cache[cache_key] = BoardStore(board_path, demo=demo)
                    _demo_reset_at[cache_key] = monotonic()
                store = _store_cache[cache_key]
            if demo:
                _reset_demo_if_due(cache_key, store, _uploads_root(username))
            return store
        # no-auth fallback — honour legacy KANBAN_DATA
        if self.__class__.data_root is not None:
            board_path = (self.__class__.data_root / "board.json").resolve()
        else:
            board_path = Path(os.environ.get("KANBAN_DATA", "data/board.json")).resolve()
        cache_key = str(board_path)
        with _store_cache_lock:
            if cache_key not in _store_cache:
                _store_cache[cache_key] = BoardStore(board_path)
            return _store_cache[cache_key]

    def do_HEAD(self) -> None:
        self._get(send_body=False)

    def do_GET(self) -> None:
        self._get()

    def _get(self, send_body: bool = True) -> None:
        parsed = urlparse(self.path)
        path = _strip_base_path(parsed.path)
        if path == "/healthz":
            self._json(HTTPStatus.OK, {"ok": True}, send_body=send_body)
            return
        username = self._request_username()
        if username is None:
            return
        store = self._get_store(username)
        if path in ("/api/board", "/api/board/export"):
            board = store.load()
            revision = board.pop("revision")
            board.pop("cardRevisions")
            self._json(HTTPStatus.OK, board, send_body=send_body, attachment=path.endswith("/export"),
                       etag=f'"{revision}"')
            return
        if path == "/api/history":
            query = parse_qs(parsed.query)
            try:
                since = int(query.get("since", ["0"])[0])
                limit = int(query.get("limit", [str(HISTORY_DEFAULT_LIMIT)])[0])
            except ValueError:
                raise ValueError("since and limit must be integers") from None
            if since < 0 or not 0 < limit <= HISTORY_MAX_LIMIT:
                raise ValueError(f"since >= 0 and 1 <= limit <= {HISTORY_MAX_LIMIT} required")
            self._json(HTTPStatus.OK, store.history(since, limit), send_body=send_body)
            return
        if path == "/api/stuck":
            try:
                min_days = float(parse_qs(parsed.query).get("min_days", ["3"])[0])
            except ValueError:
                raise ValueError("min_days must be a number") from None
            if not 0 <= min_days < 36500:
                raise ValueError("min_days must be between 0 and 36500")
            cards = store.load()["cards"]
            self._json(HTTPStatus.OK, stuck_cards(cards, store.iter_history(), time.time(), min_days), send_body=send_body)
            return
        if path == "/api/flow":
            self._json(HTTPStatus.OK, flow_stats(store.iter_history(), now=time.time()), send_body=send_body)
            return
        if path == "/api/events" and send_body:
            self._events(store, parsed.query)
            return
        self._serve_page(parsed.path, username, send_body=send_body)

    def _events(self, store: BoardStore, initial_revision: str) -> None:
        slots = _demo_event_slots if store.demo else _event_slots
        with _store_cache_lock:
            board_slots = _board_event_slots.setdefault(str(store.path), BoundedSemaphore(EVENTS_PER_BOARD))
        if not board_slots.acquire(blocking=False):
            self._json(HTTPStatus.SERVICE_UNAVAILABLE, {"error": "Live sync is busy"})
            return
        if not slots.acquire(blocking=False):
            board_slots.release()
            self._json(HTTPStatus.SERVICE_UNAVAILABLE, {"error": "Live sync is busy"})
            return
        try:
            last_seen = self.headers.get("Last-Event-ID", initial_revision)
            revision = store.wait_for_revision(last_seen, timeout=15)
            event = "retry: 1000\n"
            if str(revision) != last_seen:
                event += f"id: {revision}\ndata: {revision}\n"
            body = (event + "\n").encode("ascii")
            self.send_response(HTTPStatus.OK)
            self._security_headers()
            self.send_header("content-type", "text/event-stream")
            self.send_header("cache-control", "no-store")
            self.send_header("x-accel-buffering", "no")
            self.send_header("content-length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except OSError:
            self.close_connection = True
        finally:
            slots.release()
            board_slots.release()

    def _serve_page(self, path: str, username: str, send_body: bool = True) -> None:
        if path in _known_base_paths():
            self.send_response(HTTPStatus.PERMANENT_REDIRECT)
            self.send_header("location", quote(path, safe="/") + "/")
            self.send_header("content-length", "0")
            self.end_headers()
            return
        self._static(_strip_base_path(path), username, send_body)

    def do_POST(self) -> None:
        if not self._check_origin():
            return
        username = self._request_username()
        if username is None:
            return
        store = self._get_store(username)
        parsed = urlparse(self.path)
        path = _strip_base_path(parsed.path)

        if path == "/api/board/import":
            payload = self._payload(DEMO_MAX_BYTES if store.demo else MAX_IMPORT_BYTES, quota=store.demo)
            options = parse_qs(parsed.query, keep_blank_values=True)
            if options.get("mode") == ["merge"]:
                dry_run = options.get("dry-run") == ["1"]
                if set(options) - {"mode", "dry-run", "map"} or ("dry-run" in options and not dry_run):
                    raise ValueError("Invalid Trello merge options")
                if_match = self.headers.get("If-Match")
                if not dry_run and if_match is None:
                    self._json(HTTPStatus.PRECONDITION_REQUIRED, {"error": "Merge requires an If-Match revision"})
                    return
                cards, skipped, truncated, _ = convert_trello(payload, options.get("map", []))
                added, revision = store.merge_cards(cards, if_match=None if dry_run else if_match)
                self._json(HTTPStatus.OK, {
                    "added": len(added), "skipped": skipped + len(cards) - len(added),
                    "truncated": len(truncated.intersection(added)),
                }, etag=f'"{revision}"')
                return
            if options:
                raise ValueError("Unsupported import options")
            if_match = self.headers.get("If-Match")
            if if_match is None:
                self._json(HTTPStatus.PRECONDITION_REQUIRED, {"error": "Import requires an If-Match revision"})
                return
            uploads = _uploads_root(username)
            with _upload_lock:
                previous = _background_upload(store.load()["settings"])
                settings = payload.get("settings")
                filename = _background_upload(settings) if isinstance(settings, dict) else ""
                if filename and not self._has_upload(uploads, filename):
                    settings["background"].update(type="none", value="")
                imported = store.import_board(payload, if_match=if_match)
                _remove_replaced_upload(uploads, previous, imported["settings"])
            revision = imported.pop("revision")
            imported.pop("cardRevisions")
            self._json(HTTPStatus.OK, imported, etag=f'"{revision}"')
            return

        if path == "/api/cards/batch":
            payload = self._payload()
            cards = payload.get("cards")
            if not isinstance(cards, list) or not 0 < len(cards) <= MAX_BATCH_CARDS:
                raise ValueError(f"cards must be a list of 1–{MAX_BATCH_CARDS} cards")
            if_match = self.headers.get("If-Match")
            if if_match is None:
                self._json(HTTPStatus.PRECONDITION_REQUIRED, {"error": "Batch add requires an If-Match revision"})
                return
            now = int(time.time())
            ids = [_validate_card(card) for card in cards]
            if len(set(ids)) != len(ids):
                raise ValueError("Duplicate card ID in batch")
            for card in cards:
                card.setdefault("createdAt", now)
                if card["column"] == "done":
                    card.setdefault("completedAt", now)
            added, revision = store.merge_cards(cards, if_match=if_match)  # existing IDs are skipped: retries are safe
            self._json(HTTPStatus.OK, {"added": len(added), "skipped": len(cards) - len(added)},
                       etag=f'"{revision}"')
            return

        if path == "/api/cards/restore":
            payload = self._payload()
            with store.lock:
                card_id = store.restore_card(payload.get("card"), payload.get("beforeId"))
                revision = store.revision
            self._json(HTTPStatus.CREATED, {"id": card_id}, etag=f'"{revision}"')
            return

        if path == "/api/cards":
            payload = self._payload()
            priority = payload.get("priority", 4)
            if not isinstance(priority, int) or isinstance(priority, bool):
                raise ValueError("Priority must be 1–4")
            with store.lock:
                card = store.create_card(
                    payload.get("title", ""),
                    payload.get("notes", ""),
                    str(payload.get("column", "backlog")),
                    project=payload.get("project", ""),
                    priority=priority,
                )
                revision = store.revision
            self._json(HTTPStatus.CREATED, card, etag=f'"{revision}"')
            return

        if path == "/api/upload":
            content_type = self.headers.get("content-type", "")
            if self.headers.get_content_type() != "multipart/form-data":
                self._json(HTTPStatus.BAD_REQUEST, {"error": "multipart/form-data required"})
                return
            length = self._body_length()
            if length > MAX_UPLOAD_BYTES:
                self._json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"error": "File too large (max 10 MB)"})
                return
            boundary = None
            for part in content_type.split(";"):
                part = part.strip()
                if part.startswith("boundary="):
                    boundary = part[9:].strip('"')
            if not boundary:
                self._json(HTTPStatus.BAD_REQUEST, {"error": "Missing boundary"})
                return
            file_data, mime, ext = _parse_multipart(self._read_body(length), boundary.encode())
            if not file_data:
                self._json(HTTPStatus.BAD_REQUEST, {"error": "Empty or unreadable file"})
                return
            if mime not in ALLOWED_UPLOAD_MIME:
                self._json(HTTPStatus.BAD_REQUEST, {"error": "Unsupported image type"})
                return
            if not _is_valid_image_bytes(file_data):
                self._json(HTTPStatus.BAD_REQUEST, {"error": "Invalid image file"})
                return
            uploads = _uploads_root(username)
            filename = uuid.uuid4().hex + ext
            try:
                with _upload_lock:
                    uploads.mkdir(parents=True, exist_ok=True)
                    files = [entry for entry in uploads.iterdir()
                             if UPLOAD_BACKGROUND_RE.fullmatch(f"/uploads/{entry.name}")
                             and not entry.is_symlink() and entry.is_file()]
                    used = sum(entry.stat().st_size for entry in files)
                    if len(files) >= MAX_UPLOAD_FILES or used + len(file_data) > MAX_UPLOAD_STORAGE_BYTES:
                        active = _background_upload(store.load()["settings"])
                        for entry in files:
                            if entry.name != active and time.time() - entry.stat().st_mtime > UPLOAD_GRACE_SECONDS:
                                entry.unlink()
                        files = [entry for entry in files if entry.exists()]
                        used = sum(entry.stat().st_size for entry in files)
                    if len(files) >= MAX_UPLOAD_FILES or used + len(file_data) > MAX_UPLOAD_STORAGE_BYTES:
                        self._json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"error": "Upload quota exceeded"})
                        return
                    target = uploads / filename
                    handle = target.open("xb")
                    try:
                        with handle:
                            handle.write(file_data)
                    except OSError:
                        target.unlink()
                        raise
            except OSError:
                self._json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": "Could not save upload"})
                return
            self._json(HTTPStatus.CREATED, {"path": f"/uploads/{filename}"})
            return

        self._json(HTTPStatus.NOT_FOUND, {"error": "Not found"})

    def do_PATCH(self) -> None:
        if not self._check_origin():
            return
        username = self._request_username()
        if username is None:
            return
        store = self._get_store(username)
        parsed = urlparse(self.path)
        path = _strip_base_path(parsed.path)
        if path == "/api/board/move":
            if_match = self.headers.get("If-Match")
            if if_match is None:
                self._json(HTTPStatus.PRECONDITION_REQUIRED, {"error": "Move requires an If-Match revision"})
                return
            move = self._payload()
            with store.lock:
                changed = store.move_card(move, if_match=if_match)
                etag = f'"{store.revision}"' if changed else None
            self._json(HTTPStatus.OK, changed, etag=etag)
            return

        prefix = "/api/cards/"
        if path.startswith(prefix):
            card_id = unquote(path[len(prefix):])
            patch = self._payload()
            with store.lock:
                card = store.update_card(card_id, patch, if_match=self.headers.get("If-Match"))
                revision = store.revision
            self._json(HTTPStatus.OK, card, etag=f'"{revision}"')
            return

        if path == "/api/board/settings":
            payload = self._payload()
            uploads = _uploads_root(username)
            with _upload_lock:
                previous = _background_upload(store.load()["settings"])
                filename = _background_upload(payload)
                if filename and not self._has_upload(uploads, filename):
                    raise ValueError("Background upload is unavailable; upload it again")
                with store.lock:
                    settings = store.update_settings(payload)
                    revision = store.revision
                _remove_replaced_upload(uploads, previous, settings)
            self._json(HTTPStatus.OK, settings, etag=f'"{revision}"')
            return

        self._json(HTTPStatus.NOT_FOUND, {"error": "Not found"})

    def do_DELETE(self) -> None:
        if not self._check_origin():
            return
        username = self._request_username()
        if username is None:
            return
        store = self._get_store(username)
        parsed = urlparse(self.path)
        path = _strip_base_path(parsed.path)
        prefix = "/api/cards/"
        if path.startswith(prefix):
            if_match = self.headers.get("If-Match")
            if if_match is None:
                self._json(HTTPStatus.PRECONDITION_REQUIRED, {"error": "Delete requires an If-Match revision"})
                return
            with store.lock:
                store.delete_card(unquote(path[len(prefix):]), if_match=if_match)
                revision = store.revision
            self._json(HTTPStatus.NO_CONTENT, None, etag=f'"{revision}"')
            return

        self._json(HTTPStatus.NOT_FOUND, {"error": "Not found"})

    def _authorized(self) -> str | None:
        """Returns username (or '' for no-auth mode) on success; sends 401 and returns None on failure."""
        credentials = _parse_credentials()
        demo = _parse_demo_credential()
        # Demo credential joins an existing credential set only; a no-auth private board stays open.
        if demo and credentials is not None and not any(
            name.casefold() == demo[0].casefold() for name in credentials
        ):
            credentials = {**credentials, demo[0]: demo[1]}
        if credentials is None:
            return ""  # no credential env vars → open access
        # Empty dict means vars were set but all entries were malformed → fail closed.
        if credentials:
            header = self.headers.get("authorization", "")
            # Parse claimed username from Basic header to avoid loop timing leak.
            if header.startswith("Basic "):
                try:
                    decoded = base64.b64decode(header[6:]).decode("utf-8")
                    claimed_user, _, claimed_pass = decoded.partition(":")
                except Exception:
                    claimed_user = claimed_pass = ""
                expected_pass = credentials.get(claimed_user)
                if (
                    expected_pass is not None
                    and claimed_user
                    and secrets.compare_digest(claimed_pass.encode(), expected_pass.encode())
                ):
                    return claimed_user

        body = b"Authentication required\n"
        self.send_response(HTTPStatus.UNAUTHORIZED)
        self.send_header("www-authenticate", 'Basic realm="Kanban"')
        self.send_header("content-type", "text/plain; charset=utf-8")
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
        return None

    def _host_allowed(self) -> bool:
        """Reject a Host header that is not ours, so a DNS-rebound page cannot talk to the board.

        Loopback names and KANBAN_HOST always pass (health checks, local proxies); KANBAN_ORIGIN adds
        its host. A request with no Host (HTTP/1.0) cannot come from a browser."""
        hosts = self.headers.get_all("host", [])
        if not hosts:
            return True
        try:
            host = urlparse(f"//{hosts[0]}").hostname if len(hosts) == 1 else None
        except ValueError:
            host = None
        allowed = {"localhost", "127.0.0.1", "::1", os.environ.get("KANBAN_HOST", "127.0.0.1").lower()}
        allowed.add((urlparse(os.environ.get("KANBAN_ORIGIN", "")).hostname or "").lower())
        return host is not None and host.lower() in allowed

    def _check_origin(self) -> bool:
        origins = self.headers.get_all("origin", [])
        expected = os.environ.get("KANBAN_ORIGIN") or f"http://{self.headers.get('host', '')}"
        if (self.headers.get("sec-fetch-site") == "cross-site"
                or (origins and [origin.lower() for origin in origins] != [expected.lower()])):
            self._json(HTTPStatus.FORBIDDEN, {"error": "Cross-origin write rejected"})
            return False
        return True

    def _body_length(self) -> int:
        lengths = self.headers.get_all("content-length", [])
        if (self.headers.get("transfer-encoding") is not None or len(lengths) != 1
                or not re.fullmatch(r"[0-9]+", lengths[0]) or int(lengths[0]) <= 0):
            raise ValueError("Positive Content-Length required")
        return int(lengths[0])

    def _read_body(self, length: int) -> bytes:
        deadline = monotonic() + REQUEST_TIMEOUT
        body = bytearray()
        try:
            while len(body) < length:
                remaining = deadline - monotonic()
                if remaining <= 0:
                    raise TimeoutError
                self.connection.settimeout(remaining)
                chunk = self.rfile.read1(min(65536, length - len(body)))
                if not chunk:
                    raise ValueError("Incomplete request body")
                body.extend(chunk)
        finally:
            self.connection.settimeout(REQUEST_TIMEOUT)
        return bytes(body)

    @staticmethod
    def _has_upload(uploads: Path, filename: str) -> bool:
        target = uploads / filename
        return not target.is_symlink() and target.is_file()

    def _payload(self, max_bytes: int = MAX_JSON_BYTES, *, quota: bool = False) -> dict[str, object]:
        if self.headers.get_content_type() != "application/json":
            raise ValueError("application/json required")
        length = self._body_length()
        if length > max_bytes:
            error = BoardQuotaError if quota else ValueError
            raise error("Request body too large")
        try:
            payload = json.loads(self._read_body(length).decode("utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise ValueError("Invalid JSON") from exc
        if not isinstance(payload, dict):
            raise ValueError("JSON object required")
        return payload

    def _static(self, path: str, username: str, send_body: bool = True) -> None:
        if path.startswith("/uploads/"):
            if not UPLOAD_BACKGROUND_RE.fullmatch(path):
                self.send_error(HTTPStatus.NOT_FOUND)
                return
            root = _uploads_root(username)
            target = root / path.removeprefix("/uploads/")
            if target.is_symlink():
                self.send_error(HTTPStatus.NOT_FOUND)
                return
        else:
            root = STATIC
            relative = "index.html" if path in {"", "/"} else path.lstrip("/")
            target = (root / relative).resolve()
            if target.is_relative_to(root / "uploads"):
                self.send_error(HTTPStatus.NOT_FOUND)
                return
        if root not in target.parents and target != root:
            self.send_error(HTTPStatus.FORBIDDEN)
            return
        if not target.exists() or not target.is_file():
            self.send_error(HTTPStatus.NOT_FOUND)
            return

        mime, _ = mimetypes.guess_type(str(target))
        try:
            body = target.read_bytes()
        except FileNotFoundError:
            self.send_error(HTTPStatus.NOT_FOUND)
            return
        self.send_response(HTTPStatus.OK)
        self.send_header("content-type", mime or "application/octet-stream")
        self._security_headers()
        self.send_header("cache-control", "no-store")
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        if send_body:
            self.wfile.write(body)

    def _security_headers(self) -> None:
        images = "'self' data:" if self.demo_request else "'self' https: data:"
        self.send_header("x-content-type-options", "nosniff")
        self.send_header("x-frame-options", "DENY")
        self.send_header("content-security-policy",
                         f"frame-ancestors 'none'; default-src 'self'; img-src {images}; "
                         "style-src 'self' 'unsafe-inline' ; "
                         "font-src 'self'")

    def _json(
        self, status: HTTPStatus, body: object | None, send_body: bool = True, attachment: bool = False,
        etag: str | None = None,
    ) -> None:
        data = b"" if body is None else json.dumps(body, allow_nan=False).encode("utf-8")
        self.send_response(status)
        self._security_headers()
        if etag is not None:
            self.send_header("etag", etag)
            if self.demo_request:
                self.send_header("x-kanban-demo", "1")
        if body is None:
            self.send_header("content-length", "0")
            self.end_headers()
            return
        self.send_header("content-type", "application/json")
        if attachment:
            self.send_header("content-disposition", 'attachment; filename="kanban-board.json"')
        self.send_header("cache-control", "no-store")
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        if send_body:
            self.wfile.write(data)

    def send_response(self, *args, **kwargs) -> None:
        self._response_started = True
        super().send_response(*args, **kwargs)

    def parse_request(self) -> bool:
        ok = False
        try:
            ok = super().parse_request()  # reads the headers
        finally:
            self._header_timer.cancel()
        if ok and not self._host_allowed():
            self._json(HTTPStatus.MISDIRECTED_REQUEST, {"error": "Host not allowed; set KANBAN_ORIGIN"})
            self.close_connection = True
            return False
        return ok

    def _abort_slow_request(self) -> None:
        try:
            self.connection.shutdown(socket.SHUT_RDWR)  # unblocks the reader; the connection then closes
        except OSError:
            pass

    def handle_one_request(self) -> None:
        self._response_started = False
        # REQUEST_TIMEOUT resets on every read; this caps request line + headers in total (slowloris).
        self._header_timer = Timer(REQUEST_TIMEOUT, self._abort_slow_request)
        self._header_timer.daemon = True
        self._header_timer.start()
        try:
            super().handle_one_request()
        except Exception as exc:
            if self._response_started:  # a second status line would corrupt the response
                print(f"ERROR after response started: {exc!r}")
                self.close_connection = True
                return
            self._handle_error(exc)
        finally:
            self._header_timer.cancel()

    def _handle_error(self, error: Exception) -> None:
        try:
            raise error
        except CardNotFound:
            self._json(HTTPStatus.NOT_FOUND, {"error": "Card not found"})
        except BoardConflict as exc:
            self._json(HTTPStatus.CONFLICT, {"error": str(exc)})
        except BoardQuotaError as exc:
            self._json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"error": str(exc)})
        except ValueError as exc:
            self._json(HTTPStatus.BAD_REQUEST, {"error": str(exc).strip("'")})
        except Exception as exc:  # e.g. unreadable board file; keep the connection answerable
            print(f"ERROR: {exc!r}")
            self._json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": "Internal server error"})


def main() -> None:
    try:
        _validate_config()
    except (ValueError, UploadConfigurationError) as exc:
        raise SystemExit(str(exc)) from exc
    host = os.environ.get("KANBAN_HOST", "127.0.0.1")
    port = int(os.environ.get("KANBAN_PORT", "8080"))
    server = KanbanServer((host, port), KanbanHandler)
    print(f"Kanban running at http://{host}:{port}")
    server.serve_forever()


if __name__ == "__main__":
    main()
