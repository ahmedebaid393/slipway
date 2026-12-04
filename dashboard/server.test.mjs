// End-to-end test of slipway-ui's review and approval, against its own server: a temporary HOME, a free port and a
// fresh sandbox ticket (SBX-1). It never touches your ~/.slipway or your running slipway-ui.
// Run: node --test dashboard/*.test.mjs
import { test, before, after } from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { spawn, execFileSync } from 'node:child_process';
import http from 'node:http';

const HERE = path.dirname(new URL(import.meta.url).pathname);
const HOME = fs.mkdtempSync(path.join(os.tmpdir(), 'slipway-ui-e2e-'));
const PORT = 47000 + Math.floor(Math.random() * 2000);
const BASE = `http://127.0.0.1:${PORT}`;
const D = path.join(HOME, '.slipway', 'SBX-1');
const env = { ...process.env, HOME, SLIPWAY_UI_TEST_LOGIN: 'test-reviewer', SLIPWAY_UI_FAKE_RUNS: '1' };
const gateCheck = () => JSON.parse(execFileSync('bash', [path.join(HERE, '../skills/slipway/scripts/gate-check.sh'), 'SBX-1', 'ticket'], { env }).toString());
let server; let token; let cookie;

before(async () => {
  execFileSync('bash', [path.join(HERE, 'test/make-sandbox.sh'), '1'], { env });
  server = spawn(process.execPath, [path.join(HERE, 'server.mjs'), '--port', String(PORT)], { env, stdio: ['ignore', 'pipe', 'pipe'] });
  token = await new Promise((resolve, reject) => {
    let out = '';
    server.stdout.on('data', (c) => { out += c; const m = out.match(/\?t=([\w-]+)/); if (m) resolve(m[1]); });
    server.on('exit', (c) => reject(new Error(`server exited ${c}`)));
    setTimeout(() => reject(new Error('server did not start')), 15000);
  });
});
after(() => { server?.kill(); fs.rmSync(HOME, { recursive: true, force: true }); });

const get = async (p) => (await fetch(`${BASE}${p}`, { headers: cookie ? { Cookie: cookie } : {} })).json();
async function post(p, action, body, extra = {}) {
  const r = await fetch(`${BASE}${p}`, { method: 'POST', headers: { 'Content-Type': 'application/json', Origin: BASE, 'X-Slipway-Action': action, ...(cookie ? { Cookie: cookie } : {}), ...extra }, body: JSON.stringify(body) });
  return { status: r.status, json: await r.json().catch(() => ({})) };
}
const seen = async () => ({ refined: (await get('/api/doc?key=SBX-1&doc=refined')).latest, spec: (await get('/api/doc?key=SBX-1&doc=spec')).latest });

test('the launch link sets the cookie and returns to the page; other links are refused', async () => {
  const bad = await fetch(`${BASE}/?t=nope`, { redirect: 'manual' });
  assert.equal(bad.status, 403);
  const r = await fetch(`${BASE}/?t=${token}&r=${encodeURIComponent('#/SBX-1/review/refined')}`, { redirect: 'manual' });
  assert.equal(r.status, 302);
  assert.equal(r.headers.get('location'), '/#/SBX-1/review/refined');
  assert.match(r.headers.get('set-cookie'), /HttpOnly; SameSite=Strict/);
  cookie = r.headers.get('set-cookie').split(';')[0];
  const evil = await fetch(`${BASE}/?t=${token}&r=${encodeURIComponent('//evil.example')}`, { redirect: 'manual' });
  assert.equal(evil.headers.get('location'), '/');
  assert.equal((await get('/api/session')).canWrite, true);
});

test('writes need the token, our origin and the action header', async () => {
  const saved = cookie; cookie = null;
  assert.equal((await post('/api/comment', 'comment', { op: 'add', key: 'SBX-1', doc: 'refined', blockId: null, kind: 'change', text: 'x' })).status, 401);
  cookie = saved;
  assert.equal((await post('/api/comment', 'comment', {}, { Origin: 'https://evil.example' })).status, 403);
  assert.equal((await post('/api/comment', 'gate', {})).status, 403);
  const status = await new Promise((resolve) => http.get({ host: '127.0.0.1', port: PORT, path: '/api/overview', headers: { Host: 'evil.example' } }, (res) => { res.resume(); resolve(res.statusCode); }));
  assert.equal(status, 403, 'a foreign Host header (DNS rebinding) is refused');
});

