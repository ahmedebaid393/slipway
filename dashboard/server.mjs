#!/usr/bin/env node
// slipway-ui (the slipway dashboard): a local view of every /slipway ticket and every agent working on it, and the
// place where you review, comment on and approve intents, specs and plans.
//
// Security:
// - Listens on 127.0.0.1 only and rejects foreign Host headers (DNS rebinding).
// - GET requests only read. The ticket list and the review documents may be looked at without the token (a colleague
//   at your screen sees a view-only page); agent transcripts, screenshots, chats and terminals need the token too.
// - Writes (POST /api/comment, /api/gate, /api/run, /api/answer, /api/open, /api/my-tickets, /api/attach, /api/runtime,
//   /api/models) need all of:
//     1. the same Origin as this page,
//     2. an X-Slipway-Action header (a foreign page can't send it without a CORS preflight, which is never answered),
//     3. a JSON body,
//     4. the launch token: slipway-dashboard prints a link with ?t=<token>, the server swaps it for an HttpOnly,
//        SameSite=Strict cookie. The token lives only in this process's memory, so agents can't read it, and the
//        guard denies agents any call to the write API and any write to approvals.json / review comments.
// - What a write can do: comments in ~/.slipway/<KEY>/review/<doc>.json, decisions in ~/.slipway/<KEY>/approvals.json,
//   start / stop / resume a ticket's run (conductor.mjs: `/slipway <KEY>` through the Agent SDK, the guard applies),
//   and answer that run's questions and permission requests. Each is logged in the ticket's log.md.
// - The global emergency brake ~/.slipway/STOP has no button: it stays a file you create from a terminal.
// - Open in Cursor (POST /api/open) opens only a ticket's own worktree, ~/.slipway/<KEY>/ or one of its review documents.
// - In the background (every 30 s): the PR watch for tickets watched in slipway-ui (watcher.mjs) and Mac notifications
//   when something new needs you (notify.mjs; --no-notify turns them off).
// Usage: slipway-dashboard [--port 4370] [--no-notify] [--new-link] [--dev]
import http from 'node:http';
import fs from 'node:fs';
import path from 'node:path';
import os from 'node:os';
import crypto from 'node:crypto';
import { execFile } from 'node:child_process';
import { overview, agent, config } from './collect.mjs';
import * as conductor from './conductor.mjs';
import * as watcher from './watcher.mjs';
import * as notify from './notify.mjs';
import * as jira from './jira.mjs';
import * as term from './terminal.mjs';
import * as chats from './chats/index.mjs';
import { slipwayConfig } from './cursor.mjs';
import * as lock from './lock.mjs';
import { updateState, updateJson, readState } from './state.mjs';
import { WebSocketServer } from 'ws';
import { getDoc, addComment, editComment, decide, whoami, reviewSummary, saveImage, imageFile, IMAGE_MAX, TEST_HOME } from './docs.mjs';
import { KEY_RE, KEY_SRC, PROJECT } from './keys.mjs';

