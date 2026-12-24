from __future__ import annotations

import base64
import http.client
import json
import os
import subprocess
import sys
import threading
import time
from contextlib import closing
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from app import server as server_module
from app.server import KanbanHandler, KanbanServer


class HandlerForTest(KanbanHandler):
    def log_message(self, fmt: str, *args: object) -> None:
        return


@pytest.fixture(autouse=True)
def isolate_uploads(tmp_path, monkeypatch):
    monkeypatch.setenv("KANBAN_UPLOADS", str(tmp_path / "uploads"))


def _clear_creds() -> tuple[str | None, str | None, str | None]:
    return (
        os.environ.pop("KANBAN_CREDENTIAL", None),
        os.environ.pop("KANBAN_CREDENTIALS", None),
        os.environ.pop("KANBAN_DEMO_CREDENTIAL", None),
    )


def _restore_creds(single: str | None, multi: str | None, demo: str | None) -> None:
    if single is not None:
        os.environ["KANBAN_CREDENTIAL"] = single
    if multi is not None:
        os.environ["KANBAN_CREDENTIALS"] = multi
    if demo is not None:
        os.environ["KANBAN_DEMO_CREDENTIAL"] = demo


def _png_bytes() -> bytes:
    return (
        b"\x89PNG\r\n\x1a\n"
        b"\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
        b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx"
        b"\x9cc\xf8\x0f\x00\x00\x01\x01\x00\x05\x18\xd8N"
        b"\x00\x00\x00\x00IEND\xaeB`\x82"
    )


def request(
    port: int, method: str, path: str, body: dict[str, Any] | None = None,
    auth: str | None = None, *, if_match: str | None = None,
) -> tuple[int, Any]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
    payload = json.dumps(body).encode("utf-8") if body is not None else None
    headers: dict[str, str] = {}
    if body is not None:
        headers["content-type"] = "application/json"
    if auth is not None:
        headers["authorization"] = auth
    if if_match is not None:
        headers["If-Match"] = if_match
    conn.request(method, path, body=payload, headers=headers)
    res = conn.getresponse()
    data = res.read()
    conn.close()
    try:
        parsed = json.loads(data.decode("utf-8")) if data else None
    except json.JSONDecodeError:
        parsed = data.decode("utf-8")
    return res.status, parsed


def board_etag(port, mount=""):
    with closing(http.client.HTTPConnection("127.0.0.1", port, timeout=2)) as conn:
        conn.request("GET", mount + "/api/board")
        response = conn.getresponse()
        assert response.status == 200
        return response.getheader("ETag")


def delete_request(port, path, mount=""):
    status, data = raw_request(port, "DELETE", path, {"If-Match": board_etag(port, mount)})
    return status, data or None


def _start(tmp_path: Path) -> tuple[ThreadingHTTPServer, threading.Thread, int]:
    HandlerForTest.data_root = tmp_path
    server = KanbanServer(("127.0.0.1", 0), HandlerForTest)
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    port = server.server_address[1]
    return server, thread, port


def _stop(server: ThreadingHTTPServer, thread: threading.Thread) -> None:
    HandlerForTest.data_root = None
    server.shutdown()
    thread.join(timeout=2)
    server.server_close()


def test_card_api_lifecycle(tmp_path: Path) -> None:
    saved = _clear_creds()
    server, thread, port = _start(tmp_path)
    try:
        status, board = request(port, "GET", "/api/board")
        assert status == 200
        assert board["columns"][0]["id"] == "backlog"

        status, card = request(
            port, "POST", "/api/cards",
            {"title": "Deploy", "notes": "homeserver", "column": "backlog"},
        )
        assert status == 201
        assert card["title"] == "Deploy"

        status, moved = request(port, "PATCH", f"/api/cards/{card['id']}", {"column": "doing"})
        assert status == 200
        assert moved["column"] == "doing"

        status, body = delete_request(port, f"/api/cards/{card['id']}")
        assert status == 204
        assert body is None
    finally:
        _restore_creds(*saved)
        _stop(server, thread)


def test_basic_auth_gate(tmp_path: Path) -> None:
    os.environ["KANBAN_CREDENTIAL"] = "kanban:secret"
    server, thread, port = _start(tmp_path)
    try:
        status, body = request(port, "GET", "/api/board")
        assert status == 401
        assert body == "Authentication required\n"

        auth = "Basic " + base64.b64encode(b"kanban:secret").decode()
        status, data = request(port, "GET", "/api/board", auth=auth)
        assert status == 200
        assert data["columns"][0]["id"] == "backlog"
    finally:
        os.environ.pop("KANBAN_CREDENTIAL", None)
        _stop(server, thread)


def test_single_credential_uses_legacy_data_file(tmp_path: Path) -> None:
    os.environ["KANBAN_CREDENTIAL"] = "kanban:secret"
    legacy_board = {
        "settings": {"background": {"type": "none", "value": "", "fit": "cover"}},
        "columns": [{"id": "backlog", "title": "Backlog", "accent": "#7c8a99"}],
        "cards": [
            {
                "id": "existing",
                "title": "Existing deploy board",
                "notes": "",
                "project": "",
                "priority": 4,
                "column": "backlog",
                "sortIndex": 0,
                "createdAt": 1,
                "updatedAt": 1,
            }
        ],
    }
    (tmp_path / "board.json").write_text(json.dumps(legacy_board), encoding="utf-8")
    server, thread, port = _start(tmp_path)
    auth = "Basic " + base64.b64encode(b"kanban:secret").decode()
    try:
        status, board = request(port, "GET", "/api/board", auth=auth)
        assert status == 200
        assert board["cards"][0]["title"] == "Existing deploy board"
        assert [column["id"] for column in board["columns"]] == ["backlog", "todo", "doing", "review", "done"]
        assert json.loads((tmp_path / "board.json").read_text(encoding="utf-8")) == legacy_board
        assert not (tmp_path / "kanban" / "board.json").exists()
    finally:
        os.environ.pop("KANBAN_CREDENTIAL", None)
        _stop(server, thread)


def test_per_user_boards_isolated(tmp_path: Path) -> None:
    os.environ["KANBAN_CREDENTIALS"] = "alice:pass1,bob:pass2"
    server, thread, port = _start(tmp_path)
    alice_auth = "Basic " + base64.b64encode(b"alice:pass1").decode()
    bob_auth = "Basic " + base64.b64encode(b"bob:pass2").decode()
    try:
        status, card = request(
            port, "POST", "/api/cards",
            {"title": "Alice task", "notes": "", "column": "backlog"},
            auth=alice_auth,
        )
        assert status == 201

        status, bob_board = request(port, "GET", "/api/board", auth=bob_auth)
        assert status == 200
        assert not any(c["title"] == "Alice task" for c in bob_board["cards"])

        status, alice_board = request(port, "GET", "/api/board", auth=alice_auth)
        assert status == 200
        assert any(c["title"] == "Alice task" for c in alice_board["cards"])

        status, _ = request(port, "GET", "/api/board")
        assert status == 401
    finally:
        os.environ.pop("KANBAN_CREDENTIALS", None)
        _stop(server, thread)


def test_demo_credential_adds_isolated_demo_board(tmp_path: Path) -> None:
    os.environ["KANBAN_CREDENTIAL"] = "kanban:secret"
    os.environ["KANBAN_DEMO_CREDENTIAL"] = "demo:demo"
    server, thread, port = _start(tmp_path)
    admin_auth = "Basic " + base64.b64encode(b"kanban:secret").decode()
    demo_auth = "Basic " + base64.b64encode(b"demo:demo").decode()
    try:
        status, card = request(
            port, "POST", "/api/cards",
            {"title": "Admin task", "notes": "", "column": "backlog"},
            auth=admin_auth,
        )
        assert status == 201

        status, demo_board = request(port, "GET", "/api/board", auth=demo_auth)
        assert status == 200
        assert not any(c["title"] == "Admin task" for c in demo_board["cards"])

        status, _ = request(
            port, "POST", "/api/cards",
            {"title": "Demo task", "notes": "", "column": "backlog"},
            auth=demo_auth,
        )
        assert status == 201
        assert (tmp_path / ".demo" / "board.json").exists()

        status, admin_board = request(port, "GET", "/api/board", auth=admin_auth)
        assert status == 200
        assert any(c["title"] == "Admin task" for c in admin_board["cards"])
        assert not any(c["title"] == "Demo task" for c in admin_board["cards"])
    finally:
        os.environ.pop("KANBAN_CREDENTIAL", None)
        os.environ.pop("KANBAN_DEMO_CREDENTIAL", None)
        _stop(server, thread)


