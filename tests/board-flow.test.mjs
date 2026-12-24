import assert from "node:assert/strict";
import { test } from "node:test";
import { deliveryForecast, flowSummary, mountedPath, mulberry32, parseQuickAdd } from "../app/static/board-flow.mjs";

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
  const summary = flowSummary(board, now);
  assert.match(summary, /3 active · 3 completed in the past 28 days/);
  assert.match(summary, /In Progress \(2\)/);
  assert.doesNotMatch(summary, /days to clear active work/);
});

test("Monte Carlo forecast scores historical deadlines against later completions", () => {
  const day = 86400;
  const now = 100 * day;
  const board = {
    cards: [
      { column: "review", createdAt: now - 0.5 * day }, { column: "backlog" },
      ...Array.from({ length: 77 }, (_, i) => ({
        column: "done", createdAt: now - (i + 8) * day, completedAt: now - (i + 7.5) * day,
      })),
    ],
  };
  const result = deliveryForecast(board, now, () => 0.5);
  assert.match(result, /85%.*within 1 day/);
  assert.match(result, /7\/7 deadlines met/);
  board.cards[0].completedAt = null;
  assert.equal(deliveryForecast(board, now, () => 0.5), result);
});

test("Monte Carlo forecast handles sparse data and a deadline beyond the simulation horizon", () => {
  const day = 86400;
  const now = 100 * day;
  const board = { cards: [
    { column: "todo" },
    { column: "done", completedAt: now - day },
    { column: "done", completedAt: now - 2 * day },
    { column: "done", completedAt: now + day },
  ] };
  assert.equal(deliveryForecast(board, now, () => 0), "");
  board.cards.push({ column: "done", completedAt: now - 3 * day });
  assert.match(deliveryForecast(board, now, () => 0), /Fewer than 85%.*within 90 days/);
  assert.match(deliveryForecast(board, now, () => 0), /no eligible past deadlines/);
});

test("historical deadlines use the work unfinished at the checkpoint", () => {
  const day = 86400;
  const now = 100 * day;
  const done = (created, completed) => ({
    column: "done", createdAt: now - created * day, completedAt: now - completed * day,
  });
  const board = { cards: [
    { column: "doing", createdAt: now - day },
    done(8, 6.5), done(8, 0.5),
    done(7.5, 7.5), done(8.5, 8.5), done(9.5, 9.5),
  ] };
  assert.match(deliveryForecast(board, now, () => 0), /0\/1 deadlines met/);
});

test("backtest ignores completions of cards created after the checkpoint", () => {
  const day = 86400;
  const now = 100 * day;
  const board = { cards: [
    { column: "review", createdAt: now - 57 * day },
    // each done card is created and finished after any checkpoint that could count it
    ...Array.from({ length: 77 }, (_, i) => ({
      column: "done", createdAt: now - (i + 7.5) * day, completedAt: now - (i + 7.5) * day,
    })),
  ] };
  const result = deliveryForecast(board, now, () => 0.5);
  assert.match(result, /0\/\d+ deadlines met/);
});

test("seeded forecast is stable for one board revision", () => {
  const first = mulberry32(42);
  const second = mulberry32(42);
  const run = (rng) => Array.from({ length: 5 }, rng);
  assert.deepEqual(run(first), run(second));
  assert.notDeepEqual(run(mulberry32(1)), run(mulberry32(2)));
});

test("quick-add parser matches the shared cases", async () => {
  const { readFileSync } = await import("node:fs");
  const cases = JSON.parse(readFileSync(new URL("./quick_add_cases.json", import.meta.url), "utf8"));
  for (const { raw, ...want } of cases) assert.deepEqual(parseQuickAdd(raw), want, raw);
});
