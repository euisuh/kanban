export function mountedPath(path, base) {
  return new URL(path.replace(/^\/+/, ""), base).href;
}

export function flowSummary(board, now = Date.now() / 1000) {
  const day = 86400;
  const activeStages = board.columns.filter(({ id }) => ["todo", "doing", "review"].includes(id));
  const stageCounts = activeStages.map(({ id, title }) => ({
    title,
    count: board.cards.filter((card) => card.column === id).length,
  }));
  const active = stageCounts.reduce((total, { count }) => total + count, 0);
  const busiest = Math.max(0, ...stageCounts.map(({ count }) => count));
  const crowded = stageCounts.filter(({ count }) => count === busiest).map(({ title }) => title);
  const completed = board.cards.filter(({ completedAt, column }) =>
    column === "done" && completedAt > now - 28 * day && completedAt <= now
  ).length;
  const baseline = `${active} active · ${completed} completed in the past 28 days.`;
  if (!active) return baseline;
  const workload = ` Most active cards in ${crowded.join(", ")} (${busiest}${crowded.length > 1 ? " each" : ""}).`;
  const forecast = completed >= 3
    ? ` About ${Math.ceil(active * 28 / completed)} days to clear active work at this pace, assuming no new work.`
    : " At least 3 recorded completions are needed for an estimate.";
  return baseline + workload + forecast;
}