const arg = (name, dflt) => { const i = process.argv.indexOf(`--${name}`); return i > 0 ? process.argv[i + 1] : dflt; };
const PORT = +(arg('port', process.env.SLIPWAY_DASHBOARD_PORT || 4370));
const HERE = path.dirname(new URL(import.meta.url).pathname);
// The page is a Vue + PrimeVue app built by `npm run build` into dist/ (install.sh runs it; slipway-dashboard --dev
// rebuilds on every change). Every file under dist/ is served as it is, except index.html, which gets a fresh nonce.
const DIST = path.join(HERE, 'dist');
const MIME = { '.js': 'text/javascript', '.css': 'text/css', '.svg': 'image/svg+xml', '.png': 'image/png', '.woff2': 'font/woff2', '.woff': 'font/woff', '.ico': 'image/x-icon' };
function distFile(pathname) {
  let file;
  try { file = path.resolve(DIST, `.${decodeURIComponent(pathname)}`); } catch { return null; }
  if (!file.startsWith(`${DIST}${path.sep}`) || !MIME[path.extname(file)]) return null;
  try { return fs.statSync(file).isFile() ? [file, MIME[path.extname(file)]] : null; } catch { return null; }
}
const distFiles = (dir = DIST) => { try { return fs.readdirSync(dir, { withFileTypes: true }).flatMap((e) => (e.isDirectory() ? distFiles(path.join(dir, e.name)) : [path.join(dir, e.name)])); } catch { return []; } };
const NOT_BUILT = '<!doctype html><meta charset="utf-8"><title>slipway-ui</title><body style="font:16px system-ui;max-width:40rem;margin:4rem auto;padding:0 1rem"><h1>slipway-ui isn\'t built yet</h1><p>Run <code>npm ci &amp;&amp; npm run build</code> in <code>dashboard/</code> (install.sh does this), then reload.</p></body>';
const ALLOWED_HOSTS = new Set([`127.0.0.1:${PORT}`, `localhost:${PORT}`]);
const ALLOWED_ORIGINS = new Set([...ALLOWED_HOSTS].map((x) => `http://${x}`));
const NOTIFY = !process.argv.includes('--no-notify') && !TEST_HOME;
// The launch token: kept in ~/.slipway/.ui-token (mode 600) so a restart keeps the same link. Only you read it; the guard
// denies every agent tool any read or write of it. --new-link replaces it (every old link and cookie stops working).
function loadToken() {
  const f = path.join(os.homedir(), '.slipway', '.ui-token');
  if (!process.argv.includes('--new-link')) {
    try {
      const st = fs.statSync(f);
      const t = fs.readFileSync(f, 'utf8').trim();
      if ((st.mode & 0o077) === 0 && /^[\w-]{32}$/.test(t)) return t;
    } catch { /* none yet */ }
  }
  const t = crypto.randomBytes(24).toString('base64url');
  fs.mkdirSync(path.dirname(f), { recursive: true });
  fs.writeFileSync(f, `${t}\n`, { mode: 0o600 });
  fs.chmodSync(f, 0o600);
  return t;
}
const TOKEN = loadToken();
// What the page's code is: when it changes (slipway-dashboard --dev restarted us), the open page reloads itself.
const BUILD = crypto.createHash('sha1').update(distFiles().map((f) => { const st = fs.statSync(f); return `${f}:${st.size}:${st.mtimeMs}`; }).join('|')).digest('hex').slice(0, 12);
// Tests (a temporary HOME only) never start real agents: each run just says it started and ended.
if (TEST_HOME && process.env.SLIPWAY_UI_FAKE_RUNS) {
  conductor.setRunner(({ prompt, options }) => (async function* fakeRun() {
    yield { type: 'system', subtype: 'init', session_id: `fake-${Date.now()}` };
    if (process.env.SLIPWAY_UI_FAKE_RUNS === 'ask') { // the UI tests answer a question through the card
      const r = await options.canUseTool('AskUserQuestion', { questions: [{ question: 'Which response format?', header: 'Format', options: [{ label: 'JSON', description: 'version only' }, { label: 'JSON + env' }] }] }, {});
      yield { type: 'result', subtype: 'success', total_cost_usd: 0, result: `fake run answered: ${JSON.stringify(r.updatedInput?.answers || r.message)}` };
      return;
    }
    yield { type: 'result', subtype: 'success', total_cost_usd: 0, result: `fake run of ${prompt}` };
  }()));
}
if (TEST_HOME && process.env.SLIPWAY_UI_FAKE_RUNS) {
  // a ticket switched to Cursor in a test never starts the real agent CLI either
  conductor.setCursorRunner(({ prompt }) => (async function* fakeCursorRun() {
    yield { type: 'system', subtype: 'init', session_id: `fake-cursor-${Date.now()}` };
    yield { type: 'result', subtype: 'success', total_cost_usd: null, result: `fake Cursor run of ${prompt}` };
  }()), { model: () => 'fake-model' });
  jira.setCursor({ runtime: () => 'claude' });
  jira.setRunner(() => (async function* fakeJira() { yield { type: 'result', subtype: 'success', result: 'PROJ-9001\tStory\tTo Do\tDemo: a made-up ticket\nnot a ticket line\nPROJ-9002\tBug\tIn Progress\tDemo: another one' }; }()));
}
const COOKIE = 'slipway_ui';

const HEADERS = {
  'Content-Security-Policy': "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self' data:; base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
  'X-Content-Type-Options': 'nosniff', 'Referrer-Policy': 'no-referrer', 'Cache-Control': 'no-store', 'X-Frame-Options': 'DENY',
};

function send(res, code, type, body, extra = {}) {
  res.writeHead(code, { ...HEADERS, 'Content-Type': `${type}; charset=utf-8`, ...extra });
  res.end(body);
}
const json = (res, code, v, extra) => send(res, code, 'application/json', JSON.stringify(v), extra);

function cookieToken(req) {
  const m = String(req.headers.cookie || '').match(new RegExp(`(?:^|;\\s*)${COOKIE}=([\\w-]+)`));
  return m ? m[1] : '';
}
function sameToken(t) {
  const a = Buffer.from(String(t || '')); const b = Buffer.from(TOKEN);
  return a.length === b.length && crypto.timingSafeEqual(a, b);
}
const canWrite = (req) => sameToken(cookieToken(req));

// Every write: same origin, custom header, JSON, launch token. Then the body (max 16 KB) as JSON.
function readWrite(req, res, action) {
  return new Promise((resolve) => {
    if (!ALLOWED_ORIGINS.has(req.headers.origin || '') || req.headers['x-slipway-action'] !== action
      || !String(req.headers['content-type'] || '').startsWith('application/json')) { send(res, 403, 'text/plain', 'forbidden'); return resolve(null); }
    if (!canWrite(req)) { json(res, 401, { error: 'Open slipway from the Slipway app, or the link slipway-dashboard printed (it ends in ?t=…), to enable actions.' }); return resolve(null); }
    let body = '';
    req.on('data', (c) => { body += c; if (body.length > 16384) { req.destroy(); resolve(null); } });
    req.on('end', () => {
      try { resolve(JSON.parse(body || '{}')); } catch { json(res, 400, { error: 'bad JSON' }); resolve(null); }
    });
  });
}

