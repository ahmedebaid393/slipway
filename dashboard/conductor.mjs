// conductor.mjs: slipway-ui runs the workflow itself. A run is exactly what you would type in Claude Code,
// `/slipway <KEY> [sub-command]`, started headless through the Claude Agent SDK in your main checkout, so the
// router, skills, settings (apiKeyHelper → your gateway, if you set one) and the guard hook all apply unchanged.
//
// - Questions (AskUserQuestion) and permission requests come back through canUseTool and wait, as cards in
//   slipway-ui, until you answer. The guard hook decides before canUseTool; a guard deny never reaches you.
// - One run per ticket, at most MAX_PARALLEL runs in total. Each run holds the ticket's run.lock (lock.mjs), so a
//   terminal /slipway session and slipway-ui never work on the same ticket at once.
// - A run is capped: maxTurns and maxBudgetUsd (limits.coordinatorTurns / coordinatorBudgetUsd in slipway.json).
// - shutdown() (SIGTERM, a restart) aborts the runs, signals their headless agents and frees the locks.
// - One run per ticket, at most MAX_PARALLEL runs in total.
// - Stop ticket: writes ~/.slipway/<KEY>/STOP (the guard then denies that ticket's worktree and registered
//   sessions), aborts the run, and SIGTERMs the ticket's headless agents. Resume removes STOP and continues.
// - Every run's session id is registered in ~/.slipway/<KEY>/sessions.json (sandbox and per-ticket stop use it).
// - Every start, stop and end is logged in ~/.slipway/<KEY>/log.md.
// - The runtime (claude | cursor) is the ticket's (slipway_runtime in slipway-config.sh); the run passes it on as
//   SLIPWAY_RUNTIME, so the headless scripts use the same one. On Cursor (cursor.mjs) a question or a refused command
//   ends the run as "waiting" with a card; your answer resumes the same session.
import fs from 'node:fs';
import path from 'node:path';
import crypto from 'node:crypto';
import { execFile } from 'node:child_process';
import { query } from '@anthropic-ai/claude-agent-sdk';
import { describe } from './transcript.mjs';
import * as cursor from './cursor.mjs';
import { readOnlyShell } from './readonly.mjs';
import * as lock from './lock.mjs';
import { updateState, updateJson } from './state.mjs';
import { KEY_RE, KEY_SRC } from './keys.mjs';

const SLIPWAY = path.join(process.env.HOME, '.slipway');
const SUBS = new Set(['', 'status', 'fix-review', 'merge', 'watch', 'watch stop', 'watch-tick']);
export const MAX_PARALLEL = 2;
const runs = new Map(); // key -> run
let starter = null; // injected for tests: (opts) => async iterable of SDK messages
let cursorStarter = null; // injected for tests: like cursor.runCursor
let runtimeOf = (key) => cursor.slipwayConfig('slipway_runtime', key); // injected for tests
let cursorModel = (key) => cursor.slipwayConfig('slipway_resolve_model', 'reason', 'cursor', key);

export function setRunner(fn) { starter = fn; }
export function setCursorRunner(fn, { runtime, model } = {}) {
  cursorStarter = fn;
  if (runtime) runtimeOf = runtime;
  if (model) cursorModel = model;
}
const httpError = (code, msg) => Object.assign(new Error(msg), { code });
const now = () => new Date().toISOString();
const stamp = () => now().replace(/\.\d+Z$/, 'Z');
const dirOf = (key) => path.join(SLIPWAY, key);
const ownTicketFile = (filePath, key) => {
  if (!filePath || typeof filePath !== 'string') return false;
  const p = path.resolve(filePath.startsWith('~/') ? path.join(process.env.HOME, filePath.slice(2)) : filePath);
  return p.startsWith(`${path.resolve(dirOf(key))}${path.sep}`);
};