test('the runtime: the default in slipway.json, one ticket\'s in its state.json, only claude or cursor, only with the token', async () => {
  const saved = cookie; cookie = null;
  assert.equal((await post('/api/runtime', 'runtime', { scope: 'global', runtime: 'cursor' })).status, 401);
  cookie = saved;
  assert.equal((await post('/api/runtime', 'runtime', { scope: 'global', runtime: 'gpt' })).status, 400);
  assert.equal((await post('/api/runtime', 'runtime', { scope: 'global', runtime: 'cursor' })).status, 200);
  assert.equal(JSON.parse(fs.readFileSync(path.join(HOME, '.claude/slipway.json'), 'utf8')).runtime, 'cursor');
  assert.equal((await post('/api/runtime', 'runtime', { scope: 'global', runtime: 'claude' })).status, 200);
  assert.equal((await post('/api/runtime', 'runtime', { scope: 'ticket', key: 'SBX-1', runtime: 'cursor' })).status, 200);
  assert.equal(JSON.parse(fs.readFileSync(path.join(D, 'state.json'), 'utf8')).runtime, 'cursor');
  assert.equal((await get('/api/overview')).tickets.find((x) => x.key === 'SBX-1').runtime, 'cursor');
  assert.equal((await post('/api/runtime', 'runtime', { scope: 'ticket', key: 'SBX-1', runtime: null })).status, 200);
  assert.equal(JSON.parse(fs.readFileSync(path.join(D, 'state.json'), 'utf8')).runtime, undefined);
  assert.equal((await post('/api/runtime', 'runtime', { scope: 'ticket', key: '../x', runtime: 'cursor' })).status, 400);
  assert.match(fs.readFileSync(path.join(D, 'log.md'), 'utf8'), /runtime cursor for this ticket[\s\S]*runtime back to the default/);
});

test('models: every ticket\'s in slipway.json, one ticket\'s in its state.json; Claude only takes Anthropic models', async () => {
  const cfg = () => JSON.parse(fs.readFileSync(path.join(HOME, '.claude/slipway.json'), 'utf8'));
  const saved = cookie; cookie = null;
  assert.equal((await post('/api/models', 'models', { scope: 'global', models: { cursor: { code: 'composer-2.5' } } })).status, 401);
  cookie = saved;
  const bad = await post('/api/models', 'models', { scope: 'global', models: { claude: { code: 'gemini-4-carbon' } } });
  assert.equal(bad.status, 400); assert.match(bad.json.error, /not an Anthropic model/);
  assert.equal((await post('/api/models', 'models', { scope: 'global', models: { cursor: { code: 'x; rm -rf ~' } } })).status, 400);
  assert.equal((await post('/api/models', 'models', { scope: 'global', models: { claude: { reason: 'claude-opus-5-5[1m]' }, cursor: { code: 'gemini-4-carbon[context=1m,reasoning_effort=medium]' } } })).status, 200);
  assert.deepEqual(cfg().models, { claude: { reason: 'claude-opus-5-5[1m]' }, cursor: { code: 'gemini-4-carbon[context=1m,reasoning_effort=medium]' } });
  assert.equal((await post('/api/models', 'models', { scope: 'global', models: { claude: { reason: '' } } })).status, 200);
  assert.deepEqual(cfg().models, { cursor: { code: 'gemini-4-carbon[context=1m,reasoning_effort=medium]' } }, 'empty removes it');
  assert.equal((await post('/api/models', 'models', { scope: 'global', reset: true })).status, 200);
  assert.equal(cfg().models, undefined);
  assert.equal((await post('/api/models', 'models', { scope: 'ticket', key: 'SBX-1', models: { cursor: { fast: 'composer-2.5-fast' } } })).status, 200);
  assert.deepEqual(JSON.parse(fs.readFileSync(path.join(D, 'state.json'), 'utf8')).models, { cursor: { fast: 'composer-2.5-fast' } });
  assert.deepEqual((await get('/api/overview')).tickets.find((x) => x.key === 'SBX-1').models, { cursor: { fast: 'composer-2.5-fast' } });
  assert.equal((await post('/api/models', 'models', { scope: 'ticket', key: 'SBX-1', reset: true })).status, 200);
  assert.equal(JSON.parse(fs.readFileSync(path.join(D, 'state.json'), 'utf8')).models, undefined);
  assert.equal((await get('/api/model-list')).claude.every((m) => /^(opus|sonnet|haiku)/.test(m)), true);
});