// The overview with slipway-ui's own state per ticket: its run, and the watch schedule.
function overviewNow() {
  const ov = overview({ control: conductor.status });
  for (const t of ov.tickets) if (t.control) t.control.watch = watcher.status(t);
  ov.restartPending = restartPending;
  return ov;
}

// a coordinator run starts in your first configured repo
const runCwd = () => (TEST_HOME && process.env.SLIPWAY_UI_FAKE_RUNS ? os.homedir() : config().repos[0]?.path);

async function onRun(req, res) {
  const b = await readWrite(req, res, 'run'); if (!b) return;
  const key = String(b.key || '');
  if (/^SBX-/.test(key) && !fs.existsSync(path.join(os.homedir(), '.slipway', key, 'state.json'))) return json(res, 400, { error: 'sandbox tickets are made with dashboard/test/make-sandbox.sh' });
  // a sandbox ticket never has PRs: no fix-review, merge or watch for it, whatever the guard would say
  if (/^SBX-/.test(key) && b.op === 'start' && !['', 'status'].includes(String(b.sub || ''))) return json(res, 400, { error: 'sandbox tickets end after gate 2: they have no PRs to fix, watch or merge' });
  const cwd = runCwd();
  if (b.op === 'start') return json(res, 200, conductor.start(key, String(b.sub || ''), { cwd, reason: b.sub ? `${b.sub} from slipway-ui` : 'started by you in slipway-ui' }));
  if (b.op === 'stop') return json(res, 200, conductor.stop(key, await conductor.ticketProcesses()));
  if (b.op === 'resume') return json(res, 200, conductor.resume(key, { cwd }));
  if (b.op === 'unblock') {
    if (/^SBX-/.test(key)) return json(res, 400, { error: 'sandbox tickets end after gate 2' });
    return json(res, 200, conductor.unblock(key, { cwd }));
  }
  return json(res, 400, { error: 'op must be start, stop, resume or unblock' });
}

// Take a ticket's run lock away from whoever holds it (a terminal session that is gone quiet, a hung run). Only you.
async function onLockTakeover(req, res) {
  const b = await readWrite(req, res, 'lock-takeover'); if (!b) return;
  const key = String(b.key || '');
  if (!KEY_RE.test(key)) return json(res, 400, { error: 'bad ticket key' });
  if (conductor.status(key).run?.status === 'running') return json(res, 409, { error: key + ' has a slipway-ui run going: stop it first' });
  const was = lock.takeOver(key);
  conductor.logLine(key, 'took over the run lock' + (was ? ' from ' + was.owner : ' (nobody held it)'));
  return json(res, 200, { key, was: was ? was.owner : null });
}

// "Allow one more round": the only way past a round limit. Written to ~/.slipway/<KEY>/override.json, which no agent can
// write (the guard), and counted by slipway-rounds.sh.
const ROUND_KINDS = ['review', 'fixReview', 'ci', 'conflict'];
async function onOverride(req, res) {
  const b = await readWrite(req, res, 'override'); if (!b) return;
  const key = String(b.key || ''); const kind = String(b.kind || '');
  if (!KEY_RE.test(key)) return json(res, 400, { error: 'bad ticket key' });
  if (!ROUND_KINDS.includes(kind)) return json(res, 400, { error: 'kind must be one of ' + ROUND_KINDS.join(', ') });
  const next = updateJson(path.join(os.homedir(), '.slipway', key, 'override.json'), (cur) => ({ ...(cur || {}), [kind]: (Number(cur?.[kind]) || 0) + 1 }));
  conductor.logLine(key, 'allowed one more ' + kind + ' round (' + next[kind] + ' extra in total)');
  return json(res, 200, { key, override: next });
}

async function onAnswer(req, res) {
  const b = await readWrite(req, res, 'answer'); if (!b) return;
  return json(res, 200, conductor.answer(String(b.key || ''), String(b.id || ''), b));
}

const findCursor = () => [path.join(os.homedir(), '.local/bin/cursor'), '/usr/local/bin/cursor', '/opt/homebrew/bin/cursor', '/Applications/Cursor.app/Contents/Resources/app/bin/cursor'].find((c) => fs.existsSync(c));

