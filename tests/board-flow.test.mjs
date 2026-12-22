import assert from "node:assert/strict";
import { test } from "node:test";
import { flowSummary, mountedPath } from "../app/static/board-flow.mjs";

test("API and uploads resolve under the mounted board", () => {
  for (const prefix of ["", "/kanban", "/kanban/demo"]) {
    for (const path of ["/api/board", "/api/board/move", "/api/upload", "/uploads/abc.png"]) {
      assert.equal(mountedPath(path, `https://board.example${prefix}/`), `https://board.example${prefix}${path}`);
    }
  }
});

test("forecast uses recent recorded completions and excludes backlog", () => {
  const day = 86400;
  const now = 40 * day;
  const board = {
    columns: [{ id: "doing", title: "In Progress" }, { id: "review", title: "In Review" }],
    cards: [
      { column: "backlog" }, { column: "doing" }, { column: "doing" }, { column: "review" },
      { column: "done" }, { column: "done", completedAt: now - 29 * day },
      { column: "done", completedAt: now + day },
      { column: "done", completedAt: now }, { column: "done", completedAt: now - day },
    ],
  };
  assert.match(flowSummary(board, now), /3 active · 2 completed/);
  assert.match(flowSummary(board, now), /At least 3 recorded completions/);
  board.cards.push({ column: "done", completedAt: now - 2 * day });
  assert.match(flowSummary(board, now), /In Progress \(2\).*28 days/);
});
