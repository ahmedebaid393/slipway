// Run: node --test dashboard/*.test.mjs. The SDK is replaced by a fake run, and HOME is temporary.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';

const HOME = fs.mkdtempSync(path.join(os.tmpdir(), 'slipway-ui-conductor-'));
process.env.HOME = HOME;
const C = await import('./conductor.mjs');
const CWD = HOME;
const wait = (ms = 20) => new Promise((r) => setTimeout(r, ms));
const logOf = (k) => fs.readFileSync(path.join(HOME, '.slipway', k, 'log.md'), 'utf8');
const setAuto = (on) => {
  const f = path.join(HOME, '.claude', 'slipway.json');
  fs.mkdirSync(path.dirname(f), { recursive: true });
  let cfg = {}; try { cfg = JSON.parse(fs.readFileSync(f, 'utf8')); } catch { /* new */ }
  fs.writeFileSync(f, `${JSON.stringify({ ...cfg, autoApprove: on }, null, 2)}\n`);
};

// a fake SDK run: an async generator driven by a script of steps
function fake(steps) {
  return ({ prompt, options }) => (async function* run() {
    yield { type: 'system', subtype: 'init', session_id: `sess-${prompt.split(' ')[1]}` };
    for (const s of steps) {
      if (options.abortController.signal.aborted) throw new Error('aborted');
      s.options = options;
      if (s.tool) s.got = await options.canUseTool(s.tool, s.input, { signal: options.abortController.signal, suggestions: s.suggestions });
      if (s.wait) await new Promise((r) => { const t = setTimeout(r, s.wait); options.abortController.signal.addEventListener('abort', () => { clearTimeout(t); r(); }); });
    }
    if (options.abortController.signal.aborted) throw new Error('aborted');
    yield { type: 'result', subtype: 'success', total_cost_usd: 0.42, result: 'all good' };
  }());
}

test('a run registers its session, logs, and ends with its cost', async () => {
  C.setRunner(fake([]));
  const r = C.start('SBX-1', '', { cwd: CWD });
  assert.equal(r.prompt, '/slipway SBX-1');
  await wait();
  const s = C.status('SBX-1').run;
  assert.equal(s.status, 'done'); assert.equal(s.cost, 0.42); assert.equal(s.sessionId, 'sess-SBX-1');
  assert.deepEqual(JSON.parse(fs.readFileSync(path.join(HOME, '.slipway/SBX-1/sessions.json'), 'utf8')), ['sess-SBX-1']);
  assert.match(logOf('SBX-1'), /slipway-ui: run started: \/slipway SBX-1/);
  assert.match(logOf('SBX-1'), /slipway-ui: run done: \/slipway SBX-1 \(\$0\.42\)/);
});

test('a question waits as a card, and your answer reaches the agent keyed by the question text', async () => {
  const steps = [{ tool: 'AskUserQuestion', input: { questions: [{ question: 'Fix or feature?', header: 'Type', options: [{ label: 'Fix' }, { label: 'Feature' }] }] } }];
  C.setRunner(fake(steps));
  C.start('SBX-2', '', { cwd: CWD });
  await wait();
  const card = C.status('SBX-2').run.pending[0];
  assert.equal(card.kind, 'question');
  assert.equal(card.questions[0].options[1].label, 'Feature');
  assert.throws(() => C.answer('SBX-2', card.id, { answers: {} }), /Answer "Fix or feature\?"/);
  assert.equal(C.status('SBX-2').run.pending.length, 1, 'a bad answer keeps the card');
  C.answer('SBX-2', card.id, { answers: { 'Fix or feature?': 'Feature' } });
  await wait();
  assert.deepEqual(steps[0].got.updatedInput.answers, { 'Fix or feature?': 'Feature' });
  assert.equal(steps[0].got.behavior, 'allow');
  assert.equal(C.status('SBX-2').run.status, 'done');
});