// Open in Cursor: the ticket's worktree for a repo, its ~/.slipway folder, or one review document. Paths come from
// state.json and docList only, never from the request.
async function onOpen(req, res) {
  const b = await readWrite(req, res, 'open'); if (!b) return;
  if (b.what === 'chat') { // a Cursor chat: its workspace folder, or Cursor itself
    const c = await chats.chat(String(b.source || ''), String(b.id || ''));
    if (!c) return json(res, 404, { error: 'no such chat' });
    const folder = c.item.open?.folder || c.item.cwd;
    if (TEST_HOME) return json(res, 200, { opened: folder || 'Cursor', test: true });
    if (folder && fs.existsSync(folder)) { execFile(findCursor() || 'open', findCursor() ? [folder] : ['-a', 'Cursor', folder], { timeout: 15000 }, () => {}); return json(res, 200, { opened: folder.replace(os.homedir(), '~') }); }
    execFile('open', ['-a', 'Cursor'], { timeout: 15000 }, () => {});
    return json(res, 200, { opened: 'Cursor (this chat has no folder: find it in Cursor\'s chat history)' });
  }
  const key = String(b.key || '');
  if (!KEY_RE.test(key)) return json(res, 400, { error: 'bad ticket key' });
  const dir = path.join(os.homedir(), '.slipway', key);
  let target = null;
  if (b.what === 'folder') target = dir;
  else if (b.what === 'doc') {
    const doc = reviewSummary(key)?.docs?.find((d) => d.doc === b.doc);
    if (doc) target = path.join(dir, `${doc.doc}.md`);
  } else if (b.what === 'worktree') {
    let state = {};
    try { state = JSON.parse(fs.readFileSync(path.join(dir, 'state.json'), 'utf8')); } catch { /* none */ }
    const wt = state.work?.[String(b.repo || '')]?.worktree;
    const root = path.resolve(config().worktrees);
    if (wt && path.resolve(wt).startsWith(`${root}${path.sep}`)) target = path.resolve(wt);
  }
  if (!target || !fs.existsSync(target)) return json(res, 404, { error: 'nothing to open there' });
  if (TEST_HOME) return json(res, 200, { opened: target, test: true });
  const cursor = findCursor();
  if (!cursor) return json(res, 503, { error: 'the cursor command is not installed (Cursor → Command Palette → Install \'cursor\' command)' });
  execFile(cursor, b.what === 'doc' ? ['-r', target] : [target], { timeout: 15000 }, () => {});
  return json(res, 200, { opened: target.replace(os.homedir(), '~') });
}

// Which runtime runs the tickets (claude | cursor) and the model per tier, from slipway-config.sh; the CLIs on this Mac.
const onPath = (bin) => String(process.env.PATH || '').split(':').some((d) => d && fs.existsSync(path.join(d, bin)));
function runtimeInfo() {
  // models: what each tier resolves to; configured: what ~/.claude/slipway.json sets (the rest is a built-in default)
  let configured = {}; try { configured = JSON.parse(fs.readFileSync(path.join(os.homedir(), '.claude', 'slipway.json'), 'utf8')).models || {}; } catch { /* none */ }
  if (TEST_HOME) return { default: 'claude', available: { claude: true, cursor: true }, models: {}, configured, autoApprove: conductor.isAutoApprove() };
  const models = {};
  for (const rt of ['claude', 'cursor']) models[rt] = Object.fromEntries(['reason', 'code', 'fast'].map((t) => [t, slipwayConfig('slipway_resolve_model', t, rt)]));
  return { default: slipwayConfig('slipway_runtime'), available: { claude: onPath('claude'), cursor: onPath('agent') }, models, configured, autoApprove: conductor.isAutoApprove() };
}

// The runtime for every ticket (~/.claude/slipway.json) or one ticket (~/.slipway/<KEY>/state.json; null = the default).
// A ticket's state.json is also written by its agents, so not while a run is going.
async function onRuntime(req, res) {
  const b = await readWrite(req, res, 'runtime'); if (!b) return;
  const cfgFile = path.join(os.homedir(), '.claude', 'slipway.json');
  if (b.scope === 'global' && typeof b.autoApprove === 'boolean' && b.runtime === undefined) {
    updateJson(cfgFile, (cfg = {}) => ({ ...cfg, autoApprove: b.autoApprove }));
    console.log(new Date().toISOString() + ' auto-approve mode: ' + (b.autoApprove ? 'on' : 'off'));
    return json(res, 200, runtimeInfo());
  }
  const rt = b.runtime == null ? null : String(b.runtime);
  if (rt !== null && !['claude', 'cursor'].includes(rt)) return json(res, 400, { error: 'runtime must be claude or cursor' });
  if (b.scope === 'global') {
    if (!rt) return json(res, 400, { error: 'the default runtime must be claude or cursor' });
    updateJson(cfgFile, (cfg = {}) => ({ ...cfg, runtime: rt }));
    console.log(new Date().toISOString() + ' default runtime: ' + rt);
    return json(res, 200, runtimeInfo());
  }
  const key = String(b.key || '');
  if (!KEY_RE.test(key)) return json(res, 400, { error: 'bad ticket key' });
  if (conductor.status(key).run?.status === 'running') return json(res, 409, { error: key + ' has a run going: change its runtime when it has stopped' });
  if (!readState(key)) return json(res, 404, { error: key + ' has no state.json yet: it uses the default' });
  updateState(key, rt ? '.runtime = $rt' : 'del(.runtime)', rt ? { rt } : {});
  conductor.logLine(key, 'runtime ' + (rt || 'back to the default') + ' for this ticket');
  return json(res, 200, { key, runtime: rt });
}

