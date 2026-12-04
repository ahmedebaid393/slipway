// collect.mjs: builds the dashboard's view of every /slipway ticket from local files. Read-only:
// ~/.slipway/<KEY>/{state.json,log.md,<role>-<repo>-<ts>.json}, ~/.slipway/guard.log, Claude Code transcripts,
// `ps`, `git log/status` (no optional locks) and `gh pr view` / review-threads.sh list (cached).
import fs from 'node:fs';
import * as runLock from './lock.mjs';
import path from 'node:path';
import crypto from 'node:crypto';
import { execFile } from 'node:child_process';
import { readTranscript } from './transcript.mjs';
import { learnRates, ticketEffort } from './effort.mjs';
import { ticketAttention, headline, LEVEL_ORDER } from './attention.mjs';
import { reviewSummary } from './docs.mjs';
import { KEY_RE, KEY_SRC, PROJECT } from './keys.mjs';
import { config } from './config.mjs';

const HOME = process.env.HOME;
const SLIPWAY = path.join(HOME, '.slipway');
const PROJECTS = path.join(HOME, '.claude/projects');
const SCRIPTS = path.join(path.dirname(new URL(import.meta.url).pathname), '../skills/slipway/scripts');
const RECENT_MS = 14 * 24 * 3600e3;
const LIVE_MS = 90e3;
const BUSY_MAX_MS = 15 * 60e3; // a turn with no transcript write for this long is not counted as working

const abs = (p) => (p?.startsWith('~/') ? path.join(HOME, p.slice(2)) : p);
const slug = (p) => p.replace(/[^A-Za-z0-9]/g, '-');
const readJson = (f) => { try { return JSON.parse(fs.readFileSync(f, 'utf8')); } catch { return null; } };
const ls = (d) => { try { return fs.readdirSync(d); } catch { return []; } };
const mtime = (f) => { try { return fs.statSync(f).mtimeMs; } catch { return 0; } };
const idOf = (p) => crypto.createHash('sha1').update(p).digest('hex').slice(0, 16);
const WAITING_MAX_MS = 24 * 3600e3;

// The ticket as intake recorded it in context.md ("- Summary: …", "- Key: PROJ-1, Story, priority High, …").
function ticketInfo(key) {
  let txt = '';
  try { txt = fs.readFileSync(path.join(SLIPWAY, key, 'context.md'), 'utf8').slice(0, 20000); } catch { return {}; }
  const line = (label) => txt.match(new RegExp(`^- ${label}:\\s*(.+)$`, 'm'))?.[1]?.trim();
  const keyLine = line('Key') || '';
  return {
    summary: line('Summary')?.replace(/\.$/, '') || null,
    issueType: keyLine.split(',')[1]?.trim() || null,
    priority: keyLine.match(/priority (\w+)/)?.[1] || null,
    parent: line('Parent')?.match(new RegExp(PROJECT + '-\\d+'))?.[0] || null,
  };
}

// When each stage started and ended, from log.md. A line's first word is its stage; "stage→x" marks the move
// to x. A stage starts when the previous one ended (log.md has no "refine started" line, for example) and ends
// at the move to the next stage, or at its own last line. The current stage has no end.
// <UTC time> <stage>: <text>, also the older "- <time> | <stage> | <text>" and bare "<time> <text>" lines
const LOG_LINE = /^(?:[-*]\s+)?(\d{4}-\d\d-\d\dT[\d:]+Z)\s*\|?\s*(.*)$/;
const STAGE_KEYS = ['intake', 'refine', 'plan', 'implement', 'review', 'pr', 'in-review', 'merged'];
function stageTimes(log) {
  const first = {}; const last = {}; const arrow = {};
  for (const l of log) {
    if (!l.ts) continue;
    const word = l.text.match(/^([\w-]+)/)?.[1];
    if (STAGE_KEYS.includes(word)) { first[word] ??= l.ts; last[word] = l.ts; }
    for (const m of l.text.matchAll(/stage→([\w-]+)/g)) if (STAGE_KEYS.includes(m[1])) arrow[m[1]] ??= l.ts;
  }
  const seen = (k) => first[k] || arrow[k];
  let prevEnd = null;
  return STAGE_KEYS.map((k, i) => {
    const later = STAGE_KEYS.slice(i + 1).find(seen);
    if (!seen(k) && !(prevEnd && later)) { return { key: k, startedAt: null, endedAt: null }; }
    const startedAt = prevEnd || first[k] || arrow[k];
    const endedAt = later ? (arrow[later] || last[k] || first[later]) : null;
    prevEnd = endedAt;
    return { key: k, startedAt, endedAt };
  });
}