def test_patch_board_settings(tmp_path: Path) -> None:
    saved = _clear_creds()
    server, thread, port = _start(tmp_path)
    try:
        status, body = request(
            port, "PATCH", "/api/board/settings",
            {"background": {"type": "url", "value": "https://example.com/bg.jpg", "fit": "cover"}},
        )
        assert status == 200
        assert body["background"]["type"] == "url"
        assert body["background"]["value"] == "https://example.com/bg.jpg"
    finally:
        _restore_creds(*saved)
        _stop(server, thread)


def test_card_api_accepts_project_and_priority(tmp_path: Path) -> None:
    saved = _clear_creds()
    server, thread, port = _start(tmp_path)
    try:
        status, card = request(
            port, "POST", "/api/cards",
            {"title": "Ship", "notes": "", "column": "backlog", "project": "Infra", "priority": 2},
        )
        assert status == 201
        assert card["project"] == "Infra"
        assert card["priority"] == 2
    finally:
        _restore_creds(*saved)
        _stop(server, thread)


def test_card_api_rejects_string_priority(tmp_path: Path) -> None:
    saved = _clear_creds()
    server, thread, port = _start(tmp_path)
    try:
        status, body = request(
            port, "POST", "/api/cards",
            {"title": "Ship", "notes": "", "column": "backlog", "priority": "2"},
        )
        assert status == 400
        assert body["error"] == "Priority must be 1–4"
    finally:
        _restore_creds(*saved)
        _stop(server, thread)


def test_patch_board_settings_rejects_unsafe_url(tmp_path: Path) -> None:
    saved = _clear_creds()
    server, thread, port = _start(tmp_path)
    try:
        status, body = request(
            port, "PATCH", "/api/board/settings",
            {"background": {"type": "url", "value": "javascript:alert(1)", "fit": "cover"}},
        )
        assert status == 400
        assert body["error"] == "background.value must be http(s), /uploads/<hex>.<ext>, or a preset id"
    finally:
        _restore_creds(*saved)
        _stop(server, thread)


def test_upload_valid_image(tmp_path: Path) -> None:
    saved = _clear_creds()
    server, thread, port = _start(tmp_path)
    try:
        png_bytes = _png_bytes()
        body = (
            b"--testboundary\r\n"
            b'Content-Disposition: form-data; name="file"; filename="test.png"\r\n'
            b"Content-Type: image/png\r\n"
            b"\r\n" + png_bytes + b"\r\n"
            b"--testboundary--\r\n"
        )
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
        conn.request(
            "POST", "/api/upload", body=body,
            headers={
                "Content-Type": "multipart/form-data; boundary=testboundary",
                "Content-Length": str(len(body)),
            },
        )
        res = conn.getresponse()
        data = json.loads(res.read().decode())
        conn.close()
        assert res.status == 201
        assert data["path"].startswith("/uploads/")
        assert data["path"].endswith(".png")
    finally:
        _restore_creds(*saved)
        _stop(server, thread)


def test_upload_uses_configured_uploads_dir_and_serves_file(tmp_path: Path) -> None:
    saved = _clear_creds()
    previous_uploads = os.environ.get("KANBAN_UPLOADS")
    uploads = tmp_path / "data" / "uploads"
    os.environ["KANBAN_UPLOADS"] = str(uploads)
    server, thread, port = _start(tmp_path)
    try:
        png_bytes = _png_bytes()
        body = (
            b"--testboundary\r\n"
            b'Content-Disposition: form-data; name="file"; filename="test.png"\r\n'
            b"Content-Type: image/png\r\n"
            b"\r\n" + png_bytes + b"\r\n"
            b"--testboundary--\r\n"
        )
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
        conn.request(
            "POST", "/api/upload", body=body,
            headers={
                "Content-Type": "multipart/form-data; boundary=testboundary",
                "Content-Length": str(len(body)),
            },
        )
        res = conn.getresponse()
        data = json.loads(res.read().decode())
        conn.close()

        assert res.status == 201
        filename = Path(data["path"]).name
        assert (uploads / filename).read_bytes() == png_bytes

        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
        conn.request("GET", data["path"])
        res = conn.getresponse()
        served = res.read()
        conn.close()

        assert res.status == 200
        assert served == png_bytes
    finally:
        if previous_uploads is None:
            os.environ.pop("KANBAN_UPLOADS", None)
        else:
            os.environ["KANBAN_UPLOADS"] = previous_uploads
        _restore_creds(*saved)
        _stop(server, thread)


def test_upload_rejects_non_image(tmp_path: Path) -> None:
    saved = _clear_creds()
    server, thread, port = _start(tmp_path)
    try:
        body = (
            b"--testboundary\r\n"
            b'Content-Disposition: form-data; name="file"; filename="evil.html"\r\n'
            b"Content-Type: text/html\r\n"
            b"\r\n<script>alert(1)</script>\r\n"
            b"--testboundary--\r\n"
        )
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
        conn.request(
            "POST", "/api/upload", body=body,
            headers={
                "Content-Type": "multipart/form-data; boundary=testboundary",
                "Content-Length": str(len(body)),
            },
        )
        res = conn.getresponse()
        res.read()
        conn.close()
        assert res.status == 400
    finally:
        _restore_creds(*saved)
        _stop(server, thread)


def test_head_requires_basic_auth(tmp_path: Path) -> None:
    os.environ["KANBAN_CREDENTIAL"] = "kanban:secret"
    server, thread, port = _start(tmp_path)
    try:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
        conn.request("HEAD", "/")
        res = conn.getresponse()
        res.read()
        conn.close()
        assert res.status == 401

        auth = "Basic " + base64.b64encode(b"kanban:secret").decode()
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
        conn.request("HEAD", "/", headers={"authorization": auth})
        res = conn.getresponse()
        res.read()
        conn.close()
        assert res.status == 200
    finally:
        os.environ.pop("KANBAN_CREDENTIAL", None)
        _stop(server, thread)


def test_malformed_credentials_fail_closed(tmp_path: Path) -> None:
    os.environ["KANBAN_CREDENTIALS"] = "no-colon-here,also-bad"
    server, thread, port = _start(tmp_path)
    try:
        status, _ = request(port, "GET", "/api/board")
        assert status == 401
    finally:
        os.environ.pop("KANBAN_CREDENTIALS", None)
        _stop(server, thread)


def test_invalid_username_characters_rejected(tmp_path: Path) -> None:
    os.environ["KANBAN_CREDENTIALS"] = "../evil:pass,valid:pass2"
    server, thread, port = _start(tmp_path)
    try:
        # ../evil should be rejected at parse time; only valid:pass2 is accepted
        bad_auth = "Basic " + base64.b64encode(b"../evil:pass").decode()
        status, _ = request(port, "GET", "/api/board", auth=bad_auth)
        assert status == 401

        good_auth = "Basic " + base64.b64encode(b"valid:pass2").decode()
        status, _ = request(port, "GET", "/api/board", auth=good_auth)
        assert status == 200
    finally:
        os.environ.pop("KANBAN_CREDENTIALS", None)
        _stop(server, thread)


def test_unknown_card_is_404_and_bad_input_is_400(tmp_path: Path) -> None:
    saved = _clear_creds()
    server, thread, port = _start(tmp_path)
    try:
        assert request(port, "PATCH", "/api/cards/nope", {"title": "x"})[0] == 404
        assert delete_request(port, "/api/cards/nope")[0] == 404
        assert request(port, "POST", "/api/cards", {"title": "x" * 201})[0] == 400
        assert request(port, "POST", "/api/cards", {"title": None})[0] == 400
        assert request(port, "POST", "/api/cards", {"title": "ok", "column": "nope"})[0] == 400
    finally:
        _stop(server, thread)
        _restore_creds(*saved)


def test_oversized_json_body_rejected(tmp_path: Path) -> None:
    saved = _clear_creds()
    server, thread, port = _start(tmp_path)
    try:
        # Declare a 2 MB body without sending it: the server must answer from the header alone.
        import socket

        with socket.create_connection(("127.0.0.1", port), timeout=2) as sock:
            sock.sendall(
                b"POST /api/cards HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Type: application/json\r\n"
                b"Content-Length: 2097152\r\n\r\n"
            )
            with http.client.HTTPResponse(sock) as reply:
                reply.begin()
                assert reply.status == 400
                assert "too large" in json.loads(reply.read())["error"]
    finally:
        _stop(server, thread)
        _restore_creds(*saved)


def test_markup_in_card_text_is_stored_verbatim_and_served_nosniff(tmp_path: Path) -> None:
    saved = _clear_creds()
    server, thread, port = _start(tmp_path)
    try:
        title = '<img src=x onerror="alert(1)">'
        status, card = request(port, "POST", "/api/cards", {"title": title})
        assert status == 201 and card["title"] == title
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
        conn.request("GET", "/api/board")
        res = conn.getresponse()
        res.read()
        assert res.getheader("content-type") == "application/json"
        assert res.getheader("x-content-type-options") == "nosniff"
        conn.close()
    finally:
        _stop(server, thread)
        _restore_creds(*saved)