// The models per tier, for every ticket (.models in ~/.claude/slipway.json) or one ticket (.models in its
// state.json): {claude: {reason, code, fast}, cursor: {…}}. An empty value removes it (back to the default, or for a
// ticket to every ticket's); reset removes them all. A ticket's state.json is also written by its agents, so not
// while a run is going.
const TIERS = ['reason', 'code', 'fast'];
const MODEL_ID = /^[\w.-]{1,80}(\[[\w.=,-]{1,120}\])?$/;
// Claude runs go to Anthropic (directly or through your gateway): Anthropic models only (same rule as slipway-config.sh)
const ANTHROPIC = /^((opus|sonnet|haiku)|claude-[\w.-]+)(\[1m\])?$/;
async function onModels(req, res) {
  const b = await readWrite(req, res, 'models'); if (!b) return;
  const merge = (cur) => {
    if (b.reset === true) return undefined;
    const out = JSON.parse(JSON.stringify(cur || {}));
    for (const rt of ['claude', 'cursor']) {
      for (const t of TIERS) {
        if (b.models?.[rt]?.[t] === undefined) continue;
        const v = String(b.models[rt][t] ?? '').trim();
        if (v && !MODEL_ID.test(v)) throw Object.assign(new Error('not a model id: ' + v.slice(0, 60)), { code: 400 });
        if (v && rt === 'claude' && !ANTHROPIC.test(v)) throw Object.assign(new Error('Claude runs on Anthropic models only: ' + v.slice(0, 60) + ' is not an Anthropic model (use opus, sonnet, haiku or a claude-... id, optionally [1m])'), { code: 400 });
        out[rt] ??= {};
        if (v) out[rt][t] = v; else delete out[rt][t];
      }
      if (out[rt] && !Object.keys(out[rt]).length) delete out[rt];
    }
    return Object.keys(out).length ? out : undefined;
  };
  if (b.scope === 'global') {
    let models;
    updateJson(path.join(os.homedir(), '.claude', 'slipway.json'), (cfg = {}) => {
      models = merge(cfg.models);
      const next = { ...cfg };
      if (models) next.models = models; else delete next.models;
      return next;
    });
    console.log(new Date().toISOString() + ' models for every ticket: ' + JSON.stringify(models || 'the defaults'));
    return json(res, 200, runtimeInfo());
  }
  const key = String(b.key || '');
  if (!KEY_RE.test(key)) return json(res, 400, { error: 'bad ticket key' });
  if (conductor.status(key).run?.status === 'running') return json(res, 409, { error: key + ' has a run going: change its models when it has stopped' });
  const state = readState(key);
  if (!state) return json(res, 404, { error: key + ' has no state.json yet: it uses the models of every ticket' });
  const models = merge(state.models);
  updateState(key, models ? '.models = $m' : 'del(.models)', models ? { m: models } : {});
  conductor.logLine(key, 'models for this ticket: ' + (models ? JSON.stringify(models) : 'the ones of every ticket'));
  return json(res, 200, { key, models: models || null });
}

// The model ids to suggest: Claude Code's aliases, and what `agent models` lists for your Cursor account (kept 1 h).
const CLAUDE_MODELS = ['opus[1m]', 'sonnet[1m]', 'haiku', 'opus', 'sonnet'];
let cursorModels = { at: 0, list: [] };
let cursorModelsInflight = null;
function modelList() {
  if (TEST_HOME || Date.now() - cursorModels.at < 3600e3) return Promise.resolve({ claude: CLAUDE_MODELS, cursor: cursorModels.list });
  if (!cursorModelsInflight) {
    cursorModelsInflight = new Promise((resolve) => execFile('agent', ['models'], { timeout: 20000, maxBuffer: 1 << 20 }, (err, out) => {
      cursorModelsInflight = null;
      const list = err ? [] : String(out).split('\n').map((l) => l.match(/^([\w.-]+) - /)?.[1]).filter(Boolean);
      if (list.length) cursorModels = { at: Date.now(), list };
      resolve({ claude: CLAUDE_MODELS, cursor: list.length ? list : cursorModels.list });
    }));
  }
  return cursorModelsInflight;
}

// Your open tickets for New ticket (jira.mjs: gh issue list, or one forced, read-only JQL search through your Atlassian MCP).
async function onMyTickets(req, res) {
  const b = await readWrite(req, res, 'tickets'); if (!b) return;
  try { return json(res, 200, { tickets: await jira.myTickets({ refresh: !!b.refresh }), jql: jira.query_() }); } catch (e) { return json(res, 502, { error: `Couldn't read your tickets: ${e.message}` }); }
}

// An image for a comment: the raw bytes, with the same checks as every other write.
function onAttach(req, res, url) {
  if (!ALLOWED_ORIGINS.has(req.headers.origin || '') || req.headers['x-slipway-action'] !== 'attach'
    || !/^image\/(png|jpeg|webp|gif)$/.test(String(req.headers['content-type'] || ''))) return send(res, 403, 'text/plain', 'forbidden');
  if (!canWrite(req)) return json(res, 401, { error: 'Open slipway from the Slipway app, or the link slipway-dashboard printed, to enable actions.' });
  const chunks = []; let size = 0; let tooBig = false;
  req.on('data', (c) => { size += c.length; if (size > IMAGE_MAX) { tooBig = true; req.destroy(); } else chunks.push(c); });
  req.on('close', () => { if (tooBig && !res.headersSent) json(res, 413, { error: `an image must be at most ${IMAGE_MAX / 1024 / 1024} MB` }); });
  req.on('end', () => {
    try { return json(res, 200, saveImage(url.searchParams.get('key') || '', Buffer.concat(chunks))); } catch (e) { return json(res, e.code >= 400 && e.code < 600 ? e.code : 500, { error: e.message }); }
  });
}