// What an agent is waiting on: the last tool call that has no result yet.
function pendingOf(t) {
  const last = [...t.events].reverse().find((e) => e.kind === 'tool');
  if (!last || last.result) return null;
  if (last.name === 'AskUserQuestion') return { kind: 'question', text: last.summary || 'a question', since: last.ts };
  if (last.name === 'ExitPlanMode') return { kind: 'plan', text: 'approve the plan', since: last.ts };
  return { kind: 'tool', text: `${last.verb} ${last.summary}`.trim(), since: last.ts };
}

// Working periods of one agent for the timeline chart: activity seconds joined while the gap is under 5 min.
const SEGMENT_GAP_MS = 5 * 60e3;
function segmentsOf(activity) {
  const out = [];
  for (const ms of [...activity].sort((x, y) => x - y)) {
    const last = out.at(-1);
    if (last && ms - last[1] <= SEGMENT_GAP_MS) last[1] = ms; else out.push([ms, ms]);
  }
  return out.slice(-300);
}

// Spend groups, for "where the money went": building, automated review, coordination.
export function roleGroup(role) {
  const r = String(role || '');
  if (/^(implementer|fixer)\b/.test(r)) return 'build';
  if (/^(code-review|security-review|slipway-reviewer|slipway-verifier)\b/.test(r)) return 'review';
  return 'coord';
}

export { config };

// ---- async command cache: always answer from cache, refresh in the background ----
const cmdCache = new Map();
function cached(key, ttlMs, file, args, opts, parse) {
  const now = Date.now();
  let c = cmdCache.get(key);
  if (!c) { c = { at: 0, value: null, error: null, running: false }; cmdCache.set(key, c); }
  if (!c.running && now - c.at > ttlMs) {
    c.running = true;
    execFile(file, args, { timeout: 20000, maxBuffer: 8 << 20, ...opts }, (err, out) => {
      c.running = false; c.at = Date.now();
      if (err) { c.error = String(err.message).split('\n')[0]; return; }
      try { c.value = parse(out); c.error = null; } catch (e) { c.error = String(e.message); }
    });
  }
  return { value: c.value, error: c.error, loading: c.value == null && !c.error };
}

function processes() {
  return cached('ps', 2000, '/bin/ps', ['-Ao', 'pid=,etime=,args='], {}, (out) => out.split('\n').map((l) => {
    const m = l.trim().match(/^(\d+)\s+(\S+)\s+(.*)$/);
    if (!m) return null;
    const a = m[3].match(new RegExp('(run-agent|bundled-review)\\.sh\\s+(\\S+)\\s+(' + KEY_SRC + ')\\s+(\\S+)'));
    return a ? { pid: +m[1], etime: m[2], script: a[1], worktree: a[2], key: a[3], role: a[4] } : null;
  }).filter(Boolean)).value || [];
}

function gitInfo(wt, base) {
  const log = cached(`log:${wt}`, 10000, 'git', ['-C', wt, 'log', '--format=%h%x1f%s%x1f%cI', `origin/${base}..HEAD`], {},
    (out) => out.split('\n').filter(Boolean).map((l) => { const [sha, subject, at] = l.split('\x1f'); return { sha, subject, at }; }));
  const status = cached(`st:${wt}`, 10000, 'git', ['--no-optional-locks', '-C', wt, 'status', '--porcelain'], {},
    (out) => out.split('\n').filter(Boolean).map((l) => ({ code: l.slice(0, 2).trim(), file: l.slice(3) })));
  return { commits: log.value || [], uncommitted: status.value || [], error: log.error || status.error };
}