test('a newly started ticket appears before intake writes state.json', async () => {
  const r = await post('/api/run', 'run', { key: 'PROJ-9999', op: 'start', sub: '' });
  assert.equal(r.status, 200);
  const ov = await get('/api/overview');
  const t = ov.tickets.find((x) => x.key === 'PROJ-9999');
  assert.ok(t, 'ticket without state.json still shows up');
  assert.equal(t.stage, 'intake');
  assert.ok(t.control?.run);
});

test('the sandbox ticket shows up as a sandbox with a "ready for your review" card', async () => {
  const o = await get('/api/overview');
  const t = o.tickets.find((x) => x.key === 'SBX-1');
  assert.equal(t.sandbox, true);
  assert.ok(o.attention.some((i) => i.key === 'SBX-1' && i.review && /ready for your review/.test(i.title)));
  assert.ok(t.attention.every((i) => i.key === 'SBX-1'), 'per-ticket attention items carry key so actions render on the ticket page');
  assert.equal(gateCheck().status, 'waiting');
});

test('full review cycle: comment → request changes → agent revises and replies → diff → approve → stale after an edit', async () => {
  const d1 = await get('/api/doc?key=SBX-1&doc=refined');
  const ac = d1.blocks.find((b) => b.type === 'item' && b.text.includes('returns 200'));
  const c1 = (await post('/api/comment', 'comment', { op: 'add', key: 'SBX-1', doc: 'refined', blockId: ac.id, kind: 'change', text: 'Also return the environment name.' })).json;
  const c2 = (await post('/api/comment', 'comment', { op: 'add', key: 'SBX-1', doc: 'refined', blockId: null, kind: 'question', text: 'Do we need the cache at all?' })).json;
  assert.ok(c1.id && c2.id);
  assert.equal((await post('/api/gate', 'gate', { key: 'SBX-1', gate: 'ticket', decision: 'approve', seen: { refined: 0, spec: 1 } })).status, 409, 'stale view is refused');
  const ch = await post('/api/gate', 'gate', { key: 'SBX-1', gate: 'ticket', decision: 'changes', seen: await seen() });
  assert.equal(ch.status, 200);
  const gc = gateCheck();
  assert.equal(gc.status, 'changes');
  assert.deepEqual(gc.comments.map((c) => c.id).sort(), [c1.id, c2.id].sort());

  // what the agent does on --revise (skills/slipway/SKILL.md "Answering comments"), with ordinary file writes
  const refined = path.join(D, 'refined.md');
  fs.writeFileSync(refined, fs.readFileSync(refined, 'utf8').replace('returns 200 with `{ "version": "x.y.z" }`', 'returns 200 with `{ "version": "x.y.z", "env": "dev" }`'));
  fs.writeFileSync(path.join(D, 'review', 'refined.replies.json'), JSON.stringify({
    [c1.id]: { status: 'addressed', reply: 'AC1 now includes env.', at: new Date().toISOString() },
    [c2.id]: { status: 'declined', reply: 'Yes: AC3 asks for it.', at: new Date().toISOString() },
  }));
  await new Promise((r) => setTimeout(r, 1100));
  fs.writeFileSync(path.join(D, 'pending.json'), JSON.stringify({ type: 'gate', gate: 'ticket', docs: ['refined.md', 'spec.md'], at: new Date().toISOString() }));

  const d2 = await get('/api/doc?key=SBX-1&doc=refined&compare=1');
  assert.equal(d2.latest, 2);
  assert.equal(d2.gateState.waiting, true);
  assert.ok(d2.diff.some((o) => o.op === 'add' && o.words?.some(([m, w]) => m && /env/.test(w))));
  const st = Object.fromEntries(d2.comments.map((c) => [c.id, [c.status, c.anchor]]));
  assert.deepEqual(st[c1.id], ['addressed', 'moved']);
  assert.deepEqual(st[c2.id], ['declined', 'general']);
  assert.equal(gateCheck().status, 'waiting');

  const ok = await post('/api/gate', 'gate', { key: 'SBX-1', gate: 'ticket', decision: 'approve', seen: await seen(), note: 'fine' });
  assert.equal(ok.status, 200);
  assert.deepEqual(ok.json.versions, { refined: 2, spec: 1 });
  assert.equal(gateCheck().status, 'approved');
  assert.match(fs.readFileSync(path.join(D, 'log.md'), 'utf8'), /slipway-ui: Gate 1 \(intent\) approved by test-reviewer; refined v2, spec v1/);
  assert.equal(ok.json.continued?.prompt, '/slipway SBX-1', 'approving continues the workflow by itself');
  await new Promise((r) => setTimeout(r, 300));
  assert.match(fs.readFileSync(path.join(D, 'log.md'), 'utf8'), /slipway-ui: run started: \/slipway SBX-1 \(after your gate 1 decision\)/);

  fs.appendFileSync(path.join(D, 'spec.md'), '\n- late edit\n');
  assert.equal(gateCheck().status, 'stale');
});