async function onComment(req, res) {
  const b = await readWrite(req, res, 'comment'); if (!b) return;
  const by = await whoami();
  if (!by) return json(res, 503, { error: 'cannot read your GitHub login (gh api user); is gh logged in?' });
  if (b.op === 'add') return json(res, 200, addComment(b.key, b.doc, b, by));
  if (b.op === 'edit' || b.op === 'delete') return json(res, 200, editComment(b.key, b.doc, b.id, b, by, b.op === 'delete'));
  return json(res, 400, { error: 'op must be add, edit or delete' });
}

async function onGate(req, res) {
  const b = await readWrite(req, res, 'gate'); if (!b) return;
  const entry = decide(b.key, b.gate, b.decision, b.seen, await whoami(), b.note);
  console.log(`${entry.at} ${b.key} ${b.gate} gate: ${entry.decision} by ${entry.by}`);
  // the workflow continues by itself: the router reads the decision through gate-check.sh
  let continued = null;
  try { continued = conductor.startOrQueue(b.key, '', { cwd: runCwd(), reason: `after your ${b.gate === 'ticket' ? 'gate 1' : 'gate 2'} decision` }); } catch (e) { continued = { error: e.message }; }
  return json(res, 200, { ...entry, continued });
}

const server = http.createServer(async (req, res) => {
  try {
    if (!ALLOWED_HOSTS.has(req.headers.host || '')) return send(res, 403, 'text/plain', 'forbidden host');
    const url = new URL(req.url, `http://${req.headers.host}`);
    if (req.method === 'POST') {
      if (url.pathname === '/api/run') return await onRun(req, res);
      if (url.pathname === '/api/answer') return await onAnswer(req, res);
      if (url.pathname === '/api/comment') return await onComment(req, res);
      if (url.pathname === '/api/gate') return await onGate(req, res);
      if (url.pathname === '/api/lock-takeover') return await onLockTakeover(req, res);
      if (url.pathname === '/api/override') return await onOverride(req, res);
      if (url.pathname === '/api/open') return await onOpen(req, res);
      if (url.pathname === '/api/attach') return onAttach(req, res, url);
      if (url.pathname === '/api/my-tickets') return await onMyTickets(req, res);
      if (url.pathname === '/api/runtime') return await onRuntime(req, res);
      if (url.pathname === '/api/models') return await onModels(req, res);
      return send(res, 405, 'text/plain', 'not allowed');
    }
    if (req.method !== 'GET') return send(res, 405, 'text/plain', 'not allowed');
    if (url.pathname === '/' && url.searchParams.has('t')) {
      // the launch link: swap the token for a cookie, then drop it from the address bar
      if (!sameToken(url.searchParams.get('t'))) return send(res, 403, 'text/plain', 'This link is from an earlier slipway-dashboard run. Use the link it printed this time.');
      // r = the page to return to (only a slipway-ui route like #/PROJ-1/review/refined)
      const back = new RegExp('^#/(' + KEY_SRC + '(/[\\w-]+){0,2})?$').test(url.searchParams.get('r') || '') ? url.searchParams.get('r') : '';
      return send(res, 302, 'text/plain', '', { Location: `/${back}`, 'Set-Cookie': `${COOKIE}=${TOKEN}; HttpOnly; SameSite=Strict; Path=/` });
    }
    if (url.pathname === '/') {
      // a fresh nonce per page: the only inline <style> allowed is one carrying it (the terminal's renderer needs it)
      const nonce = crypto.randomBytes(16).toString('base64');
      let html;
      try { html = fs.readFileSync(path.join(DIST, 'index.html'), 'utf8'); } catch { return send(res, 503, 'text/html', NOT_BUILT); }
      html = html.replace(/<meta name="slipway-nonce" content="[^"]*"\s*\/?>/, `<meta name="slipway-nonce" content="${nonce}">`);
      return send(res, 200, 'text/html', html, { 'Content-Security-Policy': HEADERS['Content-Security-Policy'].replace("style-src 'self'", `style-src 'self' 'nonce-${nonce}'`) });
    }
    const asset = distFile(url.pathname);
    if (asset) return send(res, 200, asset[1], fs.readFileSync(asset[0]));
    // chats are private: only with the launch link (a colleague looking at a view-only page sees none)
    if (url.pathname === '/api/chats') return canWrite(req) ? json(res, 200, await chats.listAll()) : json(res, 401, { error: 'Open the launch link to see your chats.' });
    if (url.pathname === '/api/chat') {
      if (!canWrite(req)) return json(res, 401, { error: 'Open the launch link to see your chats.' });
      const c = await chats.chat(url.searchParams.get('source') || '', url.searchParams.get('id') || '');
      return c ? json(res, 200, c) : json(res, 404, { error: 'no such chat' });
    }
    if (url.pathname === '/api/model-list') return canWrite(req) ? json(res, 200, await modelList()) : json(res, 401, { error: 'Open the launch link to change models.' });
    if (url.pathname === '/api/terms') return canWrite(req) ? json(res, 200, { terms: term.list(), max: term.MAX }) : json(res, 401, { error: 'Open the launch link to use terminals.' });
    if (url.pathname === '/api/session') {
      const cfg = config();
      return json(res, 200, {
        canWrite: canWrite(req), login: canWrite(req) ? await whoami() : null, macNotify: NOTIFY, runtime: runtimeInfo(), restartPending, project: PROJECT,
        tracker: cfg.tracker, targets: cfg.targets, mergeTarget: cfg.mergeTarget, repos: cfg.repos.map((r) => r.name),
      });
    }
    if (url.pathname === '/api/overview') return json(res, 200, { ...overviewNow(), build: BUILD });
    if (url.pathname === '/api/attachment') {
      if (!canWrite(req)) return json(res, 401, { error: 'Open the launch link to see screenshots.' });
      let img = null; try { img = imageFile(url.searchParams.get('key') || '', url.searchParams.get('id') || ''); } catch { /* bad key */ }
      if (!img) return send(res, 404, 'text/plain', 'not found');
      return send(res, 200, img.type, fs.readFileSync(img.file), { 'Cache-Control': 'private, max-age=86400, immutable', 'Content-Disposition': 'inline' });
    }
    if (url.pathname === '/api/docs') return json(res, 200, reviewSummary(url.searchParams.get('key') || ''));
    if (url.pathname === '/api/doc') {
      const d = getDoc(url.searchParams.get('key') || '', url.searchParams.get('doc') || '', url.searchParams.get('v'), url.searchParams.get('compare') === '1');
      const etag = `"${crypto.createHash('sha1').update(JSON.stringify(d)).digest('hex').slice(0, 20)}"`;
      if (req.headers['if-none-match'] === etag) { res.writeHead(304, { ...HEADERS, ETag: etag }); return res.end(); }
      return json(res, 200, d, { ETag: etag });
    }
    if (url.pathname === '/api/agent') {
      if (!canWrite(req)) return json(res, 401, { error: 'Open the launch link to read agent transcripts.' });
      const a = agent(url.searchParams.get('id') || '');
      if (!a) return json(res, 404, { error: 'unknown agent' });
      const etag = `"${a.total}-${a.lastAt}-${a.counts.errors}-${a.counts.tools}"`;
      if (req.headers['if-none-match'] === etag) { res.writeHead(304, { ...HEADERS, ETag: etag }); return res.end(); }
      return json(res, 200, a, { ETag: etag });
    }
    return send(res, 404, 'text/plain', 'not found');
  } catch (e) {
    if (!res.headersSent) return json(res, e.code >= 400 && e.code < 600 ? e.code : 500, { error: String(e.message) });
    return res.end();
  }
});

