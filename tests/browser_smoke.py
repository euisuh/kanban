"""Run with pytest after installing Playwright and Chromium."""

import json
import os

from playwright.sync_api import expect, sync_playwright

from test_server import _png_bytes, isolate_uploads, running_board


def test_board_workflow(running_board):
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=os.environ.get("KANBAN_TEST_CHROME"))
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        page.goto(f"http://127.0.0.1:{running_board}/")
        quick_add = page.locator("#quick-add")
        card = page.locator('.card[data-id="welcome"]')
        expect(card).to_be_visible()

        pending = []
        page.route("**/api/cards", lambda route: pending.append(route))
        quick_add.fill("Submitted task")
        with page.expect_request("**/api/cards"):
            quick_add.press("Enter")
        quick_add.fill("Next draft")
        route = pending.pop()
        route.fulfill(response=route.fetch())
        expect(page.get_by_text("Submitted task", exact=True)).to_be_visible()
        expect(quick_add).to_have_value("Next draft")

        card.click()
        title = page.locator("#modal-title")
        title.fill("x" * 201)
        page.locator("#modal-save").click()
        expect(page.locator("#toast")).to_contain_text("title too long")
        expect(title).to_be_visible()

        page.route("**/api/cards/welcome", lambda route: pending.append(route))
        title.fill("Saved title")
        with page.expect_request("**/api/cards/welcome"):
            page.locator("#modal-save").click()
        page.locator("#modal-cancel").click()
        card.click()
        title.fill("New modal draft")
        route = pending.pop()
        route.fulfill(response=route.fetch())
        expect(card).to_contain_text("Saved title")
        expect(title).to_have_value("New modal draft")
        page.locator("#modal-cancel").click()
        page.unroute("**/api/cards/welcome")
        page.reload()
        expect(card).to_contain_text("Saved title")

        page.locator("#theme-toggle").click()
        chosen = page.evaluate("document.documentElement.dataset.theme")
        page.reload()
        assert page.evaluate("document.documentElement.dataset.theme") == chosen  # theme survives reload

        grip = card.locator(".card-grip")
        todo = page.locator('[data-col-id="todo"]')
        page.evaluate("""
            window.addEventListener('pointerdown', event => {
              window.dragPointerId = event.pointerId;
            }, {capture: true});
        """)
        moves = []
        page.on("request", lambda req: moves.append(req) if req.url.endswith("/api/board/move") else None)
        for signal in ("Escape", "pointercancel", "drop"):
            source = grip.bounding_box()
            target = todo.bounding_box()
            page.mouse.move(source["x"] + source["width"] / 2, source["y"] + source["height"] / 2)
            page.mouse.down()
            page.mouse.move(target["x"] + target["width"] / 2, target["y"] + 80, steps=6)
            expect(todo).to_have_class("column drag-over")
            if signal == "Escape":
                page.keyboard.press("Escape")
            elif signal == "pointercancel":
                page.evaluate("""
                    window.dispatchEvent(new PointerEvent('pointercancel', {pointerId: window.dragPointerId}));
                """)
            page.mouse.up()
            expect(todo.locator(".card[data-id=welcome]")).to_have_count(int(signal == "drop"))
        assert len(moves) == 1

        page.locator("#bg-toggle").click()
        page.get_by_role("button", name="Upload", exact=True).click()
        page.locator("#bg-file-input").set_input_files({
            "name": "background.png", "mimeType": "image/png", "buffer": _png_bytes(),
        })
        expect(page.locator(".drop-upload img")).to_be_visible()
        page.locator("#bg-apply").click()
        expect(page.locator("#bg-layer")).to_have_attribute("data-on", "1")

        page.locator("#bg-toggle").click()
        with page.expect_download() as download:
            page.get_by_role("link", name="Export JSON").click()
        assert download.value.suggested_filename == "kanban-board.json"
        page.locator("#bg-close").click()
        quick_add.fill("After backup")
        page.unroute("**/api/cards")
        quick_add.press("Enter")
        after_backup = page.locator(".card").get_by_text("After backup", exact=True)
        expect(after_backup).to_be_visible()
        page.locator("#bg-toggle").click()
        page.once("dialog", lambda dialog: dialog.accept())
        page.locator("#board-import-file").set_input_files(download.value.path())
        expect(page.locator("#toast")).to_contain_text("Board imported")
        expect(after_backup).to_have_count(0)