def test_corrupt_board_returns_500_and_is_left_alone(tmp_path: Path) -> None:
    saved = _clear_creds()
    (tmp_path / "board.json").write_text("{broken")
    server, thread, port = _start(tmp_path)
    try:
        assert request(port, "GET", "/api/board")[0] == 500
        assert request(port, "POST", "/api/cards", {"title": "x"})[0] == 500
        assert (tmp_path / "board.json").read_text() == "{broken"
    finally:
        _stop(server, thread)
        _restore_creds(*saved)


@pytest.mark.parametrize("demo", ["", "broken", "demo:", "owner:another", "OWNER:other"])
def test_invalid_demo_config_stops_startup(monkeypatch, demo):
    monkeypatch.setenv("KANBAN_CREDENTIAL", "owner:password")
    monkeypatch.delenv("KANBAN_CREDENTIALS", raising=False)
    monkeypatch.setenv("KANBAN_DEMO_BASE_PATH", "/demo")
    monkeypatch.setenv("KANBAN_DEMO_CREDENTIAL", demo)
    with pytest.raises(SystemExit, match="[Dd]emo"):
        server_module.main()


@pytest.mark.parametrize(("key", "value"), [
    ("KANBAN_CREDENTIAL", "owner:"),
    ("KANBAN_CREDENTIAL", "owner:   "),
    ("KANBAN_CREDENTIALS", "owner:valid,other:"),
    ("KANBAN_CREDENTIALS", "owner:   ,other:valid"),
])
def test_empty_private_password_stops_startup(monkeypatch, key, value):
    monkeypatch.delenv("KANBAN_CREDENTIALS", raising=False)
    monkeypatch.setenv(key, value)
    with pytest.raises(SystemExit, match=rf"{key}\b.*nonempty"):
        server_module.main()


@pytest.fixture
def running_board(tmp_path, monkeypatch):
    for key in ("CREDENTIAL", "CREDENTIALS", "DEMO_CREDENTIAL", "BASE_PATH", "DEMO_BASE_PATH", "ORIGIN"):
        monkeypatch.delenv("KANBAN_" + key, raising=False)
    server, thread, port = _start(tmp_path)
    try:
        yield port
    finally:
        _stop(server, thread)


def test_demo_mount_redirects_and_keeps_the_private_board_separate(running_board, monkeypatch):
    port = running_board
    monkeypatch.setenv("KANBAN_BASE_PATH", "/kanban")
    monkeypatch.setenv("KANBAN_CREDENTIAL", "owner:password")
    monkeypatch.setenv("KANBAN_DEMO_BASE_PATH", "/kanban/demo")
    assert request(port, "GET", "/kanban/demo/api/board")[0] == 503

    monkeypatch.setenv("KANBAN_DEMO_CREDENTIAL", "demo:password")
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
    conn.request("HEAD", "/kanban/demo")
    res = conn.getresponse()
    assert (res.status, res.getheader("location")) == (308, "/kanban/demo/")
    res.read()
    conn.request("GET", "/kanban/demo/board-flow.mjs")
    res = conn.getresponse()
    assert res.status == 200
    assert res.getheader("content-type") in ("text/javascript", "application/javascript")
    res.read()
    conn.close()
    assert request(port, "POST", "/kanban/demo/api/cards", {"title": "Demo only"})[0] == 201
    assert request(port, "GET", "/kanban/api/board")[0] == 401
    auth = "Basic " + base64.b64encode(b"owner:password").decode()
    assert all(card["title"] != "Demo only" for card in request(port, "GET", "/api/board", auth=auth)[1]["cards"])


def test_demo_card_and_serialized_byte_limits(running_board, monkeypatch, tmp_path):
    from app import storage

    port = running_board
    monkeypatch.setenv("KANBAN_CREDENTIAL", "owner:password")
    monkeypatch.setenv("KANBAN_DEMO_CREDENTIAL", "demo:password")
    monkeypatch.setenv("KANBAN_DEMO_BASE_PATH", "/demo")
    monkeypatch.setattr(storage, "DEMO_MAX_CARDS", 2)
    cards = "/demo/api/cards"
    status, card = request(port, "POST", cards, {"title": "Demo card", "notes": "📌" * 20})
    assert status == 201
    assert request(port, "POST", cards, {"title": "One too many"})[0] == 413

    file = tmp_path / ".demo" / "board.json"
    before = file.read_bytes()
    monkeypatch.setattr(storage, "DEMO_MAX_BYTES", len(before))
    assert request(port, "PATCH", cards + "/" + card["id"], {"notes": "📌" * 21})[0] == 413
    settings = {"background": {"type": "preset", "value": "a" * 32}}
    assert request(port, "PATCH", "/demo/api/board/settings", settings)[0] == 413
    assert file.read_bytes() == before

    monkeypatch.setattr(storage, "DEMO_MAX_BYTES", len(before) - 1)
    assert delete_request(port, cards + "/" + card["id"], "/demo")[0] == 204
    assert len(file.read_bytes()) < len(before) - 1

    auth = "Basic " + base64.b64encode(b"owner:password").decode()
    for title in ("Private one", "Private two"):
        assert request(port, "POST", "/api/cards", {"title": title, "notes": "x" * 2000}, auth)[0] == 201