// The Claude rules you chose "Always allow" for: every later Claude run of slipway-ui gets them as allowedTools (only
// slipway-ui's runs, never your own Claude Code sessions). Kept as claudeAllowAlways in ~/.claude/slipway.json, which the
// guard never lets an agent write; it still checks every call.
const configFile = () => path.join(process.env.HOME, '.claude', 'slipway.json');
const readConfig = () => { try { return JSON.parse(fs.readFileSync(configFile(), 'utf8')); } catch { return {}; } };
export const isAutoApprove = () => readConfig().autoApprove !== false;
export const coordinatorCaps = () => ({
  turns: Number(readConfig().limits?.coordinatorTurns) || 200,
  budget: Number(readConfig().limits?.coordinatorBudgetUsd) || 15,
});
const claudeAlways = () => (Array.isArray(readConfig().claudeAllowAlways) ? readConfig().claudeAllowAlways : []);
const allowRules = (suggestions = []) => suggestions.filter((s) => s.type === 'addRules' && s.behavior === 'allow')
  .flatMap((s) => s.rules.map((r) => (r.ruleContent ? `${r.toolName}(${r.ruleContent})` : r.toolName)));
function rememberClaude(rules) {
  updateJson(configFile(), (cfg = {}) => ({ ...cfg, claudeAllowAlways: [...new Set([...(Array.isArray(cfg.claudeAllowAlways) ? cfg.claudeAllowAlways : []), ...rules])] }));
}
const log = (key, text) => { try { fs.mkdirSync(dirOf(key), { recursive: true }); fs.appendFileSync(path.join(dirOf(key), 'log.md'), `${stamp()} slipway-ui: ${text}\n`); } catch { /* best effort */ } };
export const logLine = log;
const stopFile = (key) => path.join(dirOf(key), 'STOP');
const waitingFile = (key) => path.join(dirOf(key), 'waiting.json');
export const isStopped = (key) => fs.existsSync(stopFile(key));
const clearWaiting = (key) => { try { fs.rmSync(waitingFile(key), { force: true }); } catch { /* gone */ } };
function loadWaiting(key) {
  if (runs.has(key) || !KEY_RE.test(key) || isStopped(key)) return runs.get(key) || null;
  let w;
  try { w = JSON.parse(fs.readFileSync(waitingFile(key), 'utf8')); } catch { return null; }
  if (!w?.card?.id || !w.input || !w.sessionId) return null;
  const run = {
    id: w.id, key, sub: w.sub || '', prompt: w.prompt || `/slipway ${key}`, cwd: w.cwd, runtime: 'cursor',
    status: 'waiting', startedAt: w.startedAt, endedAt: w.endedAt, sessionId: w.sessionId,
    cost: null, result: null, error: null, pending: new Map(), abort: new AbortController(), reason: w.reason, waiting: true,
  };
  run.pending.set(w.card.id, { card: w.card, input: w.input, resolve: (decision) => continueCursor(run, w.input, decision) });
  runs.set(key, run);
  return run;
}

function registerSession(key, id) {
  updateJson(path.join(dirOf(key), 'sessions.json'), (list) => { const l = Array.isArray(list) ? list : []; if (!l.includes(id)) l.push(id); return l.slice(-50); });
}

// What a pending card shows: a question form, or a permission request in plain words.
function card(run, toolName, input, suggestions) {
  const id = `q${crypto.randomBytes(5).toString('hex')}`;
  if (toolName === 'AskUserQuestion') {
    return { id, kind: 'question', toolName, at: now(), questions: (input.questions || []).map((q) => ({ question: String(q.question), header: q.header || '', multiSelect: !!q.multiSelect, options: (q.options || []).map((o) => ({ label: String(o.label), description: o.description || '' })) })) };
  }
  if (toolName === 'ExitPlanMode') return { id, kind: 'plan', toolName, at: now(), text: String(input.plan || '').slice(0, 20000) };
  const d = describe(toolName, input || {}, run.cwd);
  const rules = allowRules(suggestions);
  return { id, kind: 'permission', toolName, at: now(), verb: d.verb, summary: d.summary, detail: String(d.detail || '').slice(0, 4000), ...(rules.length ? { always: true, rules } : {}) };
}

