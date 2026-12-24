import { deliveryForecast, flowSummary, mountedPath, mulberry32 } from "./board-flow.mjs";

/* ============================================================
   Kanban — Triage design system, vanilla JS
   ============================================================ */

// ── Design constants ─────────────────────────────────────────

const PRIORITIES = {
  1: { short: "P1", name: "Urgent", color: "#e0524d" },
  2: { short: "P2", name: "High",   color: "#e08a2f" },
  3: { short: "P3", name: "Medium", color: "#2b93e0" },
  4: { short: "P4", name: "Low",    color: "#7c8a99" },
};

const PROJECT_PALETTE = [
  "#2b93e0", "#8a6cd1", "#2f9268", "#e08a2f",
  "#e0524d", "#4f7fe0", "#19b0c9", "#9268a0",
];

const BG_PRESETS = [
  { id: "sky",  label: "Sky",  css: "linear-gradient(160deg,#dcebfb,#a9d2f2 55%,#6aa9e0)" },
  { id: "mist", label: "Mist", css: "linear-gradient(160deg,#eef4f9,#cfe0ee 55%,#9fbdd6)" },
  { id: "dusk", label: "Dusk", css: "linear-gradient(160deg,#d7e3f2,#9fb0d8 55%,#5d6aa0)" },
  { id: "teal", label: "Teal", css: "linear-gradient(160deg,#d6f0ef,#9ad6d4 55%,#4f9b9a)" },
];

function projectColor(name) {
  let h = 0;
  for (const ch of String(name)) h = (h * 31 + ch.charCodeAt(0)) >>> 0;
  return PROJECT_PALETTE[h % PROJECT_PALETTE.length];
}

// ── API ───────────────────────────────────────────────────────

let pendingWrites = 0;
let writeGeneration = 0;
let forceRefresh = false;

async function api(path, { headers, readTag = false, ...options } = {}) {
  const previousTag = boardTag;
  if (options.method) {
    pendingWrites++;
    writeGeneration++;
  }
  try {
    const res = await fetch(mountedPath(path, document.baseURI), {
      ...options,
      headers: { "content-type": "application/json", ...headers },
    });
    if (!res.ok) {
      const body = await res.json().catch(() => ({ error: res.statusText }));
      throw Object.assign(new Error(body.error || res.statusText), { status: res.status });
    }
    const body = res.status === 204 ? null : await res.json();
    const etag = res.headers.get("etag");
    if (options.method && !readTag && etag) {
      if (previousTag && boardTag === previousTag
          && BigInt(etag.slice(1, -1)) === BigInt(previousTag.slice(1, -1)) + 1n) {
        boardTag = etag;
      } else {
        forceRefresh = true;
        scheduleRefresh();
      }
    }
    if (path === "/api/board" || readTag) {
      return { body, etag, demo: res.headers.has("x-kanban-demo") };
    }
    return body;
  } finally {
    if (options.method) pendingWrites--;
  }
}

// ── State ─────────────────────────────────────────────────────

let board = { settings: { background: { type: "none", value: "", fit: "cover" } }, columns: [], cards: [] };
let boardTag = null;
let demoBoard = false;
let dragId = null;
let movePending = false;
let dropInfo = null;   // { colId, beforeId, index }
let activeCardId = null;
let toastTimer = null;

// ── Pointer drag state ────────────────────────────────────────
let dragState = null;  // { id, startX, startY, offX, offY, w, started, threshold }
let ghostEl   = null;
let justDragged = false;
let justDraggedTimer = null;
let rafId = 0;
let autoScroll = { vx: 0, vy: 0, colBody: null, x: 0, y: 0 };

// filter state
let searchQuery = "";
let projFilter = new Set();
let priFilter  = new Set();

// background panel draft state
let bgRevision = 0;
let bgDraft = { mode: "none", value: "", scrim: 30, uploadDataUrl: "" };

// ── Quick-add parser ──────────────────────────────────────────

function parseQuickAdd(raw) {
  let text = raw;
  let notes = "";
  let project = "";
  let priority = 3;

  const pipeIdx = text.indexOf("|");
  if (pipeIdx !== -1) {
    notes = text.slice(pipeIdx + 1).trim();
    text  = text.slice(0, pipeIdx).trim();
  }

  text = text.replace(/@(\S+)/g, (_, w) => { project = w.trim(); return ""; }).trim();
  text = text.replace(/\bp([1-4])\b/gi, (_, n) => { priority = parseInt(n, 10); return ""; }).trim();
  text = text.replace(/\s{2,}/g, " ").trim();

  return { title: text, notes, project, priority };
}

// ── Filtering / sorting ───────────────────────────────────────

function matchesFilters(card, query) {
  return (!projFilter.size || projFilter.has(card.project || ""))
    && (!priFilter.size || priFilter.has(card.priority))
    && (!query || [card.title, card.notes, card.project]
      .some((value) => String(value || "").toLowerCase().includes(query)));
}

// ── Render ────────────────────────────────────────────────────

const boardEl      = document.getElementById("board");
const columnTpl    = document.getElementById("column-template");
const cardTpl      = document.getElementById("card-template");
const searchInput  = document.getElementById("search-input");
const projGroup    = document.getElementById("proj-filter-group");
const priGroup     = document.getElementById("pri-filter-group");
const clearBtn     = document.getElementById("clear-filters");

function formatShortDate(ts) {
  return new Date(ts * 1000).toLocaleDateString("en-US", { month: "short", day: "numeric" });
}

function formatDate(ts) {
  return new Date(ts * 1000).toLocaleDateString("en-US", { month: "short", day: "numeric", year: "numeric" });
}

function renderProjFilterChips() {
  // keep the lbl span, remove previous chips
  const existing = projGroup.querySelectorAll(".fchip");
  existing.forEach((el) => el.remove());

  const projects = [...new Set(board.cards.map((c) => c.project).filter(Boolean))].sort((a, b) => a.localeCompare(b));
  for (const name of projects) {
    const color = projectColor(name);
    const btn = document.createElement("button");
    btn.className = "fchip";
    btn.type = "button";
    btn.dataset.on = projFilter.has(name) ? "1" : "0";
    btn.style.setProperty("--chip-color", color);
    btn.innerHTML = `<i class="swatch" style="background:${color}"></i>${esc(name)}`;
    btn.addEventListener("click", () => {
      projFilter.has(name) ? projFilter.delete(name) : projFilter.add(name);
      render();
    });
    projGroup.appendChild(btn);
  }
}