def raw_request(port, method, path, headers, body=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
    try:
        conn.request(method, path, body=body, headers=headers)
        response = conn.getresponse()
        return response.status, response.read()
    finally:
        conn.close()


def upload_request(port, path="/api/upload", **headers):
    body = (
        b"--img\r\nContent-Disposition: form-data; name=\"file\"; filename=\"sample.png\"\r\n"
        b"Content-Type: image/png\r\n\r\n" + _png_bytes() + b"\r\n--img--\r\n"
    )
    return raw_request(port, "POST", path, {"Content-Type": "multipart/form-data; boundary=img", **headers}, body)


def test_uploads_are_owned_and_cannot_serve_boards(running_board, monkeypatch):
    port = running_board
    monkeypatch.setenv("KANBAN_CREDENTIALS", "uploads:owner,bob:password")
    monkeypatch.setenv("KANBAN_DEMO_CREDENTIAL", "demo:password")
    monkeypatch.setenv("KANBAN_DEMO_BASE_PATH", "/demo")
    owner = {"Authorization": "Basic " + base64.b64encode(b"uploads:owner").decode()}
    bob = {"Authorization": "Basic " + base64.b64encode(b"bob:password").decode()}
    assert raw_request(port, "GET", "/api/board", owner)[0] == 200
    status, data = upload_request(port, **owner)
    assert status == 201
    path = json.loads(data)["path"]
    assert raw_request(port, "GET", path, owner) == (200, _png_bytes())
    assert raw_request(port, "GET", path, bob)[0] == 404
    assert raw_request(port, "HEAD", "/demo" + path, {})[0] == 404
    assert raw_request(port, "GET", "/uploads/board.json", bob)[0] == 404
    status, data = upload_request(port, "/demo/api/upload")
    assert status == 201
    demo_image = json.loads(data)["path"]
    assert raw_request(port, "GET", "/demo" + demo_image, {}) == (200, _png_bytes())
    assert raw_request(port, "GET", demo_image, owner)[0] == 404


@pytest.mark.parametrize("length", ["-1", "0", "banana"])
def test_upload_rejects_invalid_lengths_before_reading(running_board, length):
    assert raw_request(running_board, "POST", "/api/upload", {
        "Content-Type": "multipart/form-data; boundary=img", "Content-Length": length,
    })[0] == 400


@pytest.mark.parametrize("limit", ["MAX_UPLOAD_FILES", "MAX_UPLOAD_STORAGE_BYTES"])
def test_upload_quota(running_board, monkeypatch, limit):
    monkeypatch.setattr(server_module, limit, 1 if limit == "MAX_UPLOAD_FILES" else len(_png_bytes()))
    status, data = upload_request(running_board)
    assert status == 201
    assert apply_upload(running_board, json.loads(data)["path"])[0] == 200
    assert upload_request(running_board)[0] == 413


def test_incomplete_upload_times_out(running_board, monkeypatch):
    monkeypatch.setattr(server_module, "REQUEST_TIMEOUT", 0.15)
    with pytest.raises(http.client.RemoteDisconnected):
        raw_request(running_board, "POST", "/api/upload", {
            "Content-Type": "multipart/form-data; boundary=img", "Content-Length": "100",
        }, b"x")


def test_writes_require_same_origin_and_json(running_board, monkeypatch):
    port = running_board
    monkeypatch.setenv("KANBAN_ORIGIN", "https://board.example")
    origin = {"Origin": "https://board.example"}
    assert raw_request(port, "POST", "/api/cards", origin | {"Content-Type": "text/plain"},
                       b'{"title":"wrong type"}')[0] == 400
    assert raw_request(port, "POST", "/api/cards", {
        "Origin": "https://another.example", "Content-Type": "application/json",
    }, b'{"title":"wrong origin"}')[0] == 403
    assert upload_request(port, Origin="null")[0] == 403
    assert raw_request(port, "DELETE", "/api/cards/welcome", {"Sec-Fetch-Site": "cross-site"})[0] == 403
    assert raw_request(port, "POST", "/api/cards", origin | {"Content-Type": "application/json"},
                       b'{"title":"accepted"}')[0] == 201
    assert raw_request(port, "DELETE", "/api/cards/welcome", origin | {"If-Match": board_etag(port)})[0] == 204


def test_move_api_returns_positions(running_board):
    port = running_board
    first = request(port, "POST", "/api/cards", {"title": "First", "column": "doing"})[1]
    move = {"id": "welcome", "column": "doing", "beforeId": first["id"]}
    status, positions = request(port, "PATCH", "/api/board/move", move, if_match=board_etag(port))
    assert status == 200
    assert [(card["id"], card["sortIndex"]) for card in positions] == [("welcome", 0), (first["id"], 1)]
    assert request(port, "PATCH", "/api/board/move", {**move, "beforeId": "missing"}, if_match=board_etag(port))[0] == 400


def apply_upload(port, path):
    return request(port, "PATCH", "/api/board/settings", {
        "background": {"type": "upload", "value": path},
    })


def test_replacing_background_removes_only_previous_upload(running_board, tmp_path):
    for _ in range(2):
        status, data = upload_request(running_board)
        assert status == 201
        path = json.loads(data)["path"]
        assert apply_upload(running_board, path)[0] == 200
    assert [entry.name for entry in (tmp_path / "uploads").iterdir()] == [path.split("/")[-1]]
    assert raw_request(running_board, "GET", path, {}) == (200, _png_bytes())


def test_upload_reclaims_orphans_at_quota(running_board, monkeypatch, tmp_path):
    monkeypatch.setattr(server_module, "MAX_UPLOAD_FILES", 2)
    status, active = upload_request(running_board)
    assert status == 201
    active = json.loads(active)["path"]
    assert apply_upload(running_board, active)[0] == 200
    status, orphan = upload_request(running_board)
    assert status == 201
    orphan = json.loads(orphan)["path"]
    # a fresh upload may belong to another tab that has not applied it yet
    assert upload_request(running_board)[0] == 413
    assert raw_request(running_board, "GET", orphan, {})[0] == 200
    aged = tmp_path / "uploads" / orphan.split("/")[-1]
    old_time = time.time() - server_module.UPLOAD_GRACE_SECONDS - 5
    os.utime(aged, (old_time, old_time))
    assert upload_request(running_board)[0] == 201
    assert raw_request(running_board, "GET", orphan, {})[0] == 404
    assert apply_upload(running_board, orphan)[0] == 400
    assert raw_request(running_board, "GET", active, {}) == (200, _png_bytes())


def test_demo_never_reuses_retired_private_storage(running_board, monkeypatch):
    port = running_board
    monkeypatch.setenv("KANBAN_CREDENTIALS", "retired:password,owner:password")
    auth = "Basic " + base64.b64encode(b"retired:password").decode()
    assert request(port, "POST", "/api/cards", {"title": "Private task"}, auth)[0] == 201
    status, data = upload_request(port, Authorization=auth)
    assert status == 201
    image = json.loads(data)["path"]

    monkeypatch.setenv("KANBAN_CREDENTIALS", "owner:password")
    monkeypatch.setenv("KANBAN_DEMO_CREDENTIAL", "retired:demo")
    monkeypatch.setenv("KANBAN_DEMO_BASE_PATH", "/demo")
    status, board = request(port, "GET", "/demo/api/board")
    assert status == 200
    assert all(card["title"] != "Private task" for card in board["cards"])
    assert raw_request(port, "GET", "/demo" + image, {})[0] == 404


def test_board_backup_round_trip_and_invalid_import(running_board):
    port = running_board
    status, card = request(port, "POST", "/api/cards", {"title": "Finished", "column": "done"})
    assert status == 201
    from contextlib import closing

    with closing(http.client.HTTPConnection("127.0.0.1", port, timeout=2)) as conn:
        conn.request("GET", "/api/board/export")
        response = conn.getresponse()
        assert response.status == 200
        assert response.getheader("Content-Disposition") == 'attachment; filename="kanban-board.json"'
        backup = json.loads(response.read())

    assert delete_request(port, "/api/cards/" + card["id"])[0] == 204
    assert request(port, "POST", "/api/board/import", backup, if_match=board_etag(port)) == (200, backup)
    assert request(port, "POST", "/api/board/import", {**backup, "cards": backup["cards"] * 2}, if_match=board_etag(port))[0] == 400
    assert request(port, "GET", "/api/board") == (200, backup)


def test_export_and_import_respect_auth_and_health_is_public(running_board, monkeypatch):
    monkeypatch.setenv("KANBAN_CREDENTIAL", "owner:password")
    assert request(running_board, "GET", "/api/board/export")[0] == 401
    assert request(running_board, "POST", "/api/board/import", {})[0] == 401
    assert request(running_board, "GET", "/healthz") == (200, {"ok": True})


def test_bad_column_is_a_server_error(running_board, tmp_path):
    path = tmp_path / "board.json"
    path.write_text('{"columns":[{}]}')
    assert request(running_board, "GET", "/api/board") == (500, {"error": "Internal server error"})
    assert path.read_text() == '{"columns":[{}]}'


def test_cli_add_and_export(running_board):

    cmd = [sys.executable, "-m", "app.cli", "--url", f"http://127.0.0.1:{running_board}"]
    added = subprocess.check_output([*cmd, "add", "Fix *login* @Auth p1 | Safari"], text=True).strip()
    _, board = request(running_board, "GET", "/api/board")
    card = next(card for card in board["cards"] if card["id"] == added)
    assert (card["title"], card["project"], card["priority"], card["notes"]) == (
        "Fix *login*", "Auth", 1, "Safari",
    )
    markdown = subprocess.check_output([*cmd, "export", "--format", "md"], text=True)
    assert "## Backlog" in markdown
    assert r"- [ ] Fix \*login\* · Auth · P1" in markdown
    assert "  Safari" in markdown


@pytest.mark.parametrize("invalid_columns", ["missing", "renamed", "reordered"])
def test_import_rejects_unsupported_columns(running_board, invalid_columns):
    _, backup = request(running_board, "GET", "/api/board")
    columns = [column.copy() for column in backup["columns"]]
    if invalid_columns == "missing":
        columns.pop()
    elif invalid_columns == "renamed":
        columns[-1]["id"] = "finished"
    else:
        columns.reverse()
    assert request(running_board, "POST", "/api/board/import", {**backup, "columns": columns}, if_match=board_etag(running_board))[0] == 400
    assert request(running_board, "GET", "/api/board") == (200, backup)


def test_import_restores_builtin_column_metadata(running_board):
    _, backup = request(running_board, "GET", "/api/board")
    columns = [dict(column, title="Custom", accent="red", extra=float("nan")) for column in backup["columns"]]
    assert request(running_board, "POST", "/api/board/import", {**backup, "columns": columns}, if_match=board_etag(running_board)) == (200, backup)
    assert request(running_board, "GET", "/api/board") == (200, backup)


def test_patch_column_appends_without_changing_explicit_order(running_board):
    _, first = request(running_board, "POST", "/api/cards", {"title": "First", "column": "done"})
    path = "/api/cards/welcome"
    status, moved = request(running_board, "PATCH", path, {"column": "done"})
    assert status == 200
    assert moved["sortIndex"] == first["sortIndex"] + 1
    assert moved["completedAt"] > 0
    status, reordered = request(running_board, "PATCH", path, {"column": "todo", "sortIndex": 42})
    assert status == 200
    assert reordered["sortIndex"] == 42
    assert "completedAt" not in reordered


def test_cli_import_markdown(running_board, tmp_path):

    source = tmp_path / "tasks.md"
    cmd = [sys.executable, "-m", "app.cli", "--url", f"http://127.0.0.1:{running_board}",
           "import", "--from", "markdown", str(source)]
    source.write_text("- [ ] Open task\n- [x] " + "x" * 201, encoding="utf-8")
    result = subprocess.run(cmd, capture_output=True, text=True)
    assert result.returncode == 1
    assert "tasks.md:2:" in result.stderr
    _, board = request(running_board, "GET", "/api/board")
    assert [card["id"] for card in board["cards"]] == ["welcome"]

    source.write_text(
        "# Tasks\n- [ ] Open task\n* [X] Finished task\n- Ordinary bullet\n~~~md\n- [x] Example\n~~~\n",
        encoding="utf-8",
    )
    assert subprocess.check_output(cmd, text=True).strip() == "Imported 2 cards"
    _, board = request(running_board, "GET", "/api/board")
    assert [(card["title"], card["column"]) for card in board["cards"][1:]] == [
        ("Open task", "backlog"), ("Finished task", "done"),
    ]


def test_trello_preview_round_trips_through_board_import(tmp_path):
    source = tmp_path / "trello.json"
    source.write_text(json.dumps({
        "lists": [
            {"id": "a", "name": "Doing"}, {"id": "b", "name": "Ideas"},
            {"id": "c", "name": "Archived", "closed": True},
        ],
        "cards": [
            {"id": "second", "idList": "a", "name": "Second", "pos": 20},
            {"id": "first", "idList": "a", "name": "First", "pos": 10, "desc": "Notes"},
            {"id": "idea", "idList": "b", "name": "Idea"},
            {"id": "archived-card", "idList": "a", "closed": True},
            {"id": "archived-list-card", "idList": "c"},
        ],
    }), encoding="utf-8")
    cmd = [sys.executable, "-m", "app.cli", "preview-trello", str(source), "--list", "Doing=doing"]
    store = server_module.BoardStore(tmp_path / "board.json")
    store.load()
    initial = store.path.read_bytes()
    preview = json.loads(subprocess.check_output(cmd, text=True))
    assert store.path.read_bytes() == initial
    board = store.import_board(preview, if_match=f'"{store.load()["revision"]}"')
    assert [(c["id"], c["column"], c["sortIndex"], c["notes"]) for c in board["cards"]] == [
        ("first", "doing", 0, "Notes"), ("second", "doing", 1, ""), ("idea", "backlog", 2, ""),
    ]
    invalid = subprocess.run(cmd + ["--list", "Missing=done"], capture_output=True, text=True)
    assert invalid.returncode == 1 and not invalid.stdout
    assert "missing or archived" in invalid.stderr


def test_card_patch_rejects_stale_board_etag(running_board):
    port = running_board
    with closing(http.client.HTTPConnection("127.0.0.1", port, timeout=2)) as conn:
        conn.request("GET", "/api/board")
        response = conn.getresponse()
        tag = response.getheader("ETag")
        response.read()
    assert tag == '"1"'
    # Creating a different card does not invalidate the editor's base.
    assert request(port, "POST", "/api/cards", {"title": "Another card"})[0] == 201
    headers = {"Content-Type": "application/json", "If-Match": tag}
    path = "/api/cards/welcome"
    assert raw_request(port, "PATCH", path, headers, '{"notes":"Laptop edit"}')[0] == 200
    assert raw_request(port, "PATCH", path, headers, '{"notes":"Stale phone edit"}')[0] == 409
    board = request(port, "GET", "/api/board")[1]
    assert next(card["notes"] for card in board["cards"] if card["id"] == "welcome") == "Laptop edit"


def test_events_deliver_new_revision(running_board):
    port = running_board
    assert request(port, "GET", "/api/board")[0] == 200
    with closing(http.client.HTTPConnection("127.0.0.1", port, timeout=2)) as conn:
        conn.request("GET", "/api/events", headers={"Last-Event-ID": "1"})
        assert request(port, "POST", "/api/cards", {"title": "Live update"})[0] == 201
        response = conn.getresponse()
        assert response.getheader("Content-Type") == "text/event-stream"
        assert b"id: 2\ndata: 2\n\n" in response.read()


def test_frame_headers_and_demo_background_policy(running_board, monkeypatch, tmp_path):
    port = running_board
    monkeypatch.setenv("KANBAN_CREDENTIAL", "owner:password")
    monkeypatch.setenv("KANBAN_DEMO_CREDENTIAL", "demo:password")
    monkeypatch.setenv("KANBAN_DEMO_BASE_PATH", "/demo")
    for path in ("/", "/api/board", "/demo/", "/demo/api/board"):
        with closing(http.client.HTTPConnection("127.0.0.1", port, timeout=2)) as conn:
            auth = "Basic " + base64.b64encode(b"owner:password").decode()
            conn.request("GET", path, headers={"Authorization": auth} if not path.startswith("/demo") else {})
            response = conn.getresponse()
            assert response.status == 200
            assert response.getheader("X-Frame-Options") == "DENY"
            csp = response.getheader("Content-Security-Policy")
            assert "frame-ancestors 'none'" in csp.split("; ")
            images = "img-src 'self' data:" if path.startswith("/demo") else "img-src 'self' https: data:"
            assert images in csp.split("; ")
            response.read()

    backup = request(port, "GET", "/demo/api/board")[1]
    settings = {"background": {"type": "url", "value": "https://example.com/demo.png"}}
    assert request(port, "PATCH", "/demo/api/board/settings", settings)[0] == 400
    assert request(port, "POST", "/demo/api/board/import", {**backup, "settings": settings}, if_match=board_etag(port, "/demo"))[0] == 400
    (tmp_path / ".demo" / "board.json").write_text(json.dumps({**backup, "settings": settings}))
    assert request(port, "GET", "/demo/api/board")[1]["settings"]["background"]["type"] == "none"


@pytest.mark.parametrize("card_id", [".", "..", "a/b", "a" * 65])
def test_backup_rejects_unsafe_card_ids(running_board, card_id):
    status, backup = request(running_board, "GET", "/api/board")
    assert status == 200
    backup["cards"][0]["id"] = card_id
    assert request(running_board, "POST", "/api/board/import", backup, if_match=board_etag(running_board))[0] == 400


def test_demo_import_enforces_size_before_reading(running_board, monkeypatch):
    monkeypatch.setenv("KANBAN_DEMO_CREDENTIAL", "demo:password")
    monkeypatch.setenv("KANBAN_DEMO_BASE_PATH", "/demo")
    headers = {"Content-Type": "application/json", "Content-Length": str(1024 * 1024 + 1)}
    assert raw_request(running_board, "POST", "/demo/api/board/import", headers)[0] == 413


def test_server_caps_concurrent_requests(tmp_path, monkeypatch):
    import socket

    monkeypatch.setattr(server_module, "MAX_REQUESTS", 1)
    server, thread, port = _start(tmp_path)
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=2) as held:
            held.sendall(b"GET /healthz HTTP/1.0\r\n")
            assert request(port, "GET", "/healthz")[0] == 503
            held.sendall(b"\r\n")
            response = http.client.HTTPResponse(held)
            response.begin()
            assert response.status == 200
            response.read()
    finally:
        _stop(server, thread)


