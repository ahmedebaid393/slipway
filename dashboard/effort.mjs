// effort.mjs: per-ticket effort, i.e. how many agents worked on it, what it cost, and how long it really took.
//
// Cost:
//   - Headless runs (implementer, /code-review, /security-review) record their exact `total_cost_usd`,
//     which already includes any subagents they spawned. That figure is used as is.
//   - The coordinator session and its in-session subagents (slipway-reviewer, slipway-verifier, Explore, …) only
//     record tokens. They are priced with rates learnt from the recorded runs, never with a hard-coded
//     price list. Anthropic prices every model with the same ratios (checked against recorded runs):
//     output = 5×, cache read = 0.05×, cache write = 1.25× the input rate. Only the input rate
//     differs by model, so one recorded run of a model is enough to price it. Tokens of a model with no
//     recorded run stay unpriced and are reported as such.
//
// Time:
//   - The ticket window runs from its first log.md line to the later of its last log.md line and the last
//     event of any non-coordinator agent. Coordinator activity outside the window (other work in the same
//     session) is left out.
//   - Active time merges the activity of every agent and the log lines into one timeline and adds up the
//     gaps between consecutive moments. A gap longer than IDLE_GAP_MS counts as idle: nobody (no agent,
//     no human reply) did anything, e.g. the laptop was left open or a question waited unanswered.
export const IDLE_GAP_MS = 10 * 60e3;
const RATIO = { input: 1, output: 5, cacheRead: 0.05, cacheWrite: 1.25 };

const weighted = (u) => Object.entries(RATIO).reduce((s, [k, r]) => s + (u[k] || 0) * r, 0);

// $ per weighted token, per model, learnt from every recorded run (median over runs).
export function learnRates(resultJsons) {
  const seen = new Map();
  for (const j of resultJsons) {
    for (const [model, u] of Object.entries(j?.modelUsage || {})) {
      const w = weighted({ input: u.inputTokens, output: u.outputTokens, cacheRead: u.cacheReadInputTokens, cacheWrite: u.cacheCreationInputTokens });
      if (w > 0 && u.costUSD > 0) seen.set(model, [...(seen.get(model) || []), u.costUSD / w]);
    }
  }
  const rates = {};
  for (const [model, list] of seen) rates[model] = list.sort((a, b) => a - b)[Math.floor(list.length / 2)];
  return rates;
}

function activeMs(times) {
  let total = 0;
  for (let i = 1; i < times.length; i++) {
    const gap = times[i] - times[i - 1];
    if (gap <= IDLE_GAP_MS) total += gap;
  }
  return total;
}

// agents: [{ kind, result, t (transcript), coversSubagents }] · logTimes: ms of log.md lines · rates from learnRates.
export function ticketEffort(agents, logTimes, rates) {
  const workers = agents.filter((a) => a.kind !== 'coordinator');
  const lastWorker = Math.max(0, ...workers.map((a) => a.t?.activity.at(-1) || 0));
  const start = logTimes.length ? Math.min(...logTimes) : Math.min(...agents.map((a) => a.t?.activity[0] || Infinity));
  const end = Math.max(logTimes.length ? Math.max(...logTimes) : 0, lastWorker);
  const inWindow = (ms) => ms >= start && ms <= end;

  let exact = 0; let estimated = 0; const unpriced = {};
  const perAgent = agents.map(() => 0); // spend per agent, in input order (0 when covered by its parent)
  agents.forEach((a, i) => {
    if (a.result?.cost != null) { exact += a.result.cost; perAgent[i] = a.result.cost; return; }
    if (a.coveredByParent) return; // its tokens are inside the parent's exact cost
    for (const u of a.t?.usage || []) {
      if (a.kind === 'coordinator' && !inWindow(u.ms)) continue;
      if (rates[u.model] != null) { const c = weighted(u) * rates[u.model]; estimated += c; perAgent[i] += c; }
      else unpriced[u.model] = (unpriced[u.model] || 0) + u.input + u.output + u.cacheRead + u.cacheWrite;
    }
  });

  const times = [...logTimes];
  for (const a of agents) for (const ms of a.t?.activity || []) if (inWindow(ms)) times.push(ms);
  times.sort((x, y) => x - y);

  const count = (k) => agents.filter((a) => a.kind === k).length;
  return {
    agents: { total: agents.length, coordinator: count('coordinator'), headless: count('headless'), subagents: count('subagent') },
    cost: { total: exact + estimated, exact, estimated, unpriced, perAgent },
    time: {
      startedAt: Number.isFinite(start) ? new Date(start).toISOString() : null,
      endedAt: end ? new Date(end).toISOString() : null,
      spanMs: Number.isFinite(start) && end ? end - start : 0,
      activeMs: activeMs(times),
      idleGapMs: IDLE_GAP_MS,
    },
  };
}