function prInfo(repoDir, n) {
  const pr = cached(`pr:${repoDir}:${n}`, 60000, 'gh', ['pr', 'view', String(n), '--json',
    'number,title,url,state,isDraft,reviewDecision,mergeable,statusCheckRollup'], { cwd: repoDir }, (out) => {
    const j = JSON.parse(out);
    const checks = { passed: 0, failed: 0, pending: 0, failing: [] };
    for (const c of j.statusCheckRollup || []) {
      const done = (c.status || 'COMPLETED') === 'COMPLETED';
      const concl = c.conclusion || c.state || 'SUCCESS';
      if (!done || concl === 'PENDING' || concl === 'EXPECTED') checks.pending++;
      else if (['SUCCESS', 'NEUTRAL', 'SKIPPED'].includes(concl)) checks.passed++;
      else { checks.failed++; checks.failing.push(c.name || c.context); }
    }
    return { number: j.number, title: j.title, url: j.url, state: j.state, isDraft: j.isDraft, reviewDecision: j.reviewDecision, mergeable: j.mergeable, checks };
  });
  const threads = cached(`th:${repoDir}:${n}`, 60000, path.join(SCRIPTS, 'review-threads.sh'), ['list', repoDir, String(n)], {},
    (out) => {
      const list = JSON.parse(out);
      // answered: the last word is the agent's reply ("🤖 slipway: …"); a newer reply from anyone makes it new again
      const answered = list.filter((th) => /^🤖 slipway:/.test(th.comments?.nodes?.at(-1)?.body || '')).length;
      return { open: list.length, answered };
    });
  return { ...(pr.value || { number: n }), openThreads: threads.value?.open, answeredThreads: threads.value?.answered, error: pr.error, loading: pr.loading };
}

// ---- agents ----
const agentsById = new Map(); // id -> transcript path (only paths we discovered can be opened)

function statusOf({ result, live, finished }) {
  if (result) return result.is_error || (result.subtype && result.subtype !== 'success') ? 'failed' : 'done';
  if (finished) return 'done';
  return live ? 'running' : 'stopped';
}

function summary(t, extra) {
  const id = idOf(t.path);
  agentsById.set(id, t.path);
  const last = [...t.events].reverse().find((e) => e.kind === 'tool' || e.kind === 'say');
  return {
    id, sessionId: t.sessionId, title: t.title, model: t.model, startedAt: t.firstTs, lastAt: t.lastTs, counts: t.counts, tokens: t.tokens,
    now: last ? (last.kind === 'tool' ? `${last.verb} ${last.summary}` : last.text.split('\n')[0].slice(0, 200)) : null,
    todos: t.todos, pending: pendingOf(t), ...extra,
  };
}

function resultFiles(key, repoNames) {
  const re = new RegExp(`^(.+)-(${repoNames.map((r) => r.replace(/[^\w-]/g, '')).join('|')})-(\\d{8})-(\\d{6})\\.json$`);
  return ls(path.join(SLIPWAY, key)).map((f) => {
    const m = f.match(re);
    if (!m) return null;
    const [, role, repo, d, t] = m;
    const startedMs = new Date(+d.slice(0, 4), +d.slice(4, 6) - 1, +d.slice(6, 8), +t.slice(0, 2), +t.slice(2, 4), +t.slice(4, 6)).getTime();
    const json = readJson(path.join(SLIPWAY, key, f));
    return { role, repo, startedMs, file: f, json };
  }).filter(Boolean);
}