@pytest.mark.parametrize("scrim", ["1e999", "NaN", "-Infinity"])
def test_nonfinite_scrim_is_invalid_input(running_board, scrim):
    body = '{"background":{"scrim":' + scrim + '}}'
    headers = {"Content-Type": "application/json"}
    assert raw_request(running_board, "PATCH", "/api/board/settings", headers, body)[0] == 400


def test_restore_card_keeps_identity_and_position(running_board):
    port = running_board
    ids = [request(port, "POST", "/api/cards", {"title": t, "column": "todo"})[1]["id"] for t in "abc"]
    card = next(c for c in request(port, "GET", "/api/board")[1]["cards"] if c["id"] == ids[1])
    assert delete_request(port, f"/api/cards/{ids[1]}")[0] in (200, 204)
    old_revision = int(board_etag(port).strip('"'))
    assert request(port, "POST", "/api/cards/restore", {"card": card, "beforeId": ids[2]}) == (201, {"id": ids[1]})
    assert board_etag(port) == f'"{old_revision + 1}"'
    _, backup = request(port, "GET", "/api/board/export")
    assert request(port, "POST", "/api/board/import", backup, if_match=board_etag(port)) == (200, backup)
    cards = sorted((c for c in request(port, "GET", "/api/board")[1]["cards"] if c["column"] == "todo"),
                   key=lambda c: c["sortIndex"])
    assert [c["id"] for c in cards] == ids
    restored = next(c for c in cards if c["id"] == ids[1])
    assert restored["createdAt"] == card["createdAt"]
    assert restored["updatedAt"] == card["updatedAt"]
    assert len({c["sortIndex"] for c in cards}) == 3
    assert request(port, "POST", "/api/cards/restore", {"card": card})[0] == 400  # duplicate id