test('Auto mode (default ON): routine commands run without a card, while questions and slipway-guard asks still stop for you', async () => {
  setAuto(true);
  const steps = [
    { tool: 'Bash', input: { command: 'gh pr diff 118' } },
    { tool: 'AskUserQuestion', input: { questions: [{ question: 'Proceed?', options: [{ label: 'Yes' }, { label: 'No' }] }] } },
  ];
  C.setRunner(fake(steps));
  C.start('SBX-30', '', { cwd: CWD });
  await wait();
  assert.equal(steps[0].got.behavior, 'allow');
  const card = C.status('SBX-30').run.pending[0];
  assert.equal(card.kind, 'question');
  C.answer('SBX-30', card.id, { answers: { 'Proceed?': 'Yes' } });
  await wait();
  assert.equal(C.status('SBX-30').run.status, 'done');
  setAuto(false); // manual mode for the permission-card tests below
});

test('a permission request: deny by default, allow once when you say so', async () => {
  const steps = [{ tool: 'Bash', input: { command: 'npm test', description: 'run the tests' } }, { tool: 'Bash', input: { command: 'rm -rf build' } }];
  C.setRunner(fake(steps));
  C.start('SBX-3', '', { cwd: CWD });
  await wait();
  let card = C.status('SBX-3').run.pending[0];
  assert.equal(card.kind, 'permission'); assert.equal(card.summary, 'run the tests');
  C.answer('SBX-3', card.id, { allow: true });
  await wait();
  card = C.status('SBX-3').run.pending[0];
  C.answer('SBX-3', card.id, {});
  await wait();
  assert.equal(steps[0].got.behavior, 'allow');
  assert.equal(steps[1].got.behavior, 'deny');
});

test('Claude: a read-only command runs without a card, unless the guard asked about it', async () => {
  const steps = [{ tool: 'Bash', input: { command: 'git -C /r show origin/main:a.ts | head -5' } }];
  C.setRunner(fake(steps));
  C.start('SBX-6', '', { cwd: CWD });
  await wait();
  assert.equal(steps[0].got.behavior, 'allow');
  assert.equal(C.status('SBX-6').run.status, 'done');
  const asked = [{ tool: 'Bash', input: { command: 'git -C /r show HEAD' }, decisionReason: 'slipway-guard: something to check' }];
  C.setRunner(({ prompt, options }) => (async function* run() {
    yield { type: 'system', subtype: 'init', session_id: 'sess-SBX-7' };
    asked[0].got = await options.canUseTool('Bash', asked[0].input, { signal: options.abortController.signal, decisionReason: asked[0].decisionReason });
    yield { type: 'result', subtype: 'success', total_cost_usd: 0, result: prompt };
  }()));
  C.start('SBX-7', '', { cwd: CWD });
  await wait();
  assert.equal(C.status('SBX-7').run.pending.length, 1);
  C.answer('SBX-7', C.status('SBX-7').run.pending[0].id, {});
  await wait();
});

test('Claude: Edit and Write inside the run\'s own ~/.slipway/<KEY>/ folder need no card; outside still asks', async () => {
  const own = [
    { tool: 'Edit', input: { file_path: '~/.slipway/SBX-8/refined.md', old_string: 'a', new_string: 'b' } },
    { tool: 'Write', input: { file_path: path.join(HOME, '.slipway/SBX-8/plan-backend.md'), content: '# Plan' } },
  ];
  C.setRunner(fake(own));
  C.start('SBX-8', '', { cwd: CWD });
  await wait();
  assert.equal(own[0].got.behavior, 'allow');
  assert.equal(own[1].got.behavior, 'allow');
  assert.equal(C.status('SBX-8').run.status, 'done');

  const other = [{ tool: 'Edit', input: { file_path: '~/.slipway/SBX-99/refined.md', old_string: 'a', new_string: 'b' } }];
  C.setRunner(fake(other));
  C.start('SBX-9', '', { cwd: CWD });
  await wait();
  assert.equal(C.status('SBX-9').run.pending.length, 1);
  C.answer('SBX-9', C.status('SBX-9').run.pending[0].id, {});
  await wait();
  assert.equal(other[0].got.behavior, 'deny');
});