function renderPriFilterChips() {
  const existing = priGroup.querySelectorAll(".fchip");
  existing.forEach((el) => el.remove());

  for (const [num, p] of Object.entries(PRIORITIES)) {
    const pri = parseInt(num, 10);
    const btn = document.createElement("button");
    btn.className = "fchip";
    btn.type = "button";
    btn.dataset.on = priFilter.has(pri) ? "1" : "0";
    btn.style.setProperty("--chip-color", p.color);
    btn.innerHTML = `<i class="swatch" style="background:${p.color};border-radius:50%"></i>${p.short}`;
    btn.addEventListener("click", () => {
      priFilter.has(pri) ? priFilter.delete(pri) : priFilter.add(pri);
      render();
    });
    priGroup.appendChild(btn);
  }
}

function renderCard(card) {
  const node = cardTpl.content.firstElementChild.cloneNode(true);
  const col = board.columns.find((c) => c.id === card.column);
  const pri = PRIORITIES[card.priority] || PRIORITIES[4];
  const projColor = card.project ? projectColor(card.project) : "#7c8a99";

  node.dataset.id = card.id;
  node.style.setProperty("--pri-color", pri.color);
  node.style.setProperty("--proj-color", projColor);
  node.style.setProperty("--st-color", col ? col.accent : "#7c8a99");
  if (dragId === card.id) node.classList.add("dragging");

  node.querySelector(".title").textContent = card.title;

  // status pill
  const sname = node.querySelector(".sname");
  sname.textContent = col ? col.title : "";

  // desc / notes
  const descEl = node.querySelector(".desc");
  if (card.notes && card.notes.trim()) {
    descEl.textContent = card.notes;
  } else {
    descEl.remove();
  }

  // project chip
  node.querySelector(".pname").textContent = card.project || "—";

  // priority
  node.querySelector(".pshort").textContent = pri.short;

  // pointer drag — grip initiates drag on all devices; card body only for mouse
  const grip = node.querySelector(".card-grip");
  grip.addEventListener("click", (e) => e.stopPropagation());
  grip.addEventListener("pointerdown", (e) => { e.stopPropagation(); beginDrag(e, card.id, true); });

  node.addEventListener("pointerdown", (e) => {
    if (e.target.closest(".card-grip")) return;
    beginDrag(e, card.id, false);
  });

  node.addEventListener("click", (e) => {
    if (e.target.closest(".card-grip")) return;
    if (justDragged && e.detail) return;
    openModal(card.id);
  });

  return node;
}

const forecastEl = document.getElementById("delivery-forecast");
const flowDetails = forecastEl.closest("details");

function renderForecast() {
  if (!flowDetails.open) return;
  forecastEl.textContent = deliveryForecast(board, undefined, mulberry32(Number(boardTag?.slice(1, -1)) || 0));
  forecastEl.hidden = !forecastEl.textContent;
}

flowDetails.addEventListener("toggle", renderForecast);

// Cycle-time scatter (one dot per finished card, p50/p85 lines) from /api/flow, drawn as plain SVG.
const cycleChartEl = document.getElementById("cycle-chart");

function drawCycleChart(flow) {
  const dots = flow.cycleSamples || [];
  cycleChartEl.hidden = dots.length < 2;
  if (cycleChartEl.hidden) return;
  const ns = "http://www.w3.org/2000/svg", W = 480, H = 160, pad = 28;
  const t0 = dots[0].ts, span = Math.max(1, dots[dots.length - 1].ts - t0);
  const top = Math.max(flow.cycleTime.p85 || 0, ...dots.map((d) => d.days), 0.1);
  const x = (ts) => pad + ((ts - t0) / span) * (W - pad - 8);
  const y = (days) => H - pad - (days / top) * (H - pad - 8);
  const svg = document.createElementNS(ns, "svg");
  svg.setAttribute("viewBox", `0 0 ${W} ${H}`);
  svg.setAttribute("role", "img");
  svg.setAttribute("aria-label", `Cycle time per finished card: median ${flow.cycleTime.p50} days, 85th percentile ${flow.cycleTime.p85} days`);
  const add = (tag, attrs, text) => {
    const el = document.createElementNS(ns, tag);
    for (const [k, v] of Object.entries(attrs)) el.setAttribute(k, v);
    if (text) el.textContent = text;
    svg.append(el);
  };
  add("line", { x1: pad, y1: H - pad, x2: W - 8, y2: H - pad, stroke: "currentColor", opacity: 0.3 });
  for (const [label, days] of [["p50", flow.cycleTime.p50], ["p85", flow.cycleTime.p85]]) {
    add("line", { x1: pad, y1: y(days), x2: W - 8, y2: y(days), stroke: "currentColor", "stroke-dasharray": "4 3", opacity: 0.6 });
    add("text", { x: W - 8, y: y(days) - 3, "text-anchor": "end", "font-size": 10, fill: "currentColor" }, `${label} ${days}d`);
  }
  for (const d of dots) add("circle", { cx: x(d.ts), cy: y(d.days), r: 3, fill: "currentColor", opacity: 0.8 });
  add("text", { x: 2, y: 12, "font-size": 10, fill: "currentColor" }, `${top.toFixed(1)}d`);
  const cap = document.createElement("figcaption");
  cap.textContent = "Cycle time per finished card, by completion date";
  cycleChartEl.replaceChildren(svg, cap);
}

flowDetails.addEventListener("toggle", async () => {
  if (!flowDetails.open) return;
  try {
    drawCycleChart(await api("/api/flow"));
  } catch {
    cycleChartEl.hidden = true;
  }
});