// Terminals: a WebSocket on /api/term, only for the launch link (same Host, same Origin, the token cookie, and the
// slipway-term subprotocol, which a foreign page can't make a browser send without the other three anyway).
const wss = new WebSocketServer({ noServer: true, maxPayload: 256 * 1024, handleProtocols: (p) => (p.has('slipway-term') ? 'slipway-term' : false) });
server.on('upgrade', (req, socket, head) => {
  const refuse = (code, why) => { socket.write(`HTTP/1.1 ${code} ${why}\r\nConnection: close\r\n\r\n`); socket.destroy(); };
  let url; try { url = new URL(req.url, 'http://x'); } catch { return refuse(400, 'Bad Request'); }
  if (url.pathname !== '/api/term') return refuse(404, 'Not Found');
  if (!ALLOWED_HOSTS.has(req.headers.host || '') || !ALLOWED_ORIGINS.has(req.headers.origin || '')) return refuse(403, 'Forbidden');
  if (!canWrite(req)) return refuse(401, 'Unauthorized');
  if (!String(req.headers['sec-websocket-protocol'] || '').split(',').map((s) => s.trim()).includes('slipway-term')) return refuse(403, 'Forbidden');
  wss.handleUpgrade(req, socket, head, (ws) => term.attach(ws));
});
process.on('exit', () => term.killAll());

