// collect.mjs against a temporary HOME: the overview, a ticket's stage, the run lock, metrics, and both log formats.
// Run: node --test dashboard/*.test.mjs
import { test, before, after } from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';

const HOME = fs.mkdtempSync(path.join(os.tmpdir(), 'slipway-collect-'));
process.env.HOME = HOME;
const SLIPWAY = path.join(HOME, '.slipway');
let overview;

function ticket(key, state, log = '', extra = {}) {
  const d = path.join(SLIPWAY, key);
  fs.mkdirSync(d, { recursive: true });
  fs.writeFileSync(path.join(d, 'state.json'), JSON.stringify(state));
  if (log) fs.writeFileSync(path.join(d, 'log.md'), log);
  for (const [f, v] of Object.entries(extra)) fs.writeFileSync(path.join(d, f), typeof v === 'string' ? v : JSON.stringify(v));
}
const byKey = (key) => overview().tickets.find((t) => t.key === key);

before(async () => {
  fs.mkdirSync(path.join(HOME, '.claude'), { recursive: true });
  ticket('PROJ-9201', { stage: 'in-review', type: 'fix', kind: 'fix', repos: ['backend'], work: { backend: { rounds: { review: 1 } } } },
    [
      '2026-12-01T08:00:00Z intake: context written',
      '- 2026-12-01T09:00:00Z implement: legacy dash format line',
      '2026-12-01T10:00:00Z slipway-ui: run done: /slipway PROJ-9201 ($1.25)',
      '2026-12-01T11:00:00Z state: stage→in-review',
    ].join('\n') + '\n',
    { 'metrics.json': { key: 'PROJ-9201', cost: { totalUsd: 1.25 } } });
  ticket('PROJ-9202', { stage: 'blocked', type: 'feature', repos: ['frontend'], blocked: 'waiting on X' });
  ticket('PROJ-9203', { stage: 'plan', type: 'fix', blocked: { stage: 'plan', reason: 'round limit: review', at: '2026-12-01T12:00:00Z' } });
  ticket('PROJ-9204', { stage: 'implement', type: 'fix' }, '', {
    'run.lock': { owner: `term:${process.pid}`, pid: process.pid, startedAt: '2026-12-01T12:00:00Z', heartbeat: new Date().toISOString(), what: 'terminal' },
    'override.json': { review: 1 },
  });
  fs.mkdirSync(path.join(SLIPWAY, 'not-a-ticket'), { recursive: true });
  ({ overview } = await import('./collect.mjs'));
});
after(() => { fs.rmSync(HOME, { recursive: true, force: true }); });

test('the overview lists the tickets and ignores other folders', () => {
  const keys = overview().tickets.map((t) => t.key).sort();
  assert.deepEqual(keys, ['PROJ-9201', 'PROJ-9202', 'PROJ-9203', 'PROJ-9204']);
});

test('a ticket carries its stage, type and repos from state.json', () => {
  const t = byKey('PROJ-9201');
  assert.equal(t.stage, 'in-review');
  assert.equal(t.type, 'fix');
  assert.deepEqual(t.repos, ['backend']);
  assert.equal(t.sandbox, false);
});

test('both log formats are read: the new one and the old "- time | text" one', () => {
  const log = byKey('PROJ-9201').log;
  assert.equal(log.length, 4);
  assert.ok(log.every((l) => l.ts), 'every line has a time');
  assert.equal(log[1].ts, '2026-12-01T09:00:00Z');
  assert.match(log[1].text, /legacy dash format/);
  assert.match(log[3].text, /stage→in-review/);
});

test('a blocked ticket: the old string and the new object both show up as blocked', () => {
  assert.ok(byKey('PROJ-9202').blocked);
  assert.equal(byKey('PROJ-9203').blocked.reason, 'round limit: review');
  const titles = overview().attention.filter((i) => i.key === 'PROJ-9203').map((i) => `${i.title} ${i.detail || ''}`).join(' ');
  assert.match(titles, /round limit/i, 'the attention list says why');
});

test('a terminal session\'s run lock and the user\'s extra rounds reach the ticket', () => {
  const t = byKey('PROJ-9204');
  assert.equal(t.lock.owner, `term:${process.pid}`);
  assert.deepEqual(t.override, { review: 1 });
  assert.equal(byKey('PROJ-9201').lock, null);
});

test('metrics.json is passed through, and absent when not computed', () => {
  assert.equal(byKey('PROJ-9201').metrics.cost.totalUsd, 1.25);
  assert.equal(byKey('PROJ-9202').metrics, null);
});

test('a ticket without any log still renders', () => {
  assert.deepEqual(byKey('PROJ-9202').log, []);
});