function render() {
  renderProjFilterChips();
  renderPriFilterChips();

  const anyFilter = projFilter.size || priFilter.size || searchQuery.trim();
  clearBtn.hidden = !anyFilter;

  document.getElementById("flow-summary").textContent = flowSummary(board);
  renderForecast();
  boardEl.replaceChildren();

  const query = searchQuery.trim().toLowerCase();
  const grouped = new Map(board.columns.map((col) => [col.id, []]));
  for (const card of board.cards) grouped.get(card.column).push(card);

  for (const col of board.columns) {
    const colNode = columnTpl.content.firstElementChild.cloneNode(true);
    colNode.dataset.colId = col.id;

    const tag    = colNode.querySelector(".tag");
    const nameEl = colNode.querySelector(".name");
    const countEl = colNode.querySelector(".count");
    const cards   = colNode.querySelector(".col-cards");

    tag.style.background = col.accent || "#7c8a99";
    nameEl.textContent   = col.title;

    const group = grouped.get(col.id);
    const total = group.length;
    const visible = group.filter((card) => matchesFilters(card, query))
      .sort((a, b) => (a.sortIndex ?? 0) - (b.sortIndex ?? 0) || a.createdAt - b.createdAt);
    countEl.textContent = anyFilter ? `${visible.length}/${total}` : total;

    if (visible.length === 0) {
      const empty = document.createElement("div");
      empty.className = "col-empty";
      empty.textContent = anyFilter ? "No matching cards" : "Drag cards here";
      cards.appendChild(empty);
    } else {
      for (const card of visible) {
        cards.appendChild(renderCard(card));
      }
    }

    boardEl.appendChild(colNode);
  }
}

// ── Pointer drag engine ───────────────────────────────────────

function computeDropFromPoint(x, y, skipId) {
  const el = document.elementFromPoint(x, y);
  if (!el) return null;
  const colEl = el.closest(".column");
  if (!colEl) return null;
  const colId = colEl.dataset.colId;
  const body  = colEl.querySelector(".col-cards");
  if (!body) return { colId, index: 0, beforeId: null };
  const cardEls = [...body.querySelectorAll(".card")].filter((c) => c.dataset.id !== skipId);
  let index = cardEls.length;
  let beforeId = null;
  for (let i = 0; i < cardEls.length; i++) {
    const r = cardEls[i].getBoundingClientRect();
    if (y < r.top + r.height / 2) { index = i; beforeId = cardEls[i].dataset.id; break; }
  }
  return { colId, index, beforeId };
}

function updateDropVisuals(info) {
  // clear all highlights and drop lines
  document.querySelectorAll(".column.drag-over").forEach((c) => c.classList.remove("drag-over"));
  document.querySelectorAll(".drop-line").forEach((l) => l.remove());
  if (!info) return;

  const colEl = document.querySelector(`.column[data-col-id="${CSS.escape(info.colId)}"]`);
  if (!colEl) return;
  colEl.classList.add("drag-over");

  const body     = colEl.querySelector(".col-cards");
  const cardEls  = [...body.querySelectorAll(".card")].filter((c) => c.dataset.id !== dragId);
  const line     = document.createElement("div");
  line.className = "drop-line";
  if (info.index >= cardEls.length) {
    body.appendChild(line);
  } else {
    body.insertBefore(line, cardEls[info.index]);
  }
}

function tickAutoScroll() {
  const s = autoScroll;
  const boardScroll = document.querySelector(".board-scroll");
  if (boardScroll && s.vx) boardScroll.scrollLeft += s.vx;
  if (s.colBody && s.vy) s.colBody.scrollTop += s.vy;
  if (s.vx || s.vy) {
    const d = computeDropFromPoint(s.x, s.y, dragId);
    if (d) { dropInfo = d; updateDropVisuals(d); }
    rafId = requestAnimationFrame(tickAutoScroll);
  } else { rafId = 0; }
}

function updateAutoScroll(x, y) {
  const boardScroll = document.querySelector(".board-scroll");
  let vx = 0;
  if (boardScroll) {
    const r = boardScroll.getBoundingClientRect(), edge = 64;
    if (x < r.left + edge) vx = -Math.ceil((r.left + edge - x) / 5);
    else if (x > r.right - edge) vx = Math.ceil((x - (r.right - edge)) / 5);
  }
  let colBody = null, vy = 0;
  const el = document.elementFromPoint(x, y);
  const cb = el && el.closest(".col-cards");
  if (cb) {
    const r = cb.getBoundingClientRect(), edge = 52;
    if (y < r.top + edge) vy = -Math.ceil((r.top + edge - y) / 4);
    else if (y > r.bottom - edge) vy = Math.ceil((y - (r.bottom - edge)) / 4);
    colBody = cb;
  }
  autoScroll = { vx, vy, colBody, x, y };
  if ((vx || vy) && !rafId) rafId = requestAnimationFrame(tickAutoScroll);
}

function stopAutoScroll() {
  if (rafId) { cancelAnimationFrame(rafId); rafId = 0; }
  autoScroll = { vx: 0, vy: 0, colBody: null, x: 0, y: 0 };
}

function createGhost(cardId, x, y, offX, offY, w) {
  if (ghostEl) ghostEl.remove();
  const srcEl = document.querySelector(`.card[data-id="${CSS.escape(cardId)}"]`);
  if (!srcEl) return;
  ghostEl = document.createElement("div");
  ghostEl.className = "drag-ghost";
  ghostEl.style.width = w + "px";
  ghostEl.innerHTML = srcEl.outerHTML;
  ghostEl.style.left = (x - offX) + "px";
  ghostEl.style.top  = (y - offY) + "px";
  document.body.appendChild(ghostEl);
}

function moveGhost(x, y) {
  if (!ghostEl || !dragState) return;
  ghostEl.style.left = (x - dragState.offX) + "px";
  ghostEl.style.top  = (y - dragState.offY) + "px";
}

function removeGhost() {
  if (ghostEl) { ghostEl.remove(); ghostEl = null; }
}

function onPointerMove(e) {
  const d = dragState;
  if (!d || e.pointerId !== d.pointerId) return;
  const dx = e.clientX - d.startX, dy = e.clientY - d.startY;
  if (!d.started) {
    if (Math.hypot(dx, dy) < d.threshold) return;
    d.started = true;
    dragId = d.id;
    document.body.classList.add("dragging-active");
    createGhost(d.id, e.clientX, e.clientY, d.offX, d.offY, d.w);
    render(); // re-render to show .dragging class
  }
  e.preventDefault();
  moveGhost(e.clientX, e.clientY);
  const info = computeDropFromPoint(e.clientX, e.clientY, d.id);
  dropInfo = info;
  updateDropVisuals(info);
  updateAutoScroll(e.clientX, e.clientY);
}

