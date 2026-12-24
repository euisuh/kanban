export function mountedPath(path, base) {
  return new URL(path.replace(/^\/+/, ""), base).href;
}

const DAY = 86400;
const LOOKBACK = 28;
const HORIZON = 90;
const TRIALS = 500;
const ACTIVE_STAGES = ["todo", "doing", "review"];

function deliveryDays(throughput, active, random) {
  if (throughput.reduce((sum, count) => sum + count, 0) < 3) return null;

  const outcomes = [];
  for (let trial = 0; trial < TRIALS; trial++) {
    let remaining = active;
    let days = 0;
    while (days < HORIZON && remaining > 0) {
      remaining -= throughput[Math.floor(random() * throughput.length)];
      days++;
    }
    outcomes.push(remaining > 0 ? Infinity : days);
  }
  outcomes.sort((a, b) => a - b);
  return outcomes[Math.ceil(TRIALS * 0.85) - 1];
}

// Small seeded PRNG so the forecast only changes when the board does.
export function mulberry32(seed) {
  let a = seed >>> 0;
  return () => {
    a = (a + 0x6d2b79f5) >>> 0;
    let t = Math.imul(a ^ (a >>> 15), a | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

export function deliveryForecast(board, now = Date.now() / 1000, random = Math.random) {
  const active = board.cards.filter(({ column }) => ACTIVE_STAGES.includes(column)).length;
  if (!active) return "";

  const daily = Array(LOOKBACK + 56).fill(0);
  for (const { column, completedAt } of board.cards) {
    if (column !== "done" || !Number.isFinite(completedAt) || completedAt > now || completedAt <= 0) continue;
    const age = Math.floor((now - completedAt) / DAY);
    if (age < daily.length) daily[age]++;
  }
  const days = deliveryDays(daily.slice(0, LOOKBACK), active, random);
  if (days === null) return "";

  let met = 0;
  let evaluated = 0;
  for (let age = 7; age <= 56; age += 7) {
    const checkpoint = now - age * DAY;
    const historicalWip = board.cards.filter(({ column, createdAt, completedAt }) =>
      (ACTIVE_STAGES.includes(column) || (column === "done" && Number.isFinite(completedAt))) &&
      Number.isFinite(createdAt) && createdAt <= checkpoint &&
      (!Number.isFinite(completedAt) || completedAt > checkpoint)
    ).length;
    if (!historicalWip) continue;
    const predicted = deliveryDays(daily.slice(age, age + LOOKBACK), historicalWip, random);
    if (predicted === null || predicted > age) continue;
    evaluated++;
    const deadline = checkpoint + predicted * DAY;
    // Only work that already existed at the checkpoint counts toward the forecast workload.
    const actual = board.cards.filter(({ column, createdAt, completedAt }) =>
      column === "done" && createdAt <= checkpoint && completedAt > checkpoint && completedAt <= deadline
    ).length;
    if (actual >= historicalWip) met++;
  }
  const estimate = Number.isFinite(days)
    ? `85% of simulations clear active work within ${days} ${days === 1 ? "day" : "days"}.`
    : "Fewer than 85% of trials finished within 90 days.";
  const backtest = evaluated ? `${met}/${evaluated} deadlines met in the historical backtest.`
    : "The historical backtest found no eligible past deadlines.";
  return `${estimate} ${backtest}`;
}

export function flowSummary(board, now = Date.now() / 1000) {
  const activeStages = board.columns.filter(({ id }) => ACTIVE_STAGES.includes(id));
  const stageCounts = activeStages.map(({ id, title }) => ({
    title,
    count: board.cards.filter((card) => card.column === id).length,
  }));
  const active = stageCounts.reduce((total, { count }) => total + count, 0);
  const busiest = Math.max(0, ...stageCounts.map(({ count }) => count));
  const crowded = stageCounts.filter(({ count }) => count === busiest).map(({ title }) => title);
  const completed = board.cards.filter(({ completedAt, column }) =>
    column === "done" && completedAt > now - LOOKBACK * DAY && completedAt <= now
  ).length;
  const baseline = `${active} active · ${completed} completed in the past 28 days.`;
  if (!active) return baseline;
  const workload = ` Most active cards in ${crowded.join(", ")} (${busiest}${crowded.length > 1 ? " each" : ""}).`;
  const forecast = completed < 3 ? " At least 3 recorded completions are needed for an estimate." : "";
  return baseline + workload + forecast;
}

// Quick-add parser; tests/quick_add_cases.json is shared with the Python parser in app/cli.py.
export function parseQuickAdd(raw) {
  let text = raw;
  let notes = "";
  let project = "";
  let priority = 3;

  const pipeIdx = text.indexOf("|");
  if (pipeIdx !== -1) {
    notes = text.slice(pipeIdx + 1).trim();
    text  = text.slice(0, pipeIdx).trim();
  }

  text = text.replace(/(?<!\S)@(\S+)/g, (_, w) => { project = w.trim(); return ""; }).trim();
  text = text.replace(/\bp([1-4])\b/gi, (_, n) => { priority = parseInt(n, 10); return ""; }).trim();
  text = text.replace(/\s{2,}/g, " ").trim();

  return { title: text, notes, project, priority };
}