function roleFromPrompt(p) {
  if (!p) return 'agent';
  if (p.startsWith('/code-review')) return 'code-review';
  if (p.startsWith('/security-review')) return 'security-review';
  const m = p.match(/^#\s*(\w+)\s+task/i);
  return m ? m[1].toLowerCase() : 'agent';
}

function headlessAgents(key, wt, results, procs) {
  const dir = path.join(PROJECTS, slug(wt));
  const out = []; const roles = new Map(); // session file id -> role, to label its subagents
  const finished = new Set(); // session file ids whose exact cost is recorded (it includes their subagents)
  for (const f of ls(dir).filter((x) => x.endsWith('.jsonl'))) {
    const t = readTranscript(path.join(dir, f));
    if (!t || (!t.prompt && !t.events.length)) continue;
    const startMs = t.firstTs ? Date.parse(t.firstTs) : t.mtimeMs;
    const guess = roleFromPrompt(t.prompt);
    const near = (list) => list.filter((x) => !x.json?.session_id && Math.abs(x.startedMs - startMs) < 180e3)
      .sort((a, b) => Math.abs(a.startedMs - startMs) - Math.abs(b.startedMs - startMs))[0];
    const r = results.find((x) => x.json?.session_id && x.json.session_id === t.sessionId)
      || near(results.filter((x) => x.role === guess)) || (guess === 'agent' ? near(results) : null);
    const role = r?.role || guess;
    roles.set(f.replace(/\.jsonl$/, ''), role);
    if (r?.json) finished.add(f.replace(/\.jsonl$/, ''));
    const proc = procs.find((p) => p.worktree === wt && p.role === role);
    const live = (!r?.json && !!proc) || Date.now() - t.mtimeMs < LIVE_MS;
    const result = r?.json ? { is_error: r.json.is_error, subtype: r.json.subtype, cost: r.json.total_cost_usd, turns: r.json.num_turns, durationMs: r.json.duration_ms, text: String(r.json.result ?? '').slice(0, 6000) } : null;
    out.push(summary(t, { kind: 'headless', role, worktree: wt, pid: live ? proc?.pid ?? null : null, status: statusOf({ result: r?.json, live }), result }));
  }
  // subagents the headless sessions spawned (e.g. Explore)
  for (const s of ls(dir)) {
    const sub = path.join(dir, s, 'subagents');
    for (const f of ls(sub).filter((x) => x.endsWith('.jsonl'))) {
      const t = readTranscript(path.join(sub, f));
      const meta = readJson(path.join(sub, f.replace(/\.jsonl$/, '.meta.json'))) || {};
      if (t) out.push(summary(t, { kind: 'subagent', role: `${roles.get(s) || 'agent'} › ${meta.agentType || 'subagent'}`, description: meta.description, worktree: wt, coveredByParent: finished.has(s), status: statusOf({ live: Date.now() - t.mtimeMs < LIVE_MS, finished: meta.finished }) }));
    }
  }
  return out;
}

// Sessions outside the worktrees: the coordinator (where /slipway runs) and its subagents. Subagents are kept
// when they are slipway-* reviewers, or when their parent session is a /slipway coordinator (e.g. Explore).
const scanCache = { at: 0, sessions: [], subagents: [] };
function scanMainSessions(worktreeRoot) {
  if (Date.now() - scanCache.at < 3000) return scanCache;
  const sessions = []; const candidates = [];
  const wtPrefix = slug(worktreeRoot);
  for (const p of ls(PROJECTS)) {
    if (p.startsWith(wtPrefix)) continue;
    const dir = path.join(PROJECTS, p);
    for (const f of ls(dir)) {
      const full = path.join(dir, f);
      if (f.endsWith('.jsonl')) {
        if (Date.now() - mtime(full) > RECENT_MS) continue;
        const t = readTranscript(full);
        if (t?.keys.size || t?.sessionId) sessions.push(t);
      } else {
        const sub = path.join(full, 'subagents');
        for (const g of ls(sub).filter((x) => x.endsWith('.meta.json'))) {
          const tp = path.join(sub, g.replace(/\.meta\.json$/, '.jsonl'));
          if (Date.now() - mtime(tp) > RECENT_MS) continue;
          candidates.push({ tp, meta: readJson(path.join(sub, g)) || {}, parent: f });
        }
      }
    }
  }
  const coordinatorIds = new Set(sessions.map((t) => t.sessionId));
  const subagents = [];
  for (const c of candidates) {
    if (!String(c.meta.agentType || '').startsWith('slipway-') && !coordinatorIds.has(c.parent)) continue;
    const t = readTranscript(c.tp);
    if (t) subagents.push({ t, meta: c.meta, parent: c.parent });
  }
  Object.assign(scanCache, { at: Date.now(), sessions, subagents });
  return scanCache;
}

// ---- guard log ----
function guardLog() {
  const f = path.join(SLIPWAY, 'guard.log');
  let txt = '';
  try {
    const st = fs.statSync(f); const len = Math.min(st.size, 400000);
    const buf = Buffer.alloc(len); const fd = fs.openSync(f, 'r');
    try { fs.readSync(fd, buf, 0, len, st.size - len); } finally { fs.closeSync(fd); }
    txt = buf.toString('utf8');
  } catch { return []; }
  return txt.split('\n').slice(-1000).map((l) => { try { return JSON.parse(l); } catch { return null; } }).filter(Boolean);
}

// ---- tickets ----
// ~/.slipway/<KEY> is made when the ticket starts, and none of its files records that moment
function createdAt(key) {
  try { const st = fs.statSync(path.join(SLIPWAY, key)); return new Date(st.birthtimeMs || st.ctimeMs).toISOString(); } catch { return null; }
}

export function overview({ control } = {}) {
  const cfg = config();
  const repoDirs = Object.fromEntries(cfg.repos.map((r) => [r.name, r.path]));
  const repoNames = cfg.repos.map((r) => r.name);
  const procs = processes();
  const main = scanMainSessions(cfg.worktrees);
  const guard = guardLog();
  const keys = ls(SLIPWAY).filter((d) => KEY_RE.test(d));
  const resultsByKey = new Map(keys.map((k) => [k, resultFiles(k, repoNames)]));
  const rates = learnRates([...resultsByKey.values()].flat().map((r) => r.json));
  const tickets = [];
  // With the kill switch on the guard denies every action, so nothing counts as working: a session that is
  // still writing (e.g. the coordinator answering you) is shown as paused instead.
  const stop = fs.existsSync(path.join(SLIPWAY, 'STOP'));
  for (const key of keys) {
    const ticketStopped = fs.existsSync(path.join(SLIPWAY, key, 'STOP'));
    const ctrl = control ? control(key) : null;
    // a newly started ticket has log.md (and a live run) before intake writes state.json; show it so its
    // permission and question cards are reachable in slipway-ui
    const state = readJson(path.join(SLIPWAY, key, 'state.json'))
      || (ctrl?.run || fs.existsSync(path.join(SLIPWAY, key, 'log.md')) ? { main: key, stage: 'intake' } : null);
    if (!state) continue;
    const subKeys = new Set([key, ...(state.subtasks || []).map((s) => s.key)]);
    const results = resultsByKey.get(key);
    const repos = {}; const agents = [];
    const worktrees = [];
    for (const [repo, w] of Object.entries(state.work || {})) {
      const wt = w.worktree;
      if (wt) worktrees.push(wt);
      repos[repo] = {
        branch: w.branch, worktree: wt, rounds: w.rounds || {},
        git: wt && fs.existsSync(wt) ? gitInfo(wt, cfg.mergeTarget) : null,
        prs: repoDirs[repo] ? Object.entries(w.prs || {}).filter(([, n]) => n).map(([base, n]) => ({ base, ...prInfo(repoDirs[repo], n) })) : [],
      };
      if (wt) agents.push(...headlessAgents(key, wt, results.filter((r) => r.repo === path.basename(path.dirname(wt))), procs));
    }
    // a coordinator is a session that /slipway <KEY> started, or that slipway-ui ran for the ticket (sessions.json); a
    // chat that only mentions the ticket (e.g. a status check) is not. It runs only while it is mid-turn.
    const registered = new Set(readJson(path.join(SLIPWAY, key, 'sessions.json')) || []);
    const coordinators = new Set();
    for (const t of main.sessions) if ([...t.keys].some((k) => subKeys.has(k)) || registered.has(t.sessionId)) {
      coordinators.add(t.sessionId);
      // a slipway-ui run lives inside slipway-ui: a session it ran that isn't its current run has ended (stopped, or slipway-ui
      // restarted), so its last unanswered question or tool call can never be answered
      const ended = registered.has(t.sessionId) && ctrl?.run?.sessionId !== t.sessionId;
      const working = !ended && t.busy && Date.now() - t.mtimeMs < BUSY_MAX_MS;
      agents.push(summary(t, { kind: 'coordinator', role: 'coordinator', status: working ? 'running' : 'idle', ...(ended ? { pending: null } : {}) }));
    }
    // Cursor runs keep their transcript with the ticket: cursor-<session>.ndjson for slipway-ui's coordinator runs,
    // <role>-<repo>-<ts>.ndjson (next to the result JSON of the same name) for the headless agents
    const tdir = path.join(SLIPWAY, key, 'transcripts');
    for (const f of ls(tdir).filter((x) => x.endsWith('.ndjson'))) {
      const t = readTranscript(path.join(tdir, f));
      if (!t || (!t.prompt && !t.events.length)) continue;
      const live = Date.now() - t.mtimeMs < LIVE_MS;
      if (f.startsWith('cursor-')) {
        agents.push(summary(t, { kind: 'coordinator', role: 'coordinator', runtime: 'cursor', status: live && t.busy ? 'running' : 'idle' }));
        continue;
      }
      const r = results.find((x) => x.file === f.replace(/\.ndjson$/, '.json'));
      const proc = procs.find((p) => p.role === r?.role && t.cwd && path.resolve(p.worktree) === path.resolve(t.cwd));
      const result = r?.json ? { is_error: r.json.is_error, subtype: r.json.subtype, cost: null, turns: null, durationMs: r.json.duration_ms, text: String(r.json.result ?? '').slice(0, 6000) } : null;
      agents.push(summary(t, { kind: 'headless', role: r?.role || f.replace(/-[^-]+-\d{8}-\d{6}\.ndjson$/, ''), runtime: 'cursor', worktree: t.cwd, pid: proc?.pid ?? null, status: statusOf({ result: r?.json, live: live || !!proc }), result }));
    }
    const ours = (t, parent) => [...t.keys, ...t.mentions].some((k) => subKeys.has(k)) || (!t.keys.size && !t.mentions.size && coordinators.has(parent));
    for (const { t, meta, parent } of main.subagents) if (ours(t, parent)) {
      agents.push(summary(t, { kind: 'subagent', role: meta.agentType, description: meta.description, status: statusOf({ live: Date.now() - t.mtimeMs < LIVE_MS, finished: meta.finished }) }));
    }
    agents.sort((a, b) => String(b.lastAt).localeCompare(String(a.lastAt)));
    const sessionIds = new Set(agents.map((a) => readTranscript(agentsById.get(a.id))?.sessionId).filter(Boolean));
    const log = (fs.existsSync(path.join(SLIPWAY, key, 'log.md')) ? fs.readFileSync(path.join(SLIPWAY, key, 'log.md'), 'utf8') : '')
      .split('\n').filter(Boolean).slice(-200).map((l) => { const m = l.match(LOG_LINE); return m ? { ts: m[1], text: m[2] } : { ts: null, text: l }; });
    const cost = results.reduce((s, r) => s + (r.json?.total_cost_usd || 0), 0);
    const effort = ticketEffort(
      agents.map((a) => ({ kind: a.kind, result: a.result, coveredByParent: a.coveredByParent, t: readTranscript(agentsById.get(a.id)) })),
      log.map((l) => Date.parse(l.ts)).filter(Number.isFinite),
      rates,
    );
    const now = Date.now();
    agents.forEach((a, i) => {
      a.cost = effort.cost.perAgent[i] || 0;
      a.group = roleGroup(a.role);
      a.segments = segmentsOf(readTranscript(agentsById.get(a.id))?.activity || []);
      if ((stop || ticketStopped) && a.status === 'running') a.status = 'paused';
      const live = a.status === 'running' || a.status === 'idle' || a.status === 'paused';
      a.waiting = live && a.pending && now - Date.parse(a.pending.since) < WAITING_MAX_MS ? a.pending : null;
      delete a.pending;
    });
    delete effort.cost.perAgent;
    const spendByGroup = { build: 0, review: 0, coord: 0 };
    for (const a of agents) spendByGroup[a.group] += a.cost;
    const ticket = {
      key, sandbox: key.startsWith('SBX-') || !!state.sandbox, finished: state.stage === 'merged' || ((key.startsWith('SBX-') || !!state.sandbox) && /^sandbox:/.test(typeof state.blocked === 'string' ? state.blocked : (state.blocked?.reason || ''))), control: ctrl, info: ticketInfo(key), stages: stageTimes(log), spendByGroup, review: (() => { try { return reviewSummary(key); } catch { return null; } })(),
      lock: (() => { try { return runLock.read(key); } catch { return null; } })(), override: readJson(path.join(SLIPWAY, key, 'override.json')) || {}, metrics: readJson(path.join(SLIPWAY, key, 'metrics.json')) || null,
      type: state.type, kind: state.kind, stage: state.stage, blocked: state.blocked, repos: state.repos, runtime: state.runtime || null, models: state.models || null,
      mergeTarget: cfg.mergeTarget, targets: cfg.targets, requireApproval: cfg.requireApproval,
      subtasks: state.subtasks || [], gates: state.gates || {}, watch: state.watch || null,
      work: repos, agents, log, cost, effort,
      guard: guard.filter((g) => (g.cwd && worktrees.some((w) => g.cwd.startsWith(w))) || sessionIds.has(g.session)).slice(-100),
      lastAt: [log.at(-1)?.ts, agents[0]?.lastAt].filter(Boolean).sort().at(-1) || null,
      createdAt: createdAt(key),
    };
    ticket.attention = ticketAttention(ticket, { stop: false, now }).map((i) => ({ ...i, key: ticket.key }));
    ticket.headline = headline(ticket, ticket.attention);
    tickets.push(ticket);
  }
  tickets.sort((a, b) => String(b.lastAt).localeCompare(String(a.lastAt)));
  const attention = [
    ...(stop ? [{ level: 'blocked', title: 'The emergency brake is on: every agent on this machine is stopped', command: 'rm ~/.slipway/STOP', hint: 'Remove the file in a terminal to continue. slipway-ui has no button for it on purpose.' }] : []),
    ...tickets.flatMap((t) => t.attention),
  ].sort((a, b) => LEVEL_ORDER.indexOf(a.level) - LEVEL_ORDER.indexOf(b.level));
  const open = tickets.filter((t) => t.stage !== 'merged');
  const prs = tickets.flatMap((t) => Object.values(t.work).flatMap((w) => w.prs));
  const kpis = {
    inFlight: open.length,
    merged: tickets.length - open.length,
    running: tickets.reduce((n, t) => n + t.agents.filter((a) => a.status === 'running').length, 0),
    needsYou: attention.filter((i) => i.level === 'you' || i.level === 'blocked').length,
    spend: tickets.reduce((n, t) => n + (t.effort?.cost.total || 0), 0),
    activeMs: tickets.reduce((n, t) => n + (t.effort?.time.activeMs || 0), 0),
    agents: tickets.reduce((n, t) => n + t.agents.length, 0),
    commits: tickets.reduce((n, t) => n + Object.values(t.work).reduce((m, w) => m + (w.git?.commits.length || 0), 0), 0),
    prsOpen: prs.filter((p) => p.state === 'OPEN').length,
  };
  return {
    now: new Date().toISOString(), stop, config: cfg, tickets, attention, kpis,
    running: tickets.flatMap((t) => t.agents.filter((a) => a.status === 'running').map((a) => ({ key: t.key, id: a.id, role: a.role }))),
    guard: guard.slice(-50),
  };
}

export function agent(id, sinceIndex = 0) {
  const p = agentsById.get(id);
  if (!p) return null;
  const t = readTranscript(p);
  if (!t) return null;
  const events = t.events.map((e, i) => ({ i, ...e }));
  return { id, path: p.replace(HOME, '~'), sessionId: t.sessionId, cwd: t.cwd, title: t.title, model: t.model, prompt: t.prompt, startedAt: t.firstTs, lastAt: t.lastTs, counts: t.counts, tokens: t.tokens, todos: t.todos, total: events.length, events: events.slice(Math.max(0, events.length - 1500)) };
}