function endDrag() {
  window.removeEventListener("pointermove", onPointerMove);
  window.removeEventListener("pointerup", onPointerUp);
  window.removeEventListener("pointercancel", cancelDrag);
  stopAutoScroll();
  document.body.classList.remove("dragging-active");
  removeGhost();

  const d = dragState;
  const info = dropInfo;
  dragState = null;
  dragId = null;
  dropInfo = null;
  updateDropVisuals(null);

  if (d && d.started) {
    justDragged = true;
    clearTimeout(justDraggedTimer);
    justDraggedTimer = setTimeout(() => { justDragged = false; }, 320);
    return { id: d.id, info };
  }
  return null;
}

function cancelDrag(e) {
  if (e && e.pointerId !== dragState?.pointerId) return;
  if (endDrag()) render();
}

async function onPointerUp(e) {
  if (e.pointerId !== dragState?.pointerId) return;
  const drop = endDrag();
  if (!drop) return;

  const { id, info } = drop;
  if (info && info.beforeId !== id) {
    try { await moveCard(id, info.colId, info.beforeId); }
    catch (err) {
      scheduleRefresh();
      showToast(err.message);
      render();
    }
  } else {
    render();
  }
}

function beginDrag(e, cardId, fromGrip) {
  if (movePending || dragState) return;
  if (e.pointerType === "mouse" && e.button !== 0) return;
  if (!fromGrip && e.pointerType !== "mouse") return; // touch must use the grip
  const cardEl = e.currentTarget.closest(".card");
  if (!cardEl) return;
  e.preventDefault();
  try { e.currentTarget.setPointerCapture(e.pointerId); } catch (_) {}
  const rect = cardEl.getBoundingClientRect();
  dragState = {
    id: cardId, pointerId: e.pointerId, started: false,
    startX: e.clientX, startY: e.clientY,
    offX: e.clientX - rect.left, offY: e.clientY - rect.top,
    w: rect.width,
    threshold: fromGrip ? 3 : 6,
  };
  window.addEventListener("pointermove", onPointerMove, { passive: false });
  window.addEventListener("pointerup", onPointerUp);
  window.addEventListener("pointercancel", cancelDrag);
}

// ── CRUD ──────────────────────────────────────────────────────

async function updateCard(id, patch, shouldRender = true, etag = null) {
  const updated = await api(`/api/cards/${encodeURIComponent(id)}`, {
    method: "PATCH",
    headers: etag ? { "If-Match": etag } : {},
    body: JSON.stringify(patch),
  });
  board.cards = board.cards.map((c) => (c.id === id ? updated : c));
  if (shouldRender) render();
  return updated;
}

async function moveCard(id, colId, beforeId) {
  movePending = true;
  try {
    const changed = await api("/api/board/move", {
      method: "PATCH",
      headers: { "If-Match": boardTag },
      body: JSON.stringify({ id, column: colId, beforeId }),
    });
    if (!changed.length) scheduleRefresh();
    const positions = new Map(changed.map((card) => [card.id, card]));
    board.cards = board.cards.map((card) => ({ ...card, ...positions.get(card.id) }));
    render();
  } finally {
    movePending = false;
  }
}

// ── Toast ─────────────────────────────────────────────────────

const toastEl = document.getElementById("toast");

function showUndo(card) {
  if (toastTimer) clearTimeout(toastTimer);
  toastEl.replaceChildren();
  const label = document.createElement("span");
  label.textContent = "Card deleted";
  const undoBtn = document.createElement("button");
  undoBtn.type = "button";
  undoBtn.textContent = "Undo";
  undoBtn.addEventListener("click", async () => {
    if (toastTimer) clearTimeout(toastTimer);
    toastEl.hidden = true;
    try {
      const siblings = board.cards.filter((c) => c.column === card.column)
        .sort((x, y) => x.sortIndex - y.sortIndex || x.createdAt - y.createdAt);
      const next = siblings.find((c) => c.sortIndex >= card.sortIndex);
      await api("/api/cards/restore", {
        method: "POST",
        body: JSON.stringify({ card, beforeId: next ? next.id : null }),
      });
      forceRefresh = true;  // the restore advanced boardTag; the local board still lacks the card
      await refreshBoard();
    } catch (err) {
      console.error("Undo failed:", err);
      showToast("Undo failed — card could not be restored");
    }
  });
  toastEl.append(label, undoBtn);
  toastEl.hidden = false;
  toastTimer = setTimeout(() => { toastEl.hidden = true; }, 5000);
}

function showToast(msg) {
  if (toastTimer) clearTimeout(toastTimer);
  toastEl.replaceChildren();
  toastEl.append(document.createTextNode(msg));
  toastEl.hidden = false;
  toastTimer = setTimeout(() => { toastEl.hidden = true; }, 2200);
}

// ── Modal ─────────────────────────────────────────────────────

const modalOverlay  = document.getElementById("modal-overlay");
const modalColumn   = document.getElementById("modal-column");
const modalTitle    = document.getElementById("modal-title");
const modalNotes    = document.getElementById("modal-notes");
const modalProjChoose = document.getElementById("modal-proj-choose");
const modalPriChoose  = document.getElementById("modal-pri-choose");
const modalClose    = document.getElementById("modal-close");
const modalCancel   = document.getElementById("modal-cancel");
const modalSave     = document.getElementById("modal-save");
const modalDelete   = document.getElementById("modal-delete");

let modalDraft = null;
let modalBase = null;
let modalTag = null;
let modalRevision = 0;