def test_trello_merge_from_board_settings(running_board):
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=os.environ.get("KANBAN_TEST_CHROME"))
        page = browser.new_page()
        page.goto(f"http://127.0.0.1:{running_board}/")
        welcome = page.locator('.card[data-id="welcome"]')
        expect(welcome).to_be_visible()
        page.locator("#bg-toggle").click()
        source = {"lists": [{"id": "list", "name": "Ideas"}], "cards": [
            {"id": "trello", "name": "Trello task", "idList": "list", "due": "2027-01-01T00:00:00Z"},
        ]}
        page.locator("#board-import-file").set_input_files({
            "name": "trello.json", "mimeType": "application/json", "buffer": json.dumps(source).encode(),
        })
        expect(page.locator("#trello-summary")).to_have_text("1 to add · 0 skipped · 0 shortened")
        imported = page.locator('.card[data-id="trello"]')
        expect(imported).to_have_count(0)
        page.get_by_role("button", name="Merge Trello cards").click()
        expect(imported).to_be_visible()
        expect(welcome).to_be_visible()
        imported.click()
        expect(page.locator("#modal-due")).to_contain_text("Due ")


def test_move_card_with_keyboard(running_board):
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=os.environ.get("KANBAN_TEST_CHROME"))
        page = browser.new_page()
        page.goto(f"http://127.0.0.1:{running_board}/")
        card = page.get_by_role("button", name="Make the board yours")
        card.press("Enter")
        status = page.get_by_label("Status")
        expect(status).to_have_value("backlog")
        page.keyboard.press("Tab")
        expect(status).to_be_focused()
        page.keyboard.press("End")
        expect(status).to_have_value("done")
        page.get_by_role("button", name="Save").press("Enter")
        moved = page.locator('[data-col-id="done"]').get_by_role("button", name="Make the board yours")
        expect(moved).to_be_focused()
        page.reload()
        expect(moved).to_be_visible()


def test_live_sync_preserves_draft_and_confirms_overwrite(running_board):
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=os.environ.get("KANBAN_TEST_CHROME"))
        context = browser.new_context()
        phone, laptop = context.new_page(), context.new_page()
        for page in (phone, laptop):
            page.goto(f"http://127.0.0.1:{running_board}/")
            page.locator('.card[data-id="welcome"]').click()
        phone.locator("#modal-title").fill("Phone title")
        laptop.locator("#modal-title").fill("Laptop title")
        laptop.locator("#modal-notes").fill("Laptop notes")
        laptop.locator("#modal-save").click()
        expect(phone.locator('.card[data-id="welcome"]')).to_contain_text("Laptop title")
        expect(phone.locator("#modal-title")).to_have_value("Phone title")

        with phone.expect_event("dialog", predicate=lambda dialog: "title" in dialog.message) as prompt:
            phone.once("dialog", lambda dialog: dialog.dismiss())
            phone.locator("#modal-save").click()
        assert prompt.value.type == "confirm"
        expect(phone.locator("#modal-title")).to_have_value("Phone title")
        expect(phone.locator("#modal-save")).to_be_enabled()
        phone.once("dialog", lambda dialog: dialog.accept())
        phone.locator("#modal-save").click()
        expect(laptop.locator('.card[data-id="welcome"]')).to_contain_text("Phone title")
        laptop.reload()
        laptop.locator('.card[data-id="welcome"]').click()
        expect(laptop.locator("#modal-notes")).to_have_value("Laptop notes")


def test_stale_delete_preserves_edit_and_fresh_delete_can_undo(running_board):
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=os.environ.get("KANBAN_TEST_CHROME"))
        page = browser.new_page()
        base = f"http://127.0.0.1:{running_board}"
        page.goto(base)
        card = page.locator('.card[data-id="welcome"]')
        card.click()
        assert page.request.patch(f"{base}/api/cards/welcome", data={"title": "Concurrent edit"}).ok
        page.locator("#modal-delete").click()
        expect(page.locator("#toast")).to_contain_text("Card changed")
        expect(card).to_contain_text("Concurrent edit")
        card.click()
        page.locator("#modal-delete").click()
        expect(card).to_have_count(0)
        page.get_by_role("button", name="Undo").click()
        expect(card).to_contain_text("Concurrent edit")
