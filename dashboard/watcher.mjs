// The PR watch, run by slipway-ui instead of a Claude Code session's cron.
// - A ticket is watched when its state.json says state.watch.cron === "slipway-ui". Only the slipway-watch skill writes that
//   (`/slipway <KEY> watch` in slipway-ui mode); "Watch the PRs" in slipway-ui just starts that run.
// - Every TICK_MS per watched ticket, slipway-ui itself runs the deterministic part of a tick: pr-snapshot.sh (read-only
//   `gh` calls, no model) for each repo. Only when it reports events (a failing check, a conflict, new threads, a
//   review decision) does it start `/slipway <KEY> watch-tick` through the conductor, so the guard, the lock and the
//   per-ticket stop apply and an agent is paid for only when there is something to do.
// - The stop conditions are code, not a model's judgement: the 7-day limit, a blocked ticket, a merged or closed main
//   PR. A ticket that is stopped, already running, or behind the emergency brake (~/.slipway/STOP) is skipped; a tick
//   refused for the runs limit is retried on the next pass.
// - Tick times are saved in ~/.slipway/<KEY>/watch-ticks.json, so a restart of slipway-ui doesn't fire a tick at once.
import fs from 'node:fs';
import path from 'node:path';
import { execFile } from 'node:child_process';
import { SCRIPTS } from './state.mjs';

export const TICK_MS = 10 * 60e3;
export const MAX_WATCH_MS = 7 * 24 * 3600e3;
export const NO_CHANGE_LOG_MS = 3600e3;
const mem = new Map(); // key -> { at, error?, loggedAt? } (a copy of watch-ticks.json)

const tickFile = (key) => path.join(process.env.HOME, '.slipway', key, 'watch-ticks.json');
function load(key) {
  if (!mem.has(key)) { try { mem.set(key, JSON.parse(fs.readFileSync(tickFile(key), 'utf8'))); } catch { mem.set(key, {}); } }
  return mem.get(key);
}
function save(key, patch) {
  const v = { ...load(key), ...patch };
  mem.set(key, v);
  try { fs.mkdirSync(path.dirname(tickFile(key)), { recursive: true }); fs.writeFileSync(tickFile(key), `${JSON.stringify(v)}\n`); } catch { /* best effort */ }
}

const isSandbox = (t) => t?.sandbox || /^SBX-/.test(String(t?.key));
export const slipwayUiWatch = (t) => t?.watch?.cron === 'slipway-ui' && !isSandbox(t);
export const watched = (t) => slipwayUiWatch(t) && t.stage === 'in-review';
const idle = (t) => !t.control?.stopped && t.control?.run?.status !== 'running';

// Which tickets get a tick now.
export function due(tickets, { now = Date.now(), stopAll = false } = {}) {
  if (stopAll) return [];
  return tickets.filter((t) => watched(t) && !t.blocked && idle(t) && now - (load(t.key).at ?? 0) >= TICK_MS).map((t) => t.key);
}

// The read-only part of a tick: pr-snapshot.sh for one repo, without saving the baseline (the agent run saves it).
export const defaultSnapshot = (key, repo) => new Promise((resolve, reject) => {
  execFile('bash', [path.join(SCRIPTS, 'pr-snapshot.sh'), repo, key, '--no-save'], { timeout: 120e3, maxBuffer: 4 << 20, env: process.env }, (err, out, errOut) => {
    if (err) return reject(new Error(String(errOut || err.message).trim().slice(0, 200) || 'pr-snapshot failed'));
    try { resolve(JSON.parse(out)); } catch { reject(new Error('pr-snapshot printed no JSON')); }
  });
});

// One pass. deps: startRun(key) starts `/slipway <key> watch-tick` or throws; snapshot(key, repo) -> {events};
// stopWatch(key, reason); mainClosed(key, state); log(key, text). Returns the keys a run was started for.
export async function pass(tickets, deps, opts = {}) {
  const now = opts.now ?? Date.now();
  const snapshot = deps.snapshot || defaultSnapshot;
  const started = [];
  if (opts.stopAll) return started;
  const ended = new Set();
  for (const t of tickets.filter((x) => slipwayUiWatch(x) && idle(x))) {
    const age = now - Date.parse(t.watch.started || '');
    if (Number.isFinite(age) && age > MAX_WATCH_MS) { deps.stopWatch(t.key, 'the 7-day limit'); ended.add(t.key); continue; }
    if (t.blocked) { deps.stopWatch(t.key, 'the ticket is blocked'); ended.add(t.key); continue; }
  }
  for (const key of due(tickets, { ...opts, now }).filter((k) => !ended.has(k))) {
    const t = tickets.find((x) => x.key === key);
    const events = [];
    try {
      for (const repo of t.repos || []) events.push(...((await snapshot(key, repo)).events || []).map((e) => ({ ...e, repo })));
    } catch (e) {
      save(key, { at: now, error: String(e.message) });
      continue;
    }
    const closed = events.find((e) => e.type === 'main_closed');
    if (closed) { save(key, { at: now, error: null }); deps.mainClosed(key, closed.state); continue; }
    if (!events.length) {
      const l = load(key);
      save(key, { at: now, error: null, ...(now - (l.loggedAt ?? 0) >= NO_CHANGE_LOG_MS ? { loggedAt: now } : {}) });
      if (now - (l.loggedAt ?? 0) >= NO_CHANGE_LOG_MS) deps.log?.(key, 'watch: no change on the PRs (no agent run started)');
      continue;
    }
    try {
      deps.startRun(key);
      save(key, { at: now, error: null });
      started.push(key);
    } catch (e) {
      if (e.code === 429 || e.code === 409) { save(key, { at: now - TICK_MS + 60e3 }); continue; } // two runs going, or a terminal session holds the ticket: look again in a minute
      save(key, { at: now, error: String(e.message) });
    }
  }
  return started;
}

export function status(t, now = Date.now()) {
  if (!watched(t)) return null;
  const l = load(t.key);
  return { lastTickAt: l.at ? new Date(l.at).toISOString() : null, nextTickAt: new Date(Math.max(now, (l.at ?? 0) + TICK_MS)).toISOString(), error: l.error || null };
}

export function reset() { mem.clear(); } // tests: forget the in-memory copy (the files stay, like after a restart)