function openModal(cardId) {
  const card = board.cards.find((c) => c.id === cardId);
  if (!card) return;
  activeCardId = cardId;
  modalDraft = { ...card };
  modalBase = card;
  modalTag = boardTag;
  modalRevision++;

  modalColumn.replaceChildren(...board.columns.map((col) => new Option(col.title, col.id)));
  modalColumn.value = card.column;

  modalTitle.value = card.title;
  modalNotes.value  = card.notes || "";
  const due = document.getElementById("modal-due");
  const dueDate = card.due && new Date(card.due);
  due.hidden = !dueDate || Number.isNaN(dueDate.getTime());
  due.textContent = due.hidden ? "" : `Due ${dueDate.toLocaleString()}`;

  // project chips
  const projects = [...new Set(board.cards.map((c) => c.project).filter(Boolean))].sort();
  if (card.project && !projects.includes(card.project)) projects.unshift(card.project);

  modalProjChoose.replaceChildren();
  for (const name of projects) {
    const color = projectColor(name);
    const btn = document.createElement("button");
    btn.type = "button";
    btn.dataset.on = (modalDraft.project === name) ? "1" : "0";
    btn.style.setProperty("--ch-color", color);
    btn.innerHTML = `<i class="swatch" style="background:${color}"></i>${esc(name)}`;
    btn.addEventListener("click", () => {
      modalDraft.project = name;
      modalRevision++;
      modalProjChoose.querySelectorAll("button").forEach((b) => {
        b.dataset.on = b === btn ? "1" : "0";
      });
    });
    modalProjChoose.appendChild(btn);
  }

  // priority chips
  modalPriChoose.replaceChildren();
  for (const [num, p] of Object.entries(PRIORITIES)) {
    const pri = parseInt(num, 10);
    const btn = document.createElement("button");
    btn.type = "button";
    btn.dataset.on = (modalDraft.priority === pri) ? "1" : "0";
    btn.style.setProperty("--ch-color", p.color);
    btn.innerHTML = `<i class="swatch" style="background:${p.color};border-radius:50%"></i>${p.short} <small style="opacity:.6;font-size:10px">${p.name}</small>`;
    btn.addEventListener("click", () => {
      modalDraft.priority = pri;
      modalRevision++;
      modalPriChoose.querySelectorAll("button").forEach((b) => {
        b.dataset.on = b === btn ? "1" : "0";
      });
    });
    modalPriChoose.appendChild(btn);
  }

  modalOverlay.hidden = false;
  modalTitle.focus();
}

function closeModal() {
  modalOverlay.hidden = true;
  boardEl.querySelector(`.card[data-id="${CSS.escape(activeCardId)}"] .title`)?.focus();
  activeCardId = null;
  modalDraft = null;
  modalBase = null;
  modalRevision++;
}

async function saveModal() {
  if (!modalDraft || !activeCardId || modalSave.disabled) return;
  const revision = modalRevision;
  const id = activeCardId;
  const base = modalBase;
  const fields = {
    title: modalTitle.value.trim() || "Untitled",
    notes: modalNotes.value.trim(),
    project: modalDraft.project || "",
    priority: modalDraft.priority,
    column: modalColumn.value,
  };
  const patch = Object.fromEntries(Object.entries(fields).filter(([key, value]) => value !== base[key]));
  if (!Object.keys(patch).length) {
    closeModal();
    return;
  }
  modalSave.disabled = true;
  try {
    try {
      await updateCard(id, patch, true, modalTag);
    } catch (err) {
      if (err.status !== 409) throw err;
      const { body, etag } = await api("/api/board");
      if (revision !== modalRevision) return;
      const latest = body.cards.find((card) => card.id === id);
      if (!latest) throw new Error("This card was deleted. Your draft is still open.");
      const conflicts = Object.keys(patch).filter((key) => latest[key] !== base[key] && latest[key] !== patch[key]);
      if (conflicts.length && !window.confirm(
        `Another editor changed: ${conflicts.join(", ")}. Apply your changes anyway?`
      )) return;
      await updateCard(id, patch, true, etag);
    }
    if (revision === modalRevision) closeModal();
  } catch (err) {
    showToast(err.message);
  } finally {
    modalSave.disabled = false;
  }
}

modalColumn.addEventListener("change", () => { modalRevision++; });
modalTitle.addEventListener("input", () => { modalRevision++; });
modalNotes.addEventListener("input", () => { modalRevision++; });
modalClose.addEventListener("click", closeModal);
modalCancel.addEventListener("click", closeModal);
modalSave.addEventListener("click", saveModal);
modalDelete.addEventListener("click", async () => {
  if (!activeCardId || modalDelete.disabled) return;
  const id = activeCardId;
  const removed = modalBase;
  const revision = modalRevision;
  modalDelete.disabled = true;
  try {
    await api(`/api/cards/${encodeURIComponent(id)}`, {
      method: "DELETE",
      headers: { "If-Match": modalTag },
    });
    if (activeCardId === id) closeModal();
    board.cards = board.cards.filter((card) => card.id !== id);
    render();
    showUndo(removed);
  } catch (err) {
    if (err.status === 409 || err.status === 404) {
      if (revision === modalRevision) closeModal();
      scheduleRefresh();
    }
    showToast(err.message);
  } finally {
    modalDelete.disabled = false;
  }
});
modalOverlay.addEventListener("mousedown", (e) => {
  if (e.target === modalOverlay) closeModal();
});
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape") {
    if (dragState) { cancelDrag(); return; }
    if (!modalOverlay.hidden) closeModal();
    if (!bgOverlay.hidden) closeBgPanel();
  }
});

// ── Background panel ──────────────────────────────────────────

const bgOverlay   = document.getElementById("bg-overlay");
const bgBody      = document.getElementById("bg-body");
const bgClose     = document.getElementById("bg-close");
const bgCancel    = document.getElementById("bg-cancel");
const bgApply     = document.getElementById("bg-apply");
const bgFileInput = document.getElementById("bg-file-input");
const bgToggleBtn = document.getElementById("bg-toggle");

function applyBg(settings) {
  const { type, value, fit, scrim } = settings.background || {};
  const layer = document.getElementById("bg-layer");
  if (!layer) return;

  // always restore saved scrim
  const scrimVal = typeof scrim === "number" ? scrim : 30;
  layer.style.setProperty("--bg-scrim", `rgba(12,24,36,${scrimVal / 100})`);

  if (type === "none" || !value) {
    layer.dataset.on = "0";
    layer.style.background = "";
    return;
  }

  let css = "";
  if (type === "upload") css = `url("${cssUrl(mountedPath(value, document.baseURI))}")`;
  else if (type === "url") css = `url("${cssUrl(value)}")`;
  else if (type === "preset") {
    const preset = BG_PRESETS.find((p) => p.id === value);
    if (preset) css = preset.css;
  }

  if (css) {
    layer.style.background = css;
    layer.style.backgroundSize = type === "preset" ? "cover" : (fit === "contain" ? "contain" : fit === "center" ? "auto" : "cover");
    layer.style.backgroundPosition = "center";
    layer.dataset.on = "1";
  }
}