// A Cursor question or refused command: the run has already stopped. The card waits; your answer resumes the session.
function cursorCard(run, m) {
  const id = `q${crypto.randomBytes(5).toString('hex')}`;
  const c = m.type === 'ask'
    ? { id, kind: 'question', toolName: 'AskQuestion', at: now(), questions: m.questions }
    : { id, kind: 'permission', toolName: m.verb === 'Write' ? 'Write' : 'Shell', at: now(), verb: m.verb, summary: m.what.slice(0, 300), detail: m.permissions.join('\n').slice(0, 4000), always: true };
  run.waiting = true;
  run.pending.set(id, { card: c, input: m, resolve: (decision) => continueCursor(run, m, decision) });
  try {
    fs.mkdirSync(dirOf(run.key), { recursive: true });
    fs.writeFileSync(waitingFile(run.key), `${JSON.stringify({ id: run.id, key: run.key, sub: run.sub, prompt: run.prompt, cwd: run.cwd, startedAt: run.startedAt, endedAt: now(), sessionId: run.sessionId, reason: run.reason, card: c, input: m }, null, 2)}\n`);
  } catch { /* best effort */ }
}

function continueCursor(run, m, decision) {
  clearWaiting(run.key);
  let followUp; let once = [];
  if (m.type === 'ask') {
    const lines = Object.entries(decision.updatedInput?.answers || {}).map(([q, a]) => `- ${q}: ${a}`).join('\n');
    followUp = `slipway-ui: your AskQuestion was reported as skipped, but the user answered it in slipway-ui:\n${lines}\nContinue from where you were.`;
  } else if (decision.behavior === 'allow') {
    once = m.permissions;
    if (decision.always) cursor.allowAlways(m.permissions);
    followUp = `slipway-ui: the user allowed ${decision.always ? 'from now on' : 'for this run'}: ${m.what}\nRun it again and continue from where you were.`;
  } else {
    followUp = `slipway-ui: the user denied: ${m.what}\nReason: ${decision.message || 'none given'}\nContinue without it, or stop and report why you can't.`;
  }
  run.waiting = false;
  setImmediate(() => {
    try { start(run.key, run.sub, { cwd: run.cwd, resume: run.sessionId, followUp, once, reason: 'after your answer in slipway-ui' }); } catch (e) { log(run.key, `could not continue: ${e.message}`); }
  });
}

// A run is its own top-level session: never let it inherit the identity of a Claude Code session that happens to
// have started slipway-ui (CLAUDECODE, CLAUDE_CODE_SESSION_ID, its messaging socket and token, …). Your settings.json
// (env, apiKeyHelper) supplies the gateway configuration.
export function cleanEnv(src = process.env) {
  return Object.fromEntries(Object.entries(src).filter(([k]) => !/^(CLAUDE|CLAUDECODE|ANTHROPIC_)/.test(k)));
}