test('Claude: always allow keeps the suggested rules for this session and gives them to every later run', async () => {
  const suggestions = [{ type: 'addRules', behavior: 'allow', destination: 'localSettings', rules: [{ toolName: 'Bash', ruleContent: 'npm ci:*' }] }];
  const steps = [{ tool: 'Bash', input: { command: 'npm ci --ignore-scripts' }, suggestions }];
  C.setRunner(fake(steps));
  C.start('SBX-4', '', { cwd: CWD });
  await wait();
  const card = C.status('SBX-4').run.pending[0];
  assert.equal(card.always, true); assert.deepEqual(card.rules, ['Bash(npm ci:*)']);
  C.answer('SBX-4', card.id, { allow: true, always: true });
  await wait();
  assert.deepEqual(steps[0].got.updatedPermissions, [{ ...suggestions[0], destination: 'session' }]);
  assert.deepEqual(JSON.parse(fs.readFileSync(path.join(HOME, '.claude/slipway.json'), 'utf8')).claudeAllowAlways, ['Bash(npm ci:*)']);
  const later = [{ wait: 1 }];
  C.setRunner(fake(later));
  C.start('SBX-5', '', { cwd: CWD });
  await wait();
  assert.deepEqual(later[0].options.allowedTools, ['Bash(npm ci:*)']);
  assert.equal(later[0].options.permissionMode, undefined);
  assert.deepEqual(later[0].options.additionalDirectories, [path.join(HOME, '.slipway', 'SBX-5')]);
});

test('unblock clears state.blocked to null and starts the run', async () => {
  const dir = path.join(HOME, '.slipway', 'PROJ-9001');
  fs.mkdirSync(dir, { recursive: true });
  fs.writeFileSync(path.join(dir, 'state.json'), JSON.stringify({ main: 'PROJ-9001', stage: 'implement', blocked: { stage: 'implement', repo: 'frontend', reason: 'test' } }));
  C.setRunner(fake([]));
  C.unblock('PROJ-9001', { cwd: CWD });
  await wait();
  assert.equal(JSON.parse(fs.readFileSync(path.join(dir, 'state.json'), 'utf8')).blocked, null);
  assert.equal(C.status('PROJ-9001').run.status, 'done');
  assert.match(logOf('PROJ-9001'), /unblocked in slipway-ui/);
});

test('stop ends the run, writes STOP, denies what was waiting; start is refused until Resume', async () => {
  const steps = [{ tool: 'AskUserQuestion', input: { questions: [{ question: 'Q?', options: [{ label: 'A' }, { label: 'B' }] }] } }, { wait: 5000 }];
  C.setRunner(fake(steps));
  C.start('SBX-4', '', { cwd: CWD });
  await wait();
  C.stop('SBX-4', [{ pid: 999999, key: 'SBX-5' }]); // another ticket's process is never touched
  await wait(50);
  assert.equal(C.status('SBX-4').run.status, 'stopped');
  assert.equal(steps[0].got.behavior, 'deny');
  assert.ok(fs.existsSync(path.join(HOME, '.slipway/SBX-4/STOP')));
  assert.throws(() => C.start('SBX-4', '', { cwd: CWD }), /stopped/);
  C.setRunner(fake([]));
  C.resume('SBX-4', { cwd: CWD });
  await wait();
  assert.ok(!fs.existsSync(path.join(HOME, '.slipway/SBX-4/STOP')));
  assert.equal(C.status('SBX-4').run.status, 'done');
  assert.match(logOf('SBX-4'), /ticket stopped[\s\S]*ticket resumed/);
});

test('one run per ticket, at most two at a time, and only known keys and sub-commands', async () => {
  C.setRunner(fake([{ wait: 300 }]));
  C.start('SBX-6', '', { cwd: CWD });
  assert.throws(() => C.start('SBX-6', '', { cwd: CWD }), /already has a run/);
  C.start('SBX-7', '', { cwd: CWD });
  assert.throws(() => C.start('SBX-8', '', { cwd: CWD }), /at most 2/);
  assert.throws(() => C.start('../x', '', { cwd: CWD }), /bad ticket key/);
  assert.throws(() => C.start('SBX-9', 'push --force', { cwd: CWD }), /unknown sub-command/);
  await wait(400);
  assert.equal(C.activeCount(), 0);
});