// Shutting down (SIGTERM from launchd or --dev, SIGINT, an uncaught exception): abort the runs, stop their headless
// agents and free the locks first, so nothing keeps working with nobody watching and no lock is left behind.
let restartPending = false; // SIGUSR2 (slipway-dashboard --dev): restart as soon as no run is going
let shuttingDown = false;
async function gracefulExit(code) {
  if (shuttingDown) return;
  shuttingDown = true;
  try { await conductor.shutdown(await conductor.ticketProcesses()); } catch (e) { console.error('slipway-ui shutdown: ' + e.message); }
  term.killAll();
  process.exit(code);
}
for (const sig of ['SIGINT', 'SIGTERM']) process.on(sig, () => { gracefulExit(0); });
process.on('SIGUSR2', () => { restartPending = true; console.log('slipway-ui: restart requested; waiting for the runs to finish'); });
setInterval(() => { if (restartPending && conductor.activeCount() === 0) gracefulExit(0); }, 2000).unref();
const crashLog = (kind, e) => {
  const line = new Date().toISOString() + ' ' + kind + ': ' + String(e?.stack || e);
  console.error(line);
  if (!process.env.SLIPWAY_UI_SERVICE) { try { fs.mkdirSync(path.join(os.homedir(), '.slipway', 'logs'), { recursive: true }); fs.appendFileSync(path.join(os.homedir(), '.slipway', 'logs', 'dashboard.log'), line + '\n'); } catch { /* best effort */ } }
};
process.on('unhandledRejection', (e) => crashLog('unhandledRejection', e));
process.on('uncaughtException', (e) => { crashLog('uncaughtException', e); gracefulExit(1); });

server.on('error', (e) => {
  console.error(e.code === 'EADDRINUSE' ? `slipway-dashboard: port ${PORT} is busy (already running? use --port)` : `slipway-dashboard: ${e.message}`);
  process.exit(1);
});
// What the watch does by itself, without an agent run (watcher.mjs decides when).
const watchDeps = {
  startRun: (k) => conductor.start(k, 'watch-tick', { cwd: runCwd(), reason: 'PR watch tick' }),
  log: (k, text) => conductor.logLine(k, text),
  stopWatch: (key, why) => {
    updateState(key, '.watch.cron = null | .watch.stoppedAt = $now | .watch.stopReason = $why', { why });
    conductor.logLine(key, 'watch stopped: ' + why);
    if (NOTIFY) notify.show({ title: 'slipway-ui \u00b7 ' + key, text: 'PR watch stopped: ' + why });
  },
  mainClosed: (key, st) => {
    const merged = st === 'MERGED';
    const target = config().mergeTarget;
    updateState(key, (merged ? '.stage = "merged" | ' : '') + '.watch.cron = null | .watch.stoppedAt = $now | .watch.stopReason = $why', { why: `the PR to ${target} is ` + String(st).toLowerCase() });
    conductor.logLine(key, `the PR to ${target} is ` + String(st).toLowerCase() + '; watch stopped');
    if (NOTIFY) notify.show({ title: 'slipway-ui \u00b7 ' + key, text: merged ? `PR to ${target} merged: any deployment and Done are yours` : `PR to ${target} closed` });
  },
};

// Every 30 s: due PR-watch ticks, and a notification for whatever newly needs you.
let seen = null;
let backgroundBusy = false;
// metrics.json of a ticket at in-review or merged, recomputed by slipway-metrics.sh when its log is newer (at most every 5 min)
const metricsAt = new Map();
const METRICS_SH = path.join(path.dirname(new URL(import.meta.url).pathname), '../skills/slipway/scripts/slipway-metrics.sh');
function refreshMetrics(tickets) {
  for (const t of tickets) {
    if (t.stage !== 'in-review' && t.stage !== 'merged') continue;
    if (Date.now() - (metricsAt.get(t.key) || 0) < 300e3) continue;
    const dir = path.join(os.homedir(), '.slipway', t.key);
    let fresh = false;
    try { fresh = fs.statSync(path.join(dir, 'metrics.json')).mtimeMs >= fs.statSync(path.join(dir, 'log.md')).mtimeMs; } catch { /* no metrics yet */ }
    metricsAt.set(t.key, Date.now());
    if (!fresh) execFile(METRICS_SH, [t.key], { timeout: 30000, env: process.env }, () => {});
  }
}

async function background() {
  if (backgroundBusy) return;
  backgroundBusy = true;
  try {
    const ov = overviewNow();
    for (const key of await watcher.pass(ov.tickets, watchDeps, { stopAll: ov.stop })) {
      console.log(new Date().toISOString() + ' ' + key + ' watch tick started');
    }
    refreshMetrics(ov.tickets);
    const d = notify.diff(seen, ov.tickets);
    seen = d.ids;
    if (NOTIFY) for (const n of notify.lines(d.fresh)) notify.show(n);
  } catch (e) { console.error('slipway-ui background: ' + e.message); } finally { backgroundBusy = false; }
}

server.listen(PORT, '127.0.0.1', () => {
  overview(); // warm the caches (git, gh, transcripts)
  whoami();
  modelList(); // warm Cursor's `agent models` cache so the Models dialog opens immediately
  setTimeout(background, 5000);
  setInterval(background, 30e3).unref();
  if (process.env.SLIPWAY_UI_RESTARTED) { console.log(`slipway-ui: restarted with the new code (same link)`); return; }
  // under the LaunchAgent stdout goes to a log file: keep the token out of it (Slipway.app / `slipway-dashboard open` read it)
  console.log(`slipway-ui: http://127.0.0.1:${PORT}/${process.env.SLIPWAY_UI_SERVICE ? '' : `?t=${TOKEN}`}`);
  console.log('  Open this link to review and approve. Without ?t=… the page is view-only. Ctrl+C stops it.');
});