// resume/followUp/once: only for continuing a waiting Cursor run (the same session, your answer as the prompt).
export function start(key, sub = '', { cwd, reason = 'started by you', resume = null, followUp = null, once = [] } = {}) {
  if (!KEY_RE.test(key)) throw httpError(400, 'bad ticket key');
  if (!SUBS.has(sub)) throw httpError(400, 'unknown sub-command');
  if (isStopped(key)) throw httpError(409, `${key} is stopped. Press Resume first.`);
  if (runs.get(key)?.status === 'running') throw httpError(409, `${key} already has a run going`);
  if ([...runs.values()].filter((r) => r.status === 'running').length >= MAX_PARALLEL) throw httpError(429, `at most ${MAX_PARALLEL} runs at a time; wait for one to finish`);
  if (!cwd || !fs.existsSync(cwd)) throw httpError(500, 'no repo checkout found: add one to repos in ~/.claude/slipway.json');
  const prev = runs.get(key) || loadWaiting(key);
  if (prev?.status === 'waiting' && !resume) { prev.pending.clear(); clearWaiting(key); log(key, 'a new run replaces the one that was waiting for you'); }
  const runtime = runtimeOf(key) === 'cursor' ? 'cursor' : 'claude';
  const command = `/slipway ${key}${sub ? ` ${sub}` : ''}`;
  const prompt = followUp || command;
  const id = `r${crypto.randomBytes(4).toString('hex')}`;
  const owner = `ui:${id}`;
  lock.acquire(key, { owner, what: command }); // 409 when a terminal session (or another run) holds the ticket
  const run = {
    id, key, sub, prompt: followUp ? `${command} (continuing)` : command, cwd, runtime, status: 'running', startedAt: now(), endedAt: null,
    sessionId: resume, cost: null, result: null, error: null, pending: new Map(), abort: new AbortController(), reason, waiting: false,
  };
  runs.set(key, run);
  log(key, `run started: ${followUp ? 'your answer, continuing the session' : prompt} (${reason}${runtime === 'cursor' ? ', on Cursor' : ''})`);
  const auto = isAutoApprove();
  const canUseTool = (toolName, input, opts = {}) => new Promise((resolve) => {
    // Questions, plan approvals, and anything slipway-guard explicitly asked about ALWAYS stay a card.
    const guardAsked = /slipway-guard/.test(opts.decisionReason || '');
    const needsHuman = toolName === 'AskUserQuestion' || toolName === 'ExitPlanMode' || guardAsked;
    if (!needsHuman && auto) { resolve({ behavior: 'allow', updatedInput: input }); return; }
    if (!needsHuman && toolName === 'Bash' && readOnlyShell(input?.command, key)) { resolve({ behavior: 'allow', updatedInput: input }); return; }
    if (!needsHuman && (toolName === 'Edit' || toolName === 'Write') && ownTicketFile(input?.file_path, key)) { resolve({ behavior: 'allow', updatedInput: input }); return; }
    const c = card(run, toolName, input, opts.suggestions);
    run.pending.set(c.id, { card: c, input, resolve, suggestions: opts.suggestions });
    const cancel = () => { if (run.pending.delete(c.id)) resolve({ behavior: 'deny', message: 'The run was stopped in slipway-ui.' }); };
    opts.signal?.addEventListener('abort', cancel, { once: true });
    run.abort.signal.addEventListener('abort', cancel, { once: true });
  });
  const env = { ...cleanEnv(), SLIPWAY_RUNTIME: runtime, SLIPWAY_LOCK_OWNER: owner, SLIPWAY_LOCK_PID: String(process.pid) };
  const caps = coordinatorCaps();
  const beat = setInterval(() => lock.heartbeat(key, owner), 60e3);
  beat.unref();
  // Leave permissionMode unset so Claude Code uses the same mode as the CLI (settings defaultMode, else 'auto', else
  // 'default'); PreToolUse (slipway-guard.py) still checks every tool call. Add ~/.slipway/<key> so ticket files are in scope.
  const options = { cwd, additionalDirectories: [dirOf(key)], settingSources: ['user', 'project', 'local'], abortController: run.abort, canUseTool, env, maxTurns: caps.turns, maxBudgetUsd: caps.budget, ...(claudeAlways().length ? { allowedTools: claudeAlways() } : {}) };
  const stream = runtime === 'cursor'
    ? (cursorStarter || cursor.runCursor)({ key, prompt, model: cursorModel(key), env, signal: run.abort.signal, resume, once, autoApprove: auto })
    : (starter || query)({ prompt, options });
  (async () => {
    try {
      for await (const m of stream) {
        if (m.type === 'system' && m.subtype === 'init' && m.session_id && !run.sessionId) { run.sessionId = m.session_id; registerSession(key, m.session_id); }
        if (m.type === 'ask' || m.type === 'blocked') cursorCard(run, m);
        if (m.type === 'result') { run.cost = m.total_cost_usd ?? null; run.result = String(m.result ?? '').slice(0, 6000); run.status = m.is_error || (m.subtype && m.subtype !== 'success') ? 'failed' : 'done'; if (run.status === 'failed' && !run.error) run.error = capReason(m.subtype, caps); }
      }
      if (run.status === 'running') run.status = run.abort.signal.aborted ? 'stopped' : run.waiting ? 'waiting' : 'done';
    } catch (e) {
      run.status = run.abort.signal.aborted ? 'stopped' : 'failed';
      if (run.status === 'failed') run.error = String(e?.message || e).slice(0, 500);
    } finally {
      clearInterval(beat);
      lock.release(key, owner);
      run.endedAt = now();
      if (run.status !== 'waiting') {
        for (const p of run.pending.values()) p.resolve({ behavior: 'deny', message: 'The run ended.' });
        run.pending.clear();
      }
      if (!run.shuttingDown) log(key, `run ${run.status}: ${followUp ? 'continued session' : prompt}${run.cost != null ? ` ($${run.cost.toFixed(2)})` : ''}${run.error ? ` — ${run.error}` : ''}${run.status === 'waiting' ? ' (your answer is needed in slipway-ui)' : ''}`);
      // a gate decision that arrived while this run was still finishing: continue now (never after a stop or failure)
      const next = run.then; run.then = null;
      if (next && run.status === 'done' && !isStopped(key) && !run.shuttingDown) {
        setImmediate(() => { try { start(key, next.sub, next.opts); } catch (e) { log(key, `could not continue: ${e.message}`); } });
      } else if (next) log(key, `not continuing after the run ${run.status}: press Continue when ready`);
    }
  })();
  return summary(run);
}