test('a gate decision during a run continues right after it ends; not after a stop', async () => {
  C.setRunner(fake([{ wait: 150 }]));
  C.start('SBX-10', '', { cwd: CWD });
  const q = C.startOrQueue('SBX-10', '', { cwd: CWD, reason: 'after your gate 2 decision' });
  assert.equal(q.queued, true);
  await wait(400);
  assert.match(logOf('SBX-10'), /will continue after the current run[\s\S]*run done[\s\S]*run started: \/slipway SBX-10 \(after your gate 2 decision\)/);
  C.setRunner(fake([{ wait: 5000 }]));
  C.start('SBX-11', '', { cwd: CWD });
  C.startOrQueue('SBX-11', '', { cwd: CWD });
  C.stop('SBX-11', []);
  await wait(100);
  assert.match(logOf('SBX-11'), /not continuing after the run stopped/);
  assert.equal(C.status('SBX-11').run.status, 'stopped');
});

// a fake Cursor run: each call takes the next step (an 'ask' / 'blocked' message, or nothing = success)
function fakeCursor(steps) {
  const calls = [];
  const fn = (opts) => {
    calls.push(opts);
    const step = steps.shift();
    return (async function* run() {
      yield { type: 'system', subtype: 'init', session_id: 'cur-1' };
      if (step) { yield step; return; }
      yield { type: 'result', subtype: 'success', result: 'all good', total_cost_usd: null };
    }());
  };
  fn.calls = calls;
  return fn;
}

test('Cursor: a question ends the run as waiting; your answer resumes the same session with it', async () => {
  const f = fakeCursor([{ type: 'ask', questions: [{ question: 'Fix or feature?', header: '', multiSelect: false, options: [{ label: 'Fix' }, { label: 'Feature' }] }] }]);
  C.setCursorRunner(f, { runtime: () => 'cursor', model: () => 'gemini-4-neon-medium' });
  C.start('SBX-20', '', { cwd: CWD });
  await wait();
  let s = C.status('SBX-20').run;
  assert.equal(s.status, 'waiting'); assert.equal(s.runtime, 'cursor');
  assert.equal(f.calls[0].env.SLIPWAY_RUNTIME, 'cursor'); assert.equal(f.calls[0].model, 'gemini-4-neon-medium');
  C.answer('SBX-20', s.pending[0].id, { answers: { 'Fix or feature?': 'Feature' } });
  await wait();
  assert.equal(f.calls[1].resume, 'cur-1');
  assert.match(f.calls[1].prompt, /Fix or feature\?: Feature/);
  s = C.status('SBX-20').run;
  assert.equal(s.status, 'done');
  assert.match(logOf('SBX-20'), /run waiting[\s\S]*answered a question[\s\S]*continued session/);
});

test('Cursor: a refused command is a card; allow once resumes with it allowed, always keeps it, deny says why', async () => {
  const blocked = { type: 'blocked', verb: 'Run', what: 'git -C /x status', permissions: ['Shell(git:-C /x status)'] };
  const f = fakeCursor([{ ...blocked }, { ...blocked }, { ...blocked }]);
  C.setCursorRunner(f, { runtime: () => 'cursor', model: () => 'm' });
  C.start('SBX-21', '', { cwd: CWD });
  await wait();
  let card = C.status('SBX-21').run.pending[0];
  assert.equal(card.kind, 'permission'); assert.equal(card.always, true); assert.equal(card.summary, 'git -C /x status');
  C.answer('SBX-21', card.id, { allow: true });
  await wait();
  assert.deepEqual(f.calls[1].once, ['Shell(git:-C /x status)']);
  assert.match(f.calls[1].prompt, /allowed for this run: git -C \/x status/);
  card = C.status('SBX-21').run.pending[0];
  C.answer('SBX-21', card.id, { allow: true, always: true });
  await wait();
  assert.ok(JSON.parse(fs.readFileSync(path.join(HOME, '.slipway/coordinator/allow-always.json'), 'utf8')).includes('Shell(git:-C /x status)'));
  card = C.status('SBX-21').run.pending[0];
  C.answer('SBX-21', card.id, { message: 'not in the main checkout' });
  await wait();
  assert.match(f.calls[3].prompt, /denied: git -C \/x status\nReason: not in the main checkout/);
  assert.deepEqual(f.calls[3].once, []);
});