test('your comments can only be changed by you, and not after the agent answered', async () => {
  const d = await get('/api/doc?key=SBX-1&doc=refined');
  const answered = d.comments.find((c) => c.status === 'addressed');
  assert.equal((await post('/api/comment', 'comment', { op: 'edit', key: 'SBX-1', doc: 'refined', id: answered.id, text: 'changed' })).status, 409);
});

test('Open in Cursor opens only the ticket folder, its review documents and its own worktree', async () => {
  const folder = await post('/api/open', 'open', { key: 'SBX-1', what: 'folder' });
  assert.equal(folder.status, 200); assert.equal(folder.json.opened, D); assert.equal(folder.json.test, true, 'tests never start Cursor');
  assert.equal((await post('/api/open', 'open', { key: 'SBX-1', what: 'doc', doc: 'refined' })).json.opened, path.join(D, 'refined.md'));
  assert.equal((await post('/api/open', 'open', { key: 'SBX-1', what: 'doc', doc: '../../etc/passwd' })).status, 404);
  const st = JSON.parse(fs.readFileSync(path.join(D, 'state.json'), 'utf8'));
  st.work = { backend: { worktree: '/etc' } }; // not under the worktrees root
  fs.writeFileSync(path.join(D, 'state.json'), JSON.stringify(st));
  assert.equal((await post('/api/open', 'open', { key: 'SBX-1', what: 'worktree', repo: 'backend' })).status, 404);
  assert.equal((await post('/api/open', 'open', { key: '../x', what: 'folder' })).status, 400);
  assert.equal((await post('/api/open', 'run', { key: 'SBX-1', what: 'folder' })).status, 403, 'needs its own action header');
});

test('My tickets keeps only well-formed PROJ lines from the Jira answer', async () => {
  const r = await post('/api/my-tickets', 'tickets', {});
  assert.equal(r.status, 200);
  assert.deepEqual(r.json.tickets.map((t) => t.key), ['PROJ-9001', 'PROJ-9002']);
  assert.equal(r.json.tickets[1].status, 'In Progress');
  assert.equal((await post('/api/my-tickets', 'open', {})).status, 403);
});