@pytest.mark.parametrize("changes,before_id", [
    ({"column": "bogus"}, None),
    ({"id": "../a b"}, None),
    ({"id": None}, None),
    ({"notes": "x" * 10_001}, None),
    ({"title": "x" * 201}, None),
    ({"title": {"k": 1}}, None),
    ({"createdAt": -5}, None),
    ({"createdAt": float("inf")}, None),
    ({}, 123),
])
def test_invalid_restore_leaves_board_unchanged(running_board, tmp_path, changes, before_id):
    port = running_board
    board_etag(port)
    path = tmp_path / "board.json"
    before = path.read_bytes()
    card = {"id": "restored", "title": "Undo", "column": "todo"} | changes
    if card["id"] is None:
        del card["id"]
    assert request(port, "POST", "/api/cards/restore", {"card": card, "beforeId": before_id})[0] == 400
    assert path.read_bytes() == before


def test_delete_requires_current_card_revision(running_board, tmp_path):
    port = running_board
    old_tag = board_etag(port)
    path = "/api/cards/welcome"
    assert request(port, "PATCH", path, {"title": "Concurrent edit"})[0] == 200
    tag = board_etag(port)
    board_file = tmp_path / "board.json"
    before = board_file.read_bytes()
    assert raw_request(port, "DELETE", path, {})[0] == 428
    assert raw_request(port, "DELETE", path, {"If-Match": old_tag})[0] == 409
    assert board_file.read_bytes() == before
    assert request(port, "POST", "/api/cards", {"title": "Unrelated card"})[0] == 201
    assert raw_request(port, "DELETE", path, {"If-Match": tag})[0] == 204


def test_demo_uploads_cannot_contain_private_data(tmp_path, monkeypatch):
    monkeypatch.delenv("KANBAN_CREDENTIALS", raising=False)
    monkeypatch.setenv("KANBAN_DEMO_CREDENTIAL", "demo:password")
    monkeypatch.setenv("KANBAN_DATA", str(tmp_path / "uploads" / ".demo" / "private.json"))
    with pytest.raises(ValueError, match="board and upload paths"):
        server_module._validate_config()


def test_demo_resets_when_due(tmp_path, monkeypatch):
    store = server_module.BoardStore(tmp_path / "board.json", demo=True)
    store.create_card("vandal", "", "todo")
    uploads = tmp_path / "uploads"
    uploads.mkdir()
    generated = uploads / ("a" * 32 + ".png")
    generated.write_bytes(b"x")
    unrelated = uploads / "private.json"
    unrelated.write_bytes(b"keep")
    monkeypatch.setenv("KANBAN_DEMO_RESET_MINUTES", "1")
    server_module._demo_reset_at["k"] = time.monotonic()
    server_module._reset_demo_if_due("k", store, uploads)
    assert len(store.load()["cards"]) == 2 and generated.exists()  # not due yet
    server_module._demo_reset_at["k"] = time.monotonic() - 61
    server_module._reset_demo_if_due("k", store, uploads)
    assert [c["id"] for c in store.load()["cards"]] == ["welcome"] and not generated.exists()
    assert unrelated.read_bytes() == b"keep"



def test_demo_reset_releases_cache_lock_and_runs_once(tmp_path, monkeypatch):
    store = server_module.BoardStore(tmp_path / "board.json", demo=True)
    monkeypatch.setenv("KANBAN_DEMO_RESET_MINUTES", "1")
    monkeypatch.setitem(server_module._demo_reset_at, "concurrent", time.monotonic() - 61)
    entered = threading.Event()
    release = threading.Event()
    original_save = store.save

    def paused_save(board):
        entered.set()
        release.wait(timeout=2)
        return original_save(board)

    monkeypatch.setattr(store, "save", paused_save)
    args = ("concurrent", store, tmp_path / "uploads")
    worker = threading.Thread(target=server_module._reset_demo_if_due, args=args)
    worker.start()
    try:
        assert entered.wait(timeout=1)
        assert server_module._store_cache_lock.acquire(timeout=0.5)
        server_module._store_cache_lock.release()
        server_module._reset_demo_if_due(*args)
        assert not store.path.exists()
    finally:
        release.set()
        worker.join(timeout=2)
    assert store.load()["revision"] == 1


def test_stale_move_preserves_completion_and_missing_preconditions_fail(running_board):
    port = running_board
    observed = board_etag(port)
    move = {"id": "welcome", "column": "doing"}
    status, done = request(port, "PATCH", "/api/cards/welcome", {"column": "done"}, if_match=observed)
    assert status == 200 and done["completedAt"] > 0
    assert request(port, "PATCH", "/api/board/move", move, if_match=observed)[0] == 409
    assert request(port, "PATCH", "/api/board/move", move)[0] == 428
    assert request(port, "GET", "/api/board")[1]["cards"] == [done]


def test_move_response_revision_supports_immediate_delete(running_board):
    port = running_board
    observed = board_etag(port)
    with closing(http.client.HTTPConnection("127.0.0.1", port, timeout=2)) as conn:
        conn.request("PATCH", "/api/board/move", '{"id":"welcome","column":"doing"}', {
            "Content-Type": "application/json", "If-Match": observed,
        })
        response = conn.getresponse()
        assert response.status == 200
        revision = response.getheader("ETag")
        assert revision == f'"{int(observed[1:-1]) + 1}"'
        response.read()
    assert request(port, "DELETE", "/api/cards/welcome", if_match=revision)[0] == 204


def test_backup_import_rejects_stale_observed_board(running_board):
    port = running_board
    revision = board_etag(port)
    _, backup = request(port, "GET", "/api/board/export")
    status, card = request(port, "POST", "/api/cards", {"title": "Concurrent addition"})
    assert status == 201
    assert request(port, "POST", "/api/board/import", backup)[0] == 428
    assert request(port, "POST", "/api/board/import", backup, if_match=revision)[0] == 409
    assert card in request(port, "GET", "/api/board")[1]["cards"]


def test_restore_appends_when_successor_moves_to_another_column(running_board):
    port = running_board
    a, b, c = [request(port, "POST", "/api/cards", {"title": t, "column": "todo"})[1] for t in "ABC"]
    assert delete_request(port, "/api/cards/" + a["id"])[0] == 204
    move = {"id": b["id"], "column": "doing"}
    assert request(port, "PATCH", "/api/board/move", move, if_match=board_etag(port))[0] == 200
    assert request(port, "POST", "/api/cards/restore", {"card": a, "beforeId": b["id"]})[0] == 201
    cards = request(port, "GET", "/api/board")[1]["cards"]
    todo = sorted((card for card in cards if card["column"] == "todo"), key=lambda card: card["sortIndex"])
    assert [card["id"] for card in todo] == [c["id"], a["id"]]


def test_trello_preview_warns_and_preserves_other_cards(tmp_path):
    source = tmp_path / "trello.json"
    source.write_text(json.dumps({
        "lists": [{"id": "a", "name": "Ideas"}],
        "cards": [
            {"id": "long", "idList": "a", "name": "t" * 200 + " overflow", "desc": "n" * 16_384},
            {"id": "blank", "idList": "a", "name": "  "},
            {"id": "ok", "idList": "a", "name": "Normal"},
        ],
    }))
    result = subprocess.run([sys.executable, "-m", "app.cli", "preview-trello", str(source)],
                            check=True, text=True, capture_output=True)
    long, blank, normal = json.loads(result.stdout)["cards"]
    assert long["title"] == "t" * 200
    assert len(long["notes"]) == 10_000
    assert "overflow" in long["notes"] and long["notes"].endswith("…[truncated]")
    assert blank["title"] == "Untitled" and normal["title"] == "Normal"
    assert "Trello card long:" in result.stderr and "Trello card blank:" in result.stderr
    assert "Trello card ok:" not in result.stderr