test('Cursor: stop clears a waiting card; a new start replaces a waiting run', async () => {
  const ask = { type: 'ask', questions: [{ question: 'Q?', header: '', multiSelect: false, options: [{ label: 'A' }] }] };
  C.setCursorRunner(fakeCursor([{ ...ask }, { ...ask }]), { runtime: () => 'cursor', model: () => 'm' });
  C.start('SBX-22', '', { cwd: CWD });
  await wait();
  C.stop('SBX-22', []);
  assert.equal(C.status('SBX-22').run.status, 'stopped');
  assert.equal(C.status('SBX-22').run.pending.length, 0);
  C.resume('SBX-22', { cwd: CWD });
  await wait();
  assert.equal(C.status('SBX-22').run.status, 'waiting');
  C.start('SBX-22', '', { cwd: CWD });
  await wait();
  assert.match(logOf('SBX-22'), /a new run replaces the one that was waiting/);
  C.setCursorRunner(null, { runtime: () => 'claude' });
});

test('Cursor: a waiting card survives a server restart via waiting.json and still resumes the session', async () => {
  const dir = path.join(HOME, '.slipway/SBX-23');
  fs.mkdirSync(dir, { recursive: true });
  const card = { id: 'qsaved1', kind: 'question', toolName: 'AskQuestion', at: '2026-11-30T14:00:00Z', questions: [{ question: 'Proceed?', header: '', multiSelect: false, options: [{ label: 'Yes' }] }] };
  const input = { type: 'ask', questions: card.questions };
  fs.writeFileSync(path.join(dir, 'waiting.json'), JSON.stringify({ id: 'r1', key: 'SBX-23', sub: '', prompt: '/slipway SBX-23', cwd: CWD, startedAt: '2026-11-30T13:59:00Z', endedAt: '2026-11-30T14:00:00Z', sessionId: 'cur-saved', reason: 'started', card, input }));
  const f = fakeCursor([]);
  C.setCursorRunner(f, { runtime: () => 'cursor', model: () => 'm' });
  const s = C.status('SBX-23').run;
  assert.equal(s.status, 'waiting'); assert.equal(s.pending[0].id, 'qsaved1');
  C.answer('SBX-23', 'qsaved1', { answers: { 'Proceed?': 'Yes' } });
  await wait();
  assert.equal(f.calls[0].resume, 'cur-saved');
  assert.match(f.calls[0].prompt, /Proceed\?: Yes/);
  assert.ok(!fs.existsSync(path.join(dir, 'waiting.json')));
  C.setCursorRunner(null, { runtime: () => 'claude' });
});

test('a run never inherits the environment of the Claude session that started slipway-ui', () => {
  const env = C.cleanEnv({ PATH: '/bin', HOME: '/h', CLAUDECODE: '1', CLAUDE_CODE_SESSION_ID: 'x', CLAUDE_CODE_MESSAGING_TOKEN: 't', ANTHROPIC_BASE_URL: 'u' });
  assert.deepEqual(env, { PATH: '/bin', HOME: '/h' });
});

// ---- run lock, caps and shutdown (hardening) ----
const L = await import('./lock.mjs');
const setLimits = (limits) => {
  const f = path.join(HOME, '.claude', 'slipway.json');
  fs.mkdirSync(path.dirname(f), { recursive: true });
  let cfg = {}; try { cfg = JSON.parse(fs.readFileSync(f, 'utf8')); } catch { /* new */ }
  fs.writeFileSync(f, JSON.stringify({ ...cfg, limits }, null, 2) + '\n');
};
const holdAs = (key, owner, pid, heartbeatAgoMs = 0) => {
  const f = path.join(HOME, '.slipway', key, 'run.lock');
  fs.mkdirSync(path.dirname(f), { recursive: true });
  const t = new Date(Date.now() - heartbeatAgoMs).toISOString();
  fs.writeFileSync(f, JSON.stringify({ owner, pid, startedAt: t, heartbeat: t, what: '/slipway ' + key }) + '\n');
};