test('images on comments: upload with the token, view as an image, never an SVG or a disguised file', async () => {
  const PNG = Buffer.concat([Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]), Buffer.from('fake image body')]);
  const up = (body, type, extra = {}) => fetch(`${BASE}/api/attach?key=SBX-1`, { method: 'POST', headers: { 'Content-Type': type, Origin: BASE, 'X-Slipway-Action': 'attach', Cookie: cookie, ...extra }, body });
  const ok = await up(PNG, 'image/png');
  assert.equal(ok.status, 200);
  const { id } = await ok.json();
  assert.equal((await fetch(`${BASE}/api/attachment?key=SBX-1&id=${id}`)).status, 401, 'screenshots need the launch link');
  const img = await fetch(`${BASE}/api/attachment?key=SBX-1&id=${id}`, { headers: { Cookie: cookie } });
  assert.equal(img.headers.get('content-type'), 'image/png; charset=utf-8');
  assert.equal(img.headers.get('x-content-type-options'), 'nosniff');
  assert.equal((await up(Buffer.from('<svg onload="alert(1)"/>'), 'image/svg+xml')).status, 403, 'SVG is not an accepted type');
  assert.equal((await up(Buffer.from('<svg onload="alert(1)"/>'), 'image/png')).status, 415, 'the bytes decide, not the header');
  assert.equal((await up(PNG, 'image/png', { Cookie: '' })).status, 401);
  assert.equal((await up(PNG, 'image/png', { Origin: 'https://evil.example' })).status, 403);
  const c = await post('/api/comment', 'comment', { op: 'add', key: 'SBX-1', doc: 'refined', blockId: null, kind: 'change', text: 'see the screenshot', attachments: [id] });
  assert.equal(c.status, 200); assert.deepEqual(c.json.attachments, [id]);
  assert.equal((await fetch(`${BASE}/api/attachment?key=SBX-1&id=..%2Fstate.json`, { headers: { Cookie: cookie } })).status, 404);
});

test('agent transcripts need the launch link; the ticket list and documents stay view-only', async () => {
  assert.equal((await fetch(`${BASE}/api/agent?id=anything`)).status, 401);
  assert.equal((await fetch(`${BASE}/api/agent?id=anything`, { headers: { Cookie: cookie } })).status, 404, 'with the token it is just an unknown agent');
  assert.equal((await fetch(`${BASE}/api/overview`)).status, 200);
  assert.equal((await fetch(`${BASE}/api/docs?key=SBX-1`)).status, 200);
});

test('Take over removes a ticket\'s run lock; Allow one more round writes the override; both need the token', async () => {
  const lockFile = path.join(D, 'run.lock');
  fs.writeFileSync(lockFile, JSON.stringify({ owner: `term:${process.pid}`, pid: process.pid, startedAt: new Date().toISOString(), heartbeat: new Date().toISOString(), what: '/slipway SBX-1' }) + '\n');
  const saved = cookie; cookie = null;
  assert.equal((await post('/api/lock-takeover', 'lock-takeover', { key: 'SBX-1' })).status, 401);
  assert.equal((await post('/api/override', 'override', { key: 'SBX-1', kind: 'review' })).status, 401);
  cookie = saved;
  assert.equal((await post('/api/lock-takeover', 'lock-takeover', { key: 'SBX-1' })).json.was, `term:${process.pid}`);
  assert.equal(fs.existsSync(lockFile), false);
  assert.equal((await post('/api/override', 'override', { key: 'SBX-1', kind: 'nonsense' })).status, 400);
  await post('/api/override', 'override', { key: 'SBX-1', kind: 'review' });
  const o = await post('/api/override', 'override', { key: 'SBX-1', kind: 'review' });
  assert.deepEqual(o.json.override, { review: 2 });
  assert.deepEqual(JSON.parse(fs.readFileSync(path.join(D, 'override.json'), 'utf8')), { review: 2 });
  assert.match(fs.readFileSync(path.join(D, 'log.md'), 'utf8'), /allowed one more review round/);
});