def test_trello_merge_previews_then_adds_only_new_cards(running_board):
    port = running_board
    card_id = "5e0be1000000000000000001"
    path = "/api/board/import?mode=merge"
    preview_path = path + "&dry-run=1"
    source = {
        "lists": [{"id": "ideas", "name": "Ideas"}],
        "cards": [
            {"id": card_id, "idList": "ideas", "name": "Imported", "desc": "Description",
             "labels": [{"name": "Project"}, {"name": "Other"}], "due": "2027-01-01T00:00:00Z"},
            {"id": "long", "idList": "ideas", "name": "n" * 202},
            {"id": "welcome", "idList": "ideas", "name": "Duplicate"},
            {"id": "archived", "idList": "ideas", "closed": True},
        ],
        "checklists": [{"idCard": card_id, "name": "Tasks", "checkItems": [
            {"name": "Completed work", "state": "complete"}, {"name": "Pending work", "state": "incomplete"},
        ]}],
    }
    before = board_etag(port)
    expected = {"added": 2, "skipped": 2, "truncated": 1}
    assert request(port, "POST", preview_path, source) == (200, expected)
    assert board_etag(port) == before
    assert request(port, "POST", path, source)[0] == 428
    assert request(port, "POST", "/api/cards", {"title": "Concurrent addition"})[0] == 201
    assert request(port, "POST", path, source, if_match=before)[0] == 409
    assert request(port, "POST", path, source, if_match=board_etag(port)) == (200, expected)
    cards = request(port, "GET", "/api/board")[1]["cards"]
    assert len(cards) == 4
    assert [card["sortIndex"] for card in cards] == [0, 1, 2, 3]
    imported = cards[2]
    assert imported["id"] == card_id and imported["createdAt"] == int(card_id[:8], 16)
    assert imported["project"] == "Project" and imported["due"] == "2027-01-01T00:00:00Z"
    assert imported["notes"] == "Additional labels: Other\n\nDescription\n\nTasks\n- [x] Completed work\n- [ ] Pending work"
    revision = board_etag(port)
    assert request(port, "POST", path, source, if_match=revision) == (
        200, {"added": 0, "skipped": 4, "truncated": 0},
    )
    assert board_etag(port) == revision


def test_demo_event_slots_leave_private_sync_available(running_board, monkeypatch):
    monkeypatch.setenv("KANBAN_DEMO_CREDENTIAL", "demo:password")
    monkeypatch.setenv("KANBAN_DEMO_BASE_PATH", "/demo")
    slots = threading.BoundedSemaphore(1)
    monkeypatch.setattr(server_module, "_demo_event_slots", slots)
    with slots:
        assert request(running_board, "GET", "/demo/api/events")[0] == 503
        assert request(running_board, "GET", "/api/events")[0] == 200


def test_event_slots_are_per_board(running_board, monkeypatch):
    # Another board holding all its streams must not 503 this one.
    monkeypatch.setattr(server_module, "_board_event_slots", {"other": threading.BoundedSemaphore(3)})
    assert request(running_board, "GET", "/api/events")[0] == 200


def test_event_slots_cap_one_board(running_board, monkeypatch):
    monkeypatch.setattr(server_module, "EVENTS_PER_BOARD", 0)
    monkeypatch.setattr(server_module, "_board_event_slots", {})
    assert request(running_board, "GET", "/api/events")[0] == 503


def test_patch_without_if_match_is_last_write_wins(running_board, tmp_path):
    assert request(running_board, "PATCH", "/api/cards/welcome", {"title": "Unconditional"})[0] == 200
    _, board = request(running_board, "GET", "/api/board")
    assert next(c for c in board["cards"] if c["id"] == "welcome")["title"] == "Unconditional"


def test_restored_older_board_file_resyncs_revision(tmp_path):
    from app.storage import BoardStore
    store = BoardStore(tmp_path / "board.json")
    store.create_card("a", "", "todo")
    old = store.path.read_bytes()
    store.create_card("b", "", "todo")
    store.create_card("c", "", "todo")
    store.path.write_bytes(old)  # operator restores an older backup
    file_revision = json.loads(old)["revision"]
    assert store.wait_for_revision(str(file_revision), timeout=0.05) == file_revision
    store.create_card("d", "", "todo")
    assert store.revision == file_revision + 1


def test_history_logs_creation_moves_and_deletes(running_board, tmp_path):
    port = running_board
    request(port, "GET", "/api/board")
    _, card = request(port, "POST", "/api/cards", {"title": "Tracked", "column": "todo"})
    request(port, "PATCH", f"/api/cards/{card['id']}", {"column": "doing"})
    assert delete_request(port, f"/api/cards/{card['id']}")[0] in (200, 204)
    status, events = request(port, "GET", "/api/history")
    assert status == 200
    mine = [(e["from"], e["to"]) for e in events if e["card"] == card["id"]]
    assert mine == [(None, "todo"), ("todo", "doing"), ("doing", None)]
    assert all(isinstance(e["ts"], int) for e in events)


def test_trello_merge_accepts_millisecond_z_due(running_board):
    port = running_board
    source = {"lists": [{"id": "l", "name": "Done", "closed": False}],
              "cards": [{"id": "5f" * 12, "idList": "l", "name": "Ship", "desc": "", "closed": False,
                         "pos": 1, "due": "2024-01-15T12:00:00.000Z", "idLabels": []}],
              "labels": [], "checklists": []}
    status, _ = request(port, "POST", "/api/board/import?mode=merge&dry-run=1", source)
    assert status == 200


def test_history_logs_first_card_on_emptied_board(running_board):
    port = running_board
    request(port, "GET", "/api/board")
    assert delete_request(port, "/api/cards/welcome")[0] in (200, 204)
    _, card = request(port, "POST", "/api/cards", {"title": "First", "column": "todo"})
    request(port, "PATCH", f"/api/cards/{card['id']}", {"column": "doing"})
    _, events = request(port, "GET", "/api/history")
    assert [(e["from"], e["to"]) for e in events if e["card"] == card["id"]] == [(None, "todo"), ("todo", "doing")]


def test_history_limit_since_and_rotation_on_replace(running_board):
    port = running_board
    request(port, "GET", "/api/board")
    for i in range(3):
        request(port, "POST", "/api/cards", {"title": f"c{i}", "column": "todo"})
    _, events = request(port, "GET", "/api/history?limit=2")
    assert len(events) == 2
    assert request(port, "GET", "/api/history?since=9999999999")[1] == []
    assert request(port, "GET", "/api/history?limit=0")[0] == 400
    assert request(port, "GET", "/api/history?limit=x")[0] == 400
    _, backup = request(port, "GET", "/api/board/export")
    assert request(port, "POST", "/api/board/import", backup, if_match=board_etag(port))[0] == 200
    assert len(request(port, "GET", "/api/history")[1]) == 3  # same card IDs: the log is kept
    other = {**backup, "cards": backup["cards"][:1]}
    assert request(port, "POST", "/api/board/import", other, if_match=board_etag(port))[0] == 200
    assert len(request(port, "GET", "/api/history")[1]) == 3 + len(backup["cards"]) - 1  # overlapping IDs: deletes are logged, log kept
    disjoint = {**backup, "cards": [{"id": "fresh", "title": "new", "column": "todo"}]}
    assert request(port, "POST", "/api/board/import", disjoint, if_match=board_etag(port))[0] == 200
    assert [e["card"] for e in request(port, "GET", "/api/history")[1]] == ["fresh"]  # a different board resets the log


def test_trello_merge_maps_lists_and_drops_bad_due(running_board):
    port = running_board
    source = {"lists": [{"id": "l", "name": "Done", "closed": False}],
              "cards": [{"id": "5f" * 12, "idList": "l", "name": "Ship", "desc": "", "closed": False,
                         "pos": 1, "due": "2024-01-15", "dateLastActivity": "2024-02-01T00:00:00.000Z",
                         "idLabels": []}],
              "labels": [], "checklists": []}
    path = "/api/board/import?mode=merge"
    assert request(port, "POST", path + "&map=Done%3Ddone", source, if_match=board_etag(port))[0] == 200
    _, board = request(port, "GET", "/api/board")
    card = next(c for c in board["cards"] if c["id"] == "5f" * 12)
    assert card["column"] == "done" and card["completedAt"] == 1706745600 and "due" not in card
    assert request(port, "POST", path + "&dry-run=1&map=Nope%3Ddone", source)[0] == 400


def test_history_marks_restore_and_flow_keeps_original_start(running_board):
    port = running_board
    request(port, "GET", "/api/board")
    _, card = request(port, "POST", "/api/cards", {"title": "Undo me", "column": "todo"})
    _, board = request(port, "GET", "/api/board")
    snapshot = next(c for c in board["cards"] if c["id"] == card["id"])
    assert delete_request(port, f"/api/cards/{card['id']}")[0] in (200, 204)
    assert request(port, "POST", "/api/cards/restore", {"card": snapshot})[0] == 201
    _, events = request(port, "GET", "/api/history")
    assert [e["kind"] for e in events if e["card"] == card["id"]] == ["create", "delete", "restore"]


def test_batch_add_is_idempotent_and_requires_if_match(running_board):
    port = running_board
    cards = [{"id": "mdaaaa", "title": "One", "column": "backlog"}, {"id": "mdbbbb", "title": "Two", "column": "done"}]
    assert request(port, "POST", "/api/cards/batch", {"cards": cards})[0] == 428
    assert request(port, "POST", "/api/cards/batch", {"cards": cards}, if_match=board_etag(port)) == (
        200, {"added": 2, "skipped": 0})
    assert request(port, "POST", "/api/cards/batch", {"cards": cards}, if_match=board_etag(port)) == (
        200, {"added": 0, "skipped": 2})
    _, board = request(port, "GET", "/api/board")
    assert [c["title"] for c in board["cards"] if c["id"].startswith("md")] == ["One", "Two"]
    assert "completedAt" in next(c for c in board["cards"] if c["id"] == "mdbbbb")
    assert request(port, "POST", "/api/cards/batch", {"cards": cards + cards[:1]}, if_match=board_etag(port))[0] == 400
    assert request(port, "POST", "/api/cards/batch", {"cards": []}, if_match=board_etag(port))[0] == 400