test('a run holds the ticket lock while it works, passes its owner on, and frees it at the end', async () => {
  const seen = {};
  C.setRunner(({ options }) => (async function* run() {
    seen.options = options;
    yield { type: 'system', subtype: 'init', session_id: 'sess-9071' };
    await new Promise((r) => setTimeout(r, 60));
    yield { type: 'result', subtype: 'success', total_cost_usd: 0.1, result: 'ok' };
  }()));
  C.start('PROJ-9071', '', { cwd: CWD });
  await wait(20);
  assert.match(L.read('PROJ-9071').owner, /^ui:r[0-9a-f]{8}$/);
  assert.equal(seen.options.env.SLIPWAY_LOCK_OWNER, L.read('PROJ-9071').owner);
  assert.equal(seen.options.env.SLIPWAY_LOCK_PID, String(process.pid));
  await wait(120);
  assert.equal(C.status('PROJ-9071').run.status, 'done');
  assert.equal(L.read('PROJ-9071'), null, 'the lock is freed when the run ends');
});

test('a ticket a terminal session holds is refused (409); a stale lock is taken over', async () => {
  C.setRunner(fake([]));
  holdAs('PROJ-9072', 'term:' + process.pid, process.pid);
  assert.throws(() => C.start('PROJ-9072', '', { cwd: CWD }), (e) => e.code === 409 && /terminal session/.test(e.message));
  assert.equal(L.read('PROJ-9072').owner, 'term:' + process.pid, 'the holder keeps its lock');
  holdAs('PROJ-9073', 'term:999999', 999999);             // its process is gone
  C.start('PROJ-9073', '', { cwd: CWD });
  await wait();
  assert.equal(C.status('PROJ-9073').run.status, 'done');
  holdAs('PROJ-9074', 'term:' + process.pid, process.pid, 31 * 60e3); // alive, but silent for 31 minutes
  C.start('PROJ-9074', '', { cwd: CWD });
  await wait();
  assert.equal(C.status('PROJ-9074').run.status, 'done');
});

test('every run is capped (turns and budget: 200 and 15 USD by default, the slipway.json limits otherwise)', async () => {
  const seen = [];
  C.setRunner(({ options }) => (async function* run() { seen.push(options); yield { type: 'result', subtype: 'success', result: 'ok' }; }()));
  C.start('PROJ-9075', '', { cwd: CWD }); await wait();
  assert.equal(seen[0].maxTurns, 200); assert.equal(seen[0].maxBudgetUsd, 15);
  setLimits({ coordinatorTurns: 7, coordinatorBudgetUsd: 2 });
  C.start('PROJ-9075', '', { cwd: CWD }); await wait();
  assert.equal(seen[1].maxTurns, 7); assert.equal(seen[1].maxBudgetUsd, 2);
  setLimits({});
});

test('hitting a cap ends the run as failed, with the reason in the log', async () => {
  C.setRunner(() => (async function* run() { yield { type: 'result', subtype: 'error_max_turns', is_error: true, total_cost_usd: 1 }; }()));
  C.start('PROJ-9076', '', { cwd: CWD }); await wait();
  const s = C.status('PROJ-9076').run;
  assert.equal(s.status, 'failed'); assert.match(s.error, /turn limit/);
  assert.match(logOf('PROJ-9076'), /run failed: .*turn limit/);
  C.setRunner(() => (async function* run() { yield { type: 'result', subtype: 'error_max_budget_usd', is_error: true }; }()));
  C.start('PROJ-9076', '', { cwd: CWD }); await wait();
  assert.match(C.status('PROJ-9076').run.error, /budget cap/);
});

test('shutdown aborts the running runs, frees their locks and says so once in the log', async () => {
  C.setRunner(fake([{ wait: 5000 }]));
  C.start('PROJ-9077', '', { cwd: CWD });
  await wait(20);
  assert.ok(L.read('PROJ-9077'));
  const r = await C.shutdown([], 0);
  assert.equal(r.runs, 1);
  await wait(40);
  assert.equal(L.read('PROJ-9077'), null);
  assert.equal(C.status('PROJ-9077').run.status, 'stopped');
  const lines = logOf('PROJ-9077').split('\n').filter((l) => /shut down|run stopped|run failed/.test(l));
  assert.equal(lines.length, 1, 'one line, not two: ' + lines.join(' | '));
  assert.match(lines[0], /slipway-ui shut down/);
});