function renderBgPanel() {
  bgBody.replaceChildren();

  // mode buttons
  const modes = [
    { id: "none",   label: "None",   icon: '<path d="M5 5 15 15M15 5 5 15" /><circle cx="10" cy="10" r="7.5"/>' },
    { id: "preset", label: "Preset", icon: '<rect x="3" y="4" width="14" height="12" rx="2"/><circle cx="7.5" cy="8.5" r="1.5"/><path d="m4 14 4-3.5 4 3 3-2.5 3 2.5"/>' },
    { id: "url",    label: "URL",    icon: '<path d="M8 12a3 3 0 0 0 4.2 0l2.3-2.3a3 3 0 0 0-4.2-4.2L11 6"/><path d="M12 8a3 3 0 0 0-4.2 0L5.5 10.3a3 3 0 0 0 4.2 4.2L11 13"/>' },
    { id: "upload", label: "Upload", icon: '<path d="M10 13V4M6.5 7.5 10 4l3.5 3.5"/><path d="M4 13v2.5a1 1 0 0 0 1 1h10a1 1 0 0 0 1-1V13"/>' },
  ];

  const modesDiv = document.createElement("div");
  modesDiv.className = "bg-modes";

  for (const m of modes) {
    if (demoBoard && m.id === "url") continue;
    const btn = document.createElement("button");
    btn.className = "bg-mode";
    btn.type = "button";
    btn.dataset.on = bgDraft.mode === m.id ? "1" : "0";
    btn.innerHTML = `<svg viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round">${m.icon}</svg>${m.label}`;
    btn.addEventListener("click", () => {
      if (bgDraft.mode !== m.id) {
        _bgFileToken++;
        bgDraft.value = "";
        bgDraft.uploadDataUrl = "";
      }
      bgRevision++;
      bgDraft.mode = m.id;
      renderBgPanel();
    });
    modesDiv.appendChild(btn);
  }
  bgBody.appendChild(modesDiv);

  // mode-specific content
  if (bgDraft.mode === "preset") {
    const field = document.createElement("div");
    field.className = "field";
    const lbl = document.createElement("label");
    lbl.textContent = "Choose a preset";
    const grid = document.createElement("div");
    grid.className = "bg-presets";
    for (const p of BG_PRESETS) {
      const btn = document.createElement("button");
      btn.className = "bg-preset";
      btn.type = "button";
      btn.title = p.label;
      btn.dataset.on = bgDraft.value === p.id ? "1" : "0";
      btn.style.background = p.css;
      btn.addEventListener("click", () => {
        bgRevision++;
        bgDraft.value = p.id;
        grid.querySelectorAll(".bg-preset").forEach((b) => {
          b.dataset.on = b === btn ? "1" : "0";
        });
      });
      grid.appendChild(btn);
    }
    field.append(lbl, grid);
    bgBody.appendChild(field);
  }

  if (bgDraft.mode === "url") {
    const field = document.createElement("div");
    field.className = "field";
    const lbl = document.createElement("label");
    lbl.textContent = "Image URL";
    const inp = document.createElement("input");
    inp.type = "text";
    inp.value = bgDraft.value || "";
    inp.placeholder = "https://…/photo.jpg";
    inp.addEventListener("input", () => { bgRevision++; bgDraft.value = inp.value; });
    field.append(lbl, inp);
    bgBody.appendChild(field);
  }

  if (bgDraft.mode === "upload") {
    const field = document.createElement("div");
    field.className = "field";
    const lbl = document.createElement("label");
    lbl.textContent = "Uploaded image";
    const dz = document.createElement("div");
    dz.className = "drop-upload";
    if (bgDraft.uploadDataUrl) {
      const img = document.createElement("img");
      img.src = bgDraft.uploadDataUrl;
      img.style.cssText = "max-width:100%;max-height:130px;border-radius:8px";
      dz.appendChild(img);
    } else {
      dz.innerHTML = `<svg style="width:22px;height:22px;display:block;margin:0 auto 8px" viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="M10 13V4M6.5 7.5 10 4l3.5 3.5"/><path d="M4 13v2.5a1 1 0 0 0 1 1h10a1 1 0 0 0 1-1V13"/></svg>Drop an image or click to browse`;
    }
    dz.addEventListener("click", () => bgFileInput.click());
    dz.addEventListener("dragover", (e) => { e.preventDefault(); dz.classList.add("over"); });
    dz.addEventListener("dragleave", () => dz.classList.remove("over"));
    dz.addEventListener("drop", (e) => { e.preventDefault(); dz.classList.remove("over"); handleBgFile(e.dataTransfer.files[0]); });
    field.append(lbl, dz);
    bgBody.appendChild(field);
  }

  // scrim slider
  if (bgDraft.mode !== "none") {
    const field = document.createElement("div");
    field.className = "field";
    const lbl = document.createElement("label");
    lbl.textContent = `Darken for legibility — ${bgDraft.scrim}%`;
    const row = document.createElement("div");
    row.className = "scrim-row";
    const slider = document.createElement("input");
    slider.type = "range";
    slider.min = "0"; slider.max = "80"; slider.value = String(bgDraft.scrim);
    slider.addEventListener("input", () => {
      bgRevision++;
      bgDraft.scrim = Number(slider.value);
      lbl.textContent = `Darken for legibility — ${bgDraft.scrim}%`;
      document.getElementById("bg-layer").style.setProperty("--bg-scrim", `rgba(12,24,36,${bgDraft.scrim / 100})`);
    });
    row.appendChild(slider);
    field.append(lbl, row);
    bgBody.appendChild(field);
  }
}

let _bgFileToken = 0;
function handleBgFile(file) {
  if (!file || !file.type.startsWith("image/")) return;
  bgRevision++;
  const token = ++_bgFileToken;
  const reader = new FileReader();
  reader.onload = (ev) => {
    if (token !== _bgFileToken) return; // stale — newer selection in progress
    bgDraft.uploadDataUrl = ev.target.result;
    renderBgPanel();
  };
  reader.readAsDataURL(file);
}

bgFileInput.addEventListener("change", (e) => handleBgFile(e.target.files[0]));

function openBgPanel() {
  bgRevision++;
  _bgFileToken++;
  const bg = board.settings?.background || { type: "none", value: "", fit: "cover" };
  const mode = bg.type === "image" ? "upload" : bg.type;
  bgDraft = {
    mode,
    value:         bg.value || "",
    scrim:         typeof bg.scrim === "number" ? bg.scrim : 30,
    uploadDataUrl: "",
  };
  renderBgPanel();
  bgOverlay.hidden = false;
}