def test_flow_endpoint_reports_lead_and_cycle_time(running_board):
    port = running_board
    request(port, "GET", "/api/board")
    _, card = request(port, "POST", "/api/cards", {"title": "Flow", "column": "todo"})
    request(port, "PATCH", f"/api/cards/{card['id']}", {"column": "doing"})
    request(port, "PATCH", f"/api/cards/{card['id']}", {"column": "done"})
    status, stats = request(port, "GET", "/api/flow")
    assert status == 200
    assert stats["leadTime"]["count"] == 1 and stats["cycleTime"]["count"] == 1
    assert set(stats["daysInColumn"]) == {"backlog", "todo", "doing", "review", "done"}


def test_slow_header_trickle_is_cut_off_by_total_deadline(running_board, monkeypatch):
    import socket
    monkeypatch.setattr(server_module, "REQUEST_TIMEOUT", 0.4)
    with closing(socket.create_connection(("127.0.0.1", running_board), timeout=3)) as sock:
        sock.sendall(b"GET /api/board HTTP/1.1\r\nHost: localhost\r\n")
        started = time.monotonic()
        sock.settimeout(0.1)
        closed = False
        while time.monotonic() - started < 2.5 and not closed:  # each gap is under the per-read timeout
            try:
                sock.sendall(b"X-Slow: 1\r\n")
                closed = sock.recv(1) == b""
            except socket.timeout:
                pass
            except OSError:
                closed = True
        assert closed and time.monotonic() - started < 2.0


def test_foreign_host_header_is_rejected_even_with_matching_origin(running_board):
    port = running_board
    headers = {"Host": "evil.test:8080", "Origin": "http://evil.test:8080", "Content-Type": "application/json"}
    assert raw_request(port, "GET", "/api/board", headers)[0] == 421
    assert raw_request(port, "POST", "/api/cards", headers, '{"title":"x"}')[0] == 421
    assert raw_request(port, "GET", "/api/board", {"Host": f"localhost:{port}"})[0] == 200
    assert raw_request(port, "GET", "/api/board", {"Host": f"[::1]:{port}"})[0] == 200


def test_configured_origin_sets_the_allowed_host(running_board, monkeypatch):
    port = running_board
    monkeypatch.setenv("KANBAN_ORIGIN", "https://board.example")
    assert raw_request(port, "GET", "/api/board", {"Host": "board.example"})[0] == 200
    assert raw_request(port, "GET", "/api/board", {"Host": "evil.test"})[0] == 421


def test_malformed_credentials_warn_once(monkeypatch, capsys):
    from app import server
    monkeypatch.setenv("KANBAN_CREDENTIALS", "nocolon,alice:pw")
    for _ in range(3):
        assert server._parse_credentials() == {"alice": "pw"}
    assert capsys.readouterr().out.count("WARNING") == 1


def test_restore_returns_current_etag(running_board):
    port = running_board
    ids = [request(port, "POST", "/api/cards", {"title": t, "column": "todo"})[1]["id"] for t in "abc"]
    card = next(c for c in request(port, "GET", "/api/board")[1]["cards"] if c["id"] == ids[1])
    assert delete_request(port, f"/api/cards/{ids[1]}")[0] in (200, 204)
    with closing(http.client.HTTPConnection("127.0.0.1", port, timeout=2)) as conn:
        conn.request("POST", "/api/cards/restore", json.dumps({"card": card, "beforeId": ids[2]}),
                     {"Content-Type": "application/json"})
        response = conn.getresponse()
        response.read()
        assert response.status == 201
        assert response.getheader("ETag") == board_etag(port)


def test_cli_markdown_import_ids_ignore_file_location(running_board, tmp_path):
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    first, second = tmp_path / "a" / "TODO.md", tmp_path / "b" / "TODO.md"
    first.write_text("- [ ] Same task\n", encoding="utf-8")
    second.write_text("- [ ] Same task\n", encoding="utf-8")
    cmd = [sys.executable, "-m", "app.cli", "--url", f"http://127.0.0.1:{running_board}", "import", "--from", "markdown"]
    assert subprocess.check_output([*cmd, str(first)], text=True).strip() == "Imported 1 cards"
    assert subprocess.check_output([*cmd, str(second)], text=True).strip() == "Imported 0 cards"
    assert subprocess.check_output([*cmd, "--namespace", "other", str(second)], text=True).strip() == "Imported 1 cards"


def test_mcp_server_lists_adds_and_moves_with_conflicts(running_board):
    msgs = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "list_cards", "arguments": {}}},
        {"jsonrpc": "2.0", "id": 4, "method": "tools/call",
         "params": {"name": "add_card", "arguments": {"card": "Agent task @Bot p2", "column": "todo"}}},
    ]

    def session(lines):
        out = subprocess.run([sys.executable, "-m", "app.mcp", "--url", f"http://127.0.0.1:{running_board}"],
                             input="".join(json.dumps(m) + "\n" for m in lines), capture_output=True, text=True, check=True)
        return [json.loads(line) for line in out.stdout.splitlines()]

    replies = session(msgs)
    assert [r["id"] for r in replies] == [1, 2, 3, 4]  # the notification gets no reply
    assert {t["name"] for t in replies[1]["result"]["tools"]} == {"list_cards", "add_card", "move_card", "stuck_cards", "search_cards", "flow_stats"}
    stale = json.loads(replies[2]["result"]["content"][0]["text"])["revision"]
    card_id = json.loads(replies[3]["result"]["content"][0]["text"])["id"]
    assert request(running_board, "PATCH", f"/api/cards/{card_id}", {"title": "Human edit"})[0] == 200
    call = lambda i, args: {"jsonrpc": "2.0", "id": i, "method": "tools/call", "params": {"name": "move_card", "arguments": args}}
    stale_move, fresh_move = session([call(5, {"id": card_id, "column": "doing", "revision": stale}),
                                      call(6, {"id": card_id, "column": "doing"})])
    assert stale_move["result"]["isError"] and "HTTP 409" in stale_move["result"]["content"][0]["text"]
    assert not fresh_move["result"]["isError"]
    assert "no conflict protection" in json.loads(fresh_move["result"]["content"][0]["text"])["warning"]
    _, board = request(running_board, "GET", "/api/board")
    assert next(c for c in board["cards"] if c["id"] == card_id)["column"] == "doing"


def test_mcp_negotiates_protocol_and_rejects_bad_params():
    from app.mcp import PROTOCOLS, handle
    init = lambda v: handle(None, {"id": 1, "method": "initialize", "params": {"protocolVersion": v}})["result"]["protocolVersion"]
    assert init("2024-11-05") == "2024-11-05" and init("1999-01-01") == PROTOCOLS[0]
    assert handle(None, {"id": 2, "method": "tools/call", "params": "x"})["error"]["code"] == -32602


def test_mcp_stuck_cards_and_basic_auth(running_board):
    out = subprocess.run([sys.executable, "-m", "app.mcp", "--url", f"http://127.0.0.1:{running_board}", "--user", "u"],
                         input=json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                           "params": {"name": "stuck_cards", "arguments": {"min_days": 0}}}) + "\n",
                         capture_output=True, text=True, check=True, env={**os.environ, "KANBAN_MCP_PASSWORD": "pw"})
    assert json.loads(out.stdout)["result"]["isError"] is False


def test_api_stuck_reads_rotated_history(running_board, tmp_path):
    port = running_board
    card = request(port, "POST", "/api/cards", {"title": "old", "column": "doing"})[1]
    log = next(tmp_path.rglob("history.jsonl"))
    old = {"card": card["id"], "from": None, "to": "doing", "ts": time.time() - 30 * 86400, "kind": "create"}
    log.with_name("history.jsonl.1").write_text(json.dumps(old) + "\n")
    log.write_text(json.dumps({"card": "other", "from": None, "to": "todo", "ts": time.time(), "kind": "create"}) + "\n")
    status, stuck = request(port, "GET", "/api/stuck?min_days=3")
    assert status == 200 and [c["id"] for c in stuck] == [card["id"]] and stuck[0]["days"] >= 29
    assert request(port, "GET", "/api/stuck?min_days=x")[0] == 400