const capReason = (subtype, caps) => {
  if (subtype === 'error_max_turns') return 'hit the coordinator turn limit (' + caps.turns + '); press Continue to go on';
  if (subtype === 'error_max_budget_usd') return 'hit the coordinator budget cap (' + caps.budget + ' USD); raise limits.coordinatorBudgetUsd in slipway.json, then press Continue';
  return String(subtype || 'failed');
};

// slipway-ui is shutting down (SIGTERM, a restart): abort every run, signal the headless agents of those tickets (and
// stop what is left after the grace period), and free the locks, so nothing keeps working with nobody watching.
export const SHUTDOWN_GRACE_MS = 3000;
export async function shutdown(processes = [], graceMs = SHUTDOWN_GRACE_MS) {
  const running = [...runs.values()].filter((r) => r.status === 'running');
  const keys = new Set(running.map((r) => r.key));
  for (const run of running) { run.shuttingDown = true; run.abort.abort(); }
  const pids = [];
  for (const p of processes) {
    if (!keys.has(p.key)) continue;
    for (const pid of [...(p.descendants || []), p.pid]) {
      if (Number.isInteger(pid) && pid > 1 && pid !== process.pid) {
        try { process.kill(pid, 'SIGTERM'); pids.push(pid); } catch { /* gone */ }
      }
    }
  }
  for (const run of running) {
    log(run.key, 'run stopped: slipway-ui shut down' + (pids.length ? ' (' + pids.length + ' process(es) signalled)' : '') + '; press Continue when it is back');
    lock.release(run.key, 'ui:' + run.id);
  }
  if (pids.length && graceMs > 0) {
    await new Promise((r) => setTimeout(r, graceMs));
    for (const pid of pids) { try { process.kill(pid, 0); process.kill(pid, 'SIGKILL'); } catch { /* gone */ } }
  }
  return { runs: running.length, signalled: pids.length };
}

// After a gate decision: start the next run now, or right after the ticket's current run ends (that run is usually
// the one that just asked, still writing its last lines).
export function startOrQueue(key, sub = '', opts = {}) {
  const cur = runs.get(key);
  if (cur?.status === 'running' && !isStopped(key)) {
    cur.then = { sub, opts };
    log(key, `will continue after the current run (${opts.reason || 'queued'})`);
    return { ...summary(cur), queued: true };
  }
  return start(key, sub, opts);
}

// Your answer to a card. Questions: {answers: {questionText: label | label[] | free text}}. Others: {allow}.
export function answer(key, id, body = {}) {
  const run = runs.get(key) || loadWaiting(key);
  const p = run?.pending.get(id);
  if (!p) throw httpError(404, 'that question was already answered or the run ended');
  const answers = {};
  if (p.card.kind === 'question') {
    for (const q of p.card.questions) {
      const a = body.answers?.[q.question];
      if (a == null || (Array.isArray(a) ? !a.length : !String(a).trim())) throw httpError(400, `Answer "${q.question}" first.`);
      answers[q.question] = Array.isArray(a) ? a.map(String).join(', ') : String(a).slice(0, 2000);
    }
  }
  run.pending.delete(id);
  if (p.card.kind === 'question') {
    p.resolve({ behavior: 'allow', updatedInput: { ...p.input, answers } });
  } else if (body.allow === true) {
    const always = !!p.card.always && body.always === true;
    if (always && p.suggestions) rememberClaude(p.card.rules); // later runs; the session rules below cover this one
    p.resolve({ behavior: 'allow', updatedInput: p.input, always, ...(always && p.suggestions ? { updatedPermissions: p.suggestions.map((s) => ({ ...s, destination: 'session' })) } : {}) });
  }
  else p.resolve({ behavior: 'deny', message: String(body.message || 'Denied by you in slipway-ui.').slice(0, 500) });
  log(key, `${p.card.kind === 'question' ? 'answered a question' : body.allow === true ? `allowed ${p.card.toolName}${p.card.always && body.always === true ? ' from now on' : ''}` : `denied ${p.card.toolName}`} in slipway-ui`);
  return { ok: true };
}