function closeBgPanel() {
  bgRevision++;
  _bgFileToken++;
  bgOverlay.hidden = true;
  clearTrelloPreview();
}

function dataUrlToBlob(dataUrl) {
  const [header, b64] = dataUrl.split(",");
  const mime = (header.match(/:(.*?);/) || [])[1] || "application/octet-stream";
  const binary = atob(b64);
  const buf = new Uint8Array(binary.length);
  for (let i = 0; i < binary.length; i++) buf[i] = binary.charCodeAt(i);
  return new Blob([buf], { type: mime });
}

async function applyBgPanel() {
  const revision = bgRevision;
  const { scrim } = bgDraft;
  let type  = bgDraft.mode;
  let value = bgDraft.value || "";
  let fit   = "cover";

  if (type === "upload" && bgDraft.uploadDataUrl) {
    try {
      const blob = dataUrlToBlob(bgDraft.uploadDataUrl);
      if (!blob.type.startsWith("image/")) throw new Error("Not an image");
      const ext  = blob.type === "image/png" ? ".png" : blob.type === "image/gif" ? ".gif" : ".jpg";
      const fd = new FormData();
      fd.append("file", blob, "background" + ext);
      const res = await fetch(mountedPath("/api/upload", document.baseURI), { method: "POST", body: fd });
      if (!res.ok) {
        const body = await res.json().catch(() => ({}));
        throw new Error(body.error || "Server rejected upload");
      }
      const { path } = await res.json();
      if (revision !== bgRevision) return;
      type = "upload"; value = path;
    } catch (err) {
      console.error(err);
      showToast("Upload failed: " + err.message);
      return;
    }
  }

  if (type === "upload" && !value) {
    showToast("Choose an image first");
    return;
  }
  if (type === "none") value = "";

  try {
    const settings = await api("/api/board/settings", {
      method: "PATCH",
      body: JSON.stringify({ background: { type, value, fit, scrim } }),
    });
    board.settings = { background: settings.background };
    applyBg(board.settings);
    if (revision === bgRevision) closeBgPanel();
  } catch (err) {
    showToast(err.message);
  }
}

bgToggleBtn.addEventListener("click", openBgPanel);
bgClose.addEventListener("click", closeBgPanel);
bgCancel.addEventListener("click", closeBgPanel);
bgApply.addEventListener("click", applyBgPanel);
bgOverlay.addEventListener("mousedown", (e) => {
  if (e.target === bgOverlay) closeBgPanel();
});

const importButton = document.getElementById("board-import");
const importFile = document.getElementById("board-import-file");
const trelloPreview = document.getElementById("trello-preview");
const trelloSummary = document.getElementById("trello-summary");
const trelloApply = document.getElementById("trello-apply");
const trelloMap = document.getElementById("trello-map");
const trelloColumns = ["backlog", "todo", "doing", "review", "done"];
const trelloMergePath = "/api/board/import?mode=merge";
let trelloDraft = null;

function clearTrelloPreview() {
  trelloDraft = null;
  trelloPreview.hidden = true;
  trelloMap.replaceChildren();
}

// Per-list column choice; unmapped lists land in Backlog. Re-runs the dry run on change.
async function previewTrello(source, query, revision) {
  const { body, etag } = await api(trelloMergePath + "&dry-run=1" + query, {
    method: "POST", body: source, readTag: true,
  });
  if (revision !== bgRevision) return;
  trelloSummary.textContent = `${body.added} to add · ${body.skipped} skipped · ${body.truncated} shortened`;
  trelloDraft = { source, etag, query };
  trelloApply.disabled = body.added === 0;
  trelloPreview.hidden = false;
}

function buildTrelloMap(source, lists, revision) {
  const choices = new Map();
  trelloMap.replaceChildren(...lists.map((name) => {
    const label = document.createElement("label");
    label.textContent = name + " → ";
    const select = document.createElement("select");
    for (const id of trelloColumns) select.add(new Option(id, id));
    select.addEventListener("change", async () => {
      choices.set(name, select.value);
      const query = [...choices].map(([n, c]) => "&map=" + encodeURIComponent(`${n}=${c}`)).join("");
      try { await previewTrello(source, query, revision); } catch (err) { showToast(err.message); }
    });
    label.append(select);
    return label;
  }));
}

importButton.addEventListener("click", () => importFile.click());
importFile.addEventListener("change", async () => {
  const [file] = importFile.files;
  importFile.value = "";
  if (!file) return;

  const revision = bgRevision;
  const observedTag = boardTag;
  clearTrelloPreview();
  importButton.disabled = true;
  try {
    const limit = demoBoard ? 1 : 16;
    if (file.size > limit * 1024 * 1024) throw new Error(`Import exceeds ${limit} MiB`);
    const source = await file.text();
    const parsed = JSON.parse(source);
    if (revision !== bgRevision) return;
    if (Array.isArray(parsed?.lists)) {
      await previewTrello(source, "", revision);
      buildTrelloMap(source, parsed.lists.filter((l) => l && !l.closed && typeof l.name === "string").map((l) => l.name), revision);
      return;
    }
    if (!window.confirm("Replace this board with the selected backup?")) return;
    const { body, etag } = await api("/api/board/import", {
      method: "POST", headers: { "If-Match": observedTag }, body: source, readTag: true,
    });
    board = body;
    boardTag = etag;
    applyBg(board.settings);
    render();
    if (revision === bgRevision) closeBgPanel();
    scheduleRefresh();
    showToast("Board imported");
  } catch (err) {
    showToast(err.message);
  } finally {
    importButton.disabled = false;
  }
});

trelloApply.addEventListener("click", async () => {
  if (!trelloDraft) return;
  const { source, etag, query } = trelloDraft;
  const revision = bgRevision;
  trelloApply.disabled = true;
  importButton.disabled = true;
  try {
    const { body } = await api(trelloMergePath + query, {
      method: "POST", headers: { "If-Match": etag }, body: source, readTag: true,
    });
    if (revision === bgRevision) closeBgPanel();
    scheduleRefresh();
    showToast(`Trello import added ${body.added} cards`);
  } catch (err) {
    if (revision === bgRevision && err.status === 409) clearTrelloPreview();
    showToast(err.message);
  } finally {
    importButton.disabled = false;
    if (trelloDraft) trelloApply.disabled = false;
  }
});