test('terminals: a real shell for the launch link only, re-attachable, at most 6', async () => {
  const { WebSocket } = await import('ws');
  const WS = `ws://127.0.0.1:${PORT}/api/term`;
  const opened = (headers, protocols = 'slipway-term') => new Promise((resolve) => {
    const ws = new WebSocket(WS, protocols, { headers });
    ws.on('open', () => resolve({ ok: true, ws }));
    ws.on('unexpected-response', (_req, res) => resolve({ ok: false, status: res.statusCode }));
    ws.on('error', () => resolve({ ok: false, status: 0 }));
  });
  const good = { Origin: BASE, Cookie: cookie };
  assert.equal((await opened({ Origin: BASE })).status, 401, 'no token');
  assert.equal((await opened({ Origin: 'https://evil.example', Cookie: cookie })).status, 403, 'foreign origin');
  assert.equal((await opened(good, 'other')).ok, false, 'wrong subprotocol');
  const { ws } = await opened(good);
  let out = ''; let id = null;
  ws.on('message', (raw) => { const m = JSON.parse(String(raw)); if (m.t === 'ready') id = m.id; if (m.t === 'out') out += m.d; });
  ws.send(JSON.stringify({ t: 'open', cwd: '~', cols: 80, rows: 24 }));
  await new Promise((r) => setTimeout(r, 1500));
  ws.send(JSON.stringify({ t: 'in', d: 'echo slipway-term-$((40+2))\r' }));
  for (let i = 0; i < 40 && !/slipway-term-42/.test(out); i += 1) await new Promise((r) => setTimeout(r, 100));
  assert.match(out, /slipway-term-42/, 'the shell ran the command');
  ws.close();
  const list = await (await fetch(`${BASE}/api/terms`, { headers: { Cookie: cookie } })).json();
  assert.deepEqual(list.terms.map((t) => t.id), [id], 'the shell outlives the page');
  assert.equal((await fetch(`${BASE}/api/terms`)).status, 401);
  const again = (await opened(good)).ws; let replay = '';
  again.on('message', (raw) => { const m = JSON.parse(String(raw)); if (m.t === 'out') replay += m.d; });
  again.send(JSON.stringify({ t: 'open', id, cols: 80, rows: 24 }));
  await new Promise((r) => setTimeout(r, 500));
  assert.match(replay, /slipway-term-42/, 'a re-attached view gets the recent output');
  const extra = [];
  for (let i = 0; i < 5; i += 1) { const x = (await opened(good)).ws; x.send(JSON.stringify({ t: 'open', cols: 80, rows: 24 })); extra.push(x); }
  await new Promise((r) => setTimeout(r, 800));
  const seventh = (await opened(good)).ws; let err = '';
  seventh.on('message', (raw) => { const m = JSON.parse(String(raw)); if (m.t === 'error') err = m.msg; });
  seventh.send(JSON.stringify({ t: 'open', cols: 80, rows: 24 }));
  await new Promise((r) => setTimeout(r, 500));
  assert.match(err, /at most 6/);
  for (const x of [again, ...extra]) x.send(JSON.stringify({ t: 'close' }));
  await new Promise((r) => setTimeout(r, 800));
  assert.equal((await (await fetch(`${BASE}/api/terms`, { headers: { Cookie: cookie } })).json()).terms.length, 0, 'closing a tab ends its shell');
});

test('chats are private: nothing without the launch link', async () => {
  assert.equal((await fetch(`${BASE}/api/chats`)).status, 401);
  assert.equal((await fetch(`${BASE}/api/chat?source=claude&id=x`)).status, 401);
  const r = await fetch(`${BASE}/api/chats`, { headers: { Cookie: cookie } });
  assert.equal(r.status, 200);
  assert.ok(Array.isArray((await r.json()).groups));
});

test('the page gets a fresh style nonce; scripts stay self-only', async () => {
  const a = await fetch(`${BASE}/`); const b = await fetch(`${BASE}/`);
  const csp = a.headers.get('content-security-policy');
  assert.match(csp, /script-src 'self';/);
  const n = csp.match(/'nonce-([^']+)'/)[1];
  assert.match(await a.text(), new RegExp(`<meta name="slipway-nonce" content="${n.replace(/[+/=]/g, '\\$&')}">`));
  assert.notEqual(n, b.headers.get('content-security-policy').match(/'nonce-([^']+)'/)[1]);
});

test('a sandbox ticket can never be merged, watched or fixed from slipway-ui', async () => {
  for (const sub of ['merge', 'watch', 'fix-review', 'watch-tick']) {
    const r = await post('/api/run', 'run', { key: 'SBX-1', op: 'start', sub });
    assert.equal(r.status, 400, sub); assert.match(r.json.error, /no PRs/);
  }
});