// Stop: STOP file first (the guard stops the ticket's tool calls at once), then abort the run and the ticket's
// headless agents. Only processes whose command line names this exact ticket key are signalled.
export function stop(key, processes = []) {
  if (!KEY_RE.test(key)) throw httpError(400, 'bad ticket key');
  fs.mkdirSync(dirOf(key), { recursive: true });
  fs.writeFileSync(stopFile(key), `stopped in slipway-ui at ${now()}\n`);
  const run = runs.get(key) || loadWaiting(key);
  clearWaiting(key);
  if (run?.status === 'running') run.abort.abort();
  if (run?.status === 'waiting') { run.pending.clear(); run.waiting = false; run.status = 'stopped'; }
  let killed = 0;
  for (const p of processes) {
    if (p.key !== key) continue;
    for (const pid of [...(p.descendants || []), p.pid]) {
      if (Number.isInteger(pid) && pid > 1 && pid !== process.pid) { try { process.kill(pid, 'SIGTERM'); killed++; } catch { /* gone */ } }
    }
  }
  log(key, `ticket stopped${killed ? ` (${killed} headless agent${killed > 1 ? 's' : ''} signalled)` : ''}`);
  return { stopped: true, killed };
}

export function resume(key, opts) {
  if (!KEY_RE.test(key)) throw httpError(400, 'bad ticket key');
  fs.rmSync(stopFile(key), { force: true });
  log(key, 'ticket resumed');
  return start(key, '', { ...opts, reason: 'resumed' });
}

export function unblock(key, opts) {
  if (!KEY_RE.test(key)) throw httpError(400, 'bad ticket key');
  if (isStopped(key)) throw httpError(409, `${key} is stopped. Press Resume first.`);
  if (runs.get(key)?.status === 'running') throw httpError(409, `${key} already has a run going`);
  if (fs.existsSync(path.join(dirOf(key), 'state.json'))) updateState(key, '.blocked = null');
  log(key, 'unblocked in slipway-ui');
  return start(key, '', { ...opts, reason: 'unblocked by you in slipway-ui' });
}

function summary(run) {
  if (!run) return null;
  return {
    id: run.id, prompt: run.prompt, runtime: run.runtime, status: run.status, startedAt: run.startedAt, endedAt: run.endedAt, sessionId: run.sessionId,
    cost: run.cost, result: run.result, error: run.error, reason: run.reason, pending: [...run.pending.values()].map((p) => p.card),
  };
}
export const status = (key) => ({ stopped: KEY_RE.test(key) && isStopped(key), run: summary(runs.get(key) || loadWaiting(key)) });
export const activeCount = () => [...runs.values()].filter((r) => r.status === 'running').length;

// macOS: the processes of a ticket's headless agents (run-agent.sh / bundled-review.sh <worktree> <KEY> <role>)
export function ticketProcesses() {
  return new Promise((resolve) => execFile('/bin/ps', ['-Ao', 'pid=,ppid=,args='], { maxBuffer: 8 << 20 }, (err, out) => {
    if (err) return resolve([]);
    const rows = out.split('\n').map((l) => l.trim().match(/^(\d+)\s+(\d+)\s+(.*)$/)).filter(Boolean).map((m) => ({ pid: +m[1], ppid: +m[2], args: m[3] }));
    const kids = new Map();
    for (const r of rows) kids.set(r.ppid, [...(kids.get(r.ppid) || []), r.pid]);
    const tree = (pid) => (kids.get(pid) || []).flatMap((c) => [c, ...tree(c)]);
    resolve(rows.map((r) => {
      const a = r.args.match(new RegExp('(run-agent|bundled-review)\\.sh\\s+\\S+\\s+(' + KEY_SRC + ')\\s+\\S+'));
      return a ? { pid: r.pid, key: a[2], descendants: tree(r.pid) } : null;
    }).filter(Boolean));
  }));
}