// ── Quick-add ─────────────────────────────────────────────────

const cardForm   = document.getElementById("card-form");
const quickAddEl = document.getElementById("quick-add");
const qaPreview  = document.getElementById("qa-preview");

function renderQaPreview(raw) {
  if (!raw.trim()) { qaPreview.classList.add("hidden"); return; }
  const { title, project, priority, notes } = parseQuickAdd(raw);
  if (!title) { qaPreview.classList.add("hidden"); return; }

  const pri     = PRIORITIES[priority] || PRIORITIES[3];
  const pColor  = project ? projectColor(project) : "#7c8a99";

  qaPreview.replaceChildren();

  const lead = document.createElement("span");
  lead.className = "lead";
  lead.textContent = "Adds";

  const ttl = document.createElement("span");
  ttl.className = "ttl";
  ttl.textContent = title;

  const grow = document.createElement("span");
  grow.className = "grow";

  const projChip = document.createElement("span");
  projChip.className = "proj-chip";
  projChip.style.setProperty("--proj-color", pColor);
  projChip.innerHTML = `<i class="pj"></i>${esc(project || "(default)")}`;

  const priChip = document.createElement("span");
  priChip.className = "pri";
  priChip.style.setProperty("--pri-color", pri.color);
  priChip.innerHTML = `<i class="pdot"></i>${pri.short}`;

  const to = document.createElement("span");
  to.className = "to";
  to.textContent = "→ Backlog";

  qaPreview.append(lead, ttl, grow, projChip, priChip, to);
  qaPreview.classList.remove("hidden");
}

let quickAddRevision = 0;
quickAddEl.addEventListener("input", () => {
  quickAddRevision++;
  renderQaPreview(quickAddEl.value);
});

cardForm.addEventListener("submit", async (e) => {
  e.preventDefault();
  const revision = quickAddRevision;
  const raw = quickAddEl.value.trim();
  if (!raw) return;
  const { title, project, priority, notes } = parseQuickAdd(raw);
  if (!title) return;

  const firstCol = board.columns[0];
  try {
    const card = await api("/api/cards", {
      method: "POST",
      body: JSON.stringify({
        title,
        notes: notes || "",
        project: project || "",
        priority,
        column: firstCol?.id || "backlog",
      }),
    });
    board.cards.push(card);
    if (revision === quickAddRevision) {
      quickAddRevision++;
      quickAddEl.value = "";
      qaPreview.classList.add("hidden");
    }
    render();
    showToast("Added to " + (firstCol?.title || "Backlog"));
  } catch (err) {
    console.error("Failed to add card:", err);
  }
});

// ── Filters ───────────────────────────────────────────────────

searchInput.addEventListener("input", () => {
  searchQuery = searchInput.value;
  render();
});

clearBtn.addEventListener("click", () => {
  searchQuery = "";
  projFilter.clear();
  priFilter.clear();
  searchInput.value = "";
  render();
});

// ── Theme toggle ──────────────────────────────────────────────

const themeBtn = document.getElementById("theme-toggle");
const savedTheme = localStorage.getItem("theme");
document.documentElement.dataset.theme = savedTheme === "light" || savedTheme === "dark"
  ? savedTheme : matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
themeBtn.addEventListener("click", () => {
  const html = document.documentElement;
  html.dataset.theme = html.dataset.theme === "dark" ? "light" : "dark";
  localStorage.setItem("theme", html.dataset.theme);
});

// ── Keyboard shortcuts ────────────────────────────────────────

document.addEventListener("keydown", (e) => {
  if (e.target.closest("input, textarea, select")) return;
  if (e.key === "/") { e.preventDefault(); searchInput.focus(); }
  if (e.key === "n") quickAddEl.focus();
});

// ── Utilities ─────────────────────────────────────────────────

function esc(str) {
  return String(str)
    .replace(/&/g, "&amp;").replace(/</g, "&lt;")
    .replace(/>/g, "&gt;").replace(/"/g, "&quot;");
}

function cssUrl(str) {
  return String(str)
    .replace(/[\0-\x1F\x7F]/g, "")
    .replace(/\\/g, "\\\\")
    .replace(/"/g, '\\"');
}

// ── Boot ──────────────────────────────────────────────────────

let refreshTimer;
function scheduleRefresh(delay = 0) {
  if (refreshTimer) return;
  refreshTimer = setTimeout(() => {
    refreshTimer = null;
    refreshBoard().catch(() => scheduleRefresh(3000));
  }, delay);
}

async function refreshBoard() {
  const generation = writeGeneration;
  const previousTag = boardTag;
  if (pendingWrites || dragState || !bgOverlay.hidden) {
    scheduleRefresh(250);
    return;
  }
  const snapshot = await api("/api/board");
  if (generation !== writeGeneration || previousTag !== boardTag || dragState || !bgOverlay.hidden) {
    scheduleRefresh(250);
    return;
  }
  if (snapshot.etag === boardTag && !forceRefresh) return;
  forceRefresh = false;
  const firstSnapshot = boardTag === null;
  board = snapshot.body;
  boardTag = snapshot.etag;
  if (firstSnapshot) connectEvents();
  demoBoard = snapshot.demo;
  applyBg(board.settings);
  const focusedCard = document.activeElement?.closest(".card");
  render();
  if (focusedCard) boardEl.querySelector(`.card[data-id="${CSS.escape(focusedCard.dataset.id)}"] .title`)?.focus();
}

let eventsDelay = 3000;

function connectEvents() {
  const events = new EventSource(mountedPath(`/api/events?${boardTag.slice(1, -1)}`, document.baseURI));
  let opened = false;
  events.onopen = () => {
    opened = true;
    eventsDelay = 3000;
  };
  events.onmessage = ({ data }) => {
    if (`"${data}"` !== boardTag) scheduleRefresh();
  };
  events.onerror = () => {
    if (events.readyState === EventSource.CLOSED) {
      // Never opened = busy (503) or unreachable: back off and skip the full-board refetch.
      if (opened) scheduleRefresh();
      setTimeout(connectEvents, eventsDelay);
      eventsDelay = Math.min(eventsDelay * 2, 60000);
    }
  };
}

refreshBoard().catch((err) => {
  const p = document.createElement("p");
  p.style.cssText = "color:var(--p1);padding:20px";
  p.textContent = err.message;
  document.getElementById("board").appendChild(p);
});
