// Run: node --test dashboard/*.test.mjs. HOME is temporary: tick times are saved under it.
import { test, beforeEach } from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';

process.env.HOME = fs.mkdtempSync(path.join(os.tmpdir(), 'slipway-ui-watcher-'));
const W = await import('./watcher.mjs');

const T0 = Date.parse('2026-11-26T10:00:00Z');
const t = (key, extra = {}) => ({ key, stage: 'in-review', repos: ['backend'], watch: { cron: 'slipway-ui', started: new Date(T0 - 3600e3).toISOString() }, control: { stopped: false, run: null }, ...extra });
const deps = (over = {}) => {
  const d = { runs: [], snaps: [], stops: [], closed: [], logs: [], events: [] };
  return Object.assign(d, {
    startRun: (k) => d.runs.push(k),
    snapshot: async (k, repo) => { d.snaps.push(k + ':' + repo); return { events: d.events }; },
    stopWatch: (k, why) => d.stops.push(k + ':' + why),
    mainClosed: (k, st) => d.closed.push(k + ':' + st),
    log: (k, text) => d.logs.push(k + ':' + text),
  }, over);
};
beforeEach(() => { W.reset(); fs.rmSync(path.join(process.env.HOME, '.slipway'), { recursive: true, force: true }); });

test('a tick with nothing new starts no agent run, and is logged at most once an hour', async () => {
  const d = deps();
  assert.deepEqual(await W.pass([t('PROJ-1')], d, { now: T0 }), []);
  assert.deepEqual(d.snaps, ['PROJ-1:backend']);
  assert.equal(d.runs.length, 0);
  assert.equal(d.logs.length, 1);
  assert.deepEqual(await W.pass([t('PROJ-1')], d, { now: T0 + 9 * 60e3 }), []);
  assert.equal(d.snaps.length, 1, 'not due again after 9 minutes');
  await W.pass([t('PROJ-1')], d, { now: T0 + 10 * 60e3 });
  assert.equal(d.snaps.length, 2); assert.equal(d.logs.length, 1, 'no second log line within the hour');
  await W.pass([t('PROJ-1')], d, { now: T0 + 61 * 60e3 });
  assert.equal(d.logs.length, 2);
  assert.equal(W.status(t('PROJ-1'), T0 + 61 * 60e3).nextTickAt, new Date(T0 + 71 * 60e3).toISOString());
});

test('events start exactly one agent run, with one snapshot per repo', async () => {
  const d = deps(); d.events = [{ type: 'check_failed', pr: 5, name: 'build' }];
  assert.deepEqual(await W.pass([t('PROJ-1', { repos: ['backend', 'frontend'] })], d, { now: T0 }), ['PROJ-1']);
  assert.deepEqual(d.snaps, ['PROJ-1:backend', 'PROJ-1:frontend']);
  assert.deepEqual(d.runs, ['PROJ-1']);
});

test('tick times survive a restart: nothing fires at once when slipway-ui comes back', async () => {
  const d = deps();
  await W.pass([t('PROJ-1')], d, { now: T0 });
  W.reset(); // a new process: only watch-ticks.json is left
  await W.pass([t('PROJ-1')], d, { now: T0 + 5 * 60e3 });
  assert.equal(d.snaps.length, 1);
  await W.pass([t('PROJ-1')], d, { now: T0 + 10 * 60e3 });
  assert.equal(d.snaps.length, 2);
});

test('a run refused (two runs going, or a terminal holds the ticket) is looked at again in a minute', async () => {
  const d = deps({ startRun: () => { throw Object.assign(new Error('busy'), { code: 429 }); } }); d.events = [{ type: 'threads' }];
  assert.deepEqual(await W.pass([t('PROJ-1')], d, { now: T0 }), []);
  assert.equal((await W.pass([t('PROJ-1')], d, { now: T0 + 30e3 })).length, 0);
  assert.equal(d.snaps.length, 1, 'not before the minute is over');
  d.startRun = (k) => d.runs.push(k);
  assert.deepEqual(await W.pass([t('PROJ-1')], d, { now: T0 + 61e3 }), ['PROJ-1']);
});

test('the stop conditions are code: 7 days, a blocked ticket, a merged or closed main PR', async () => {
  const d = deps();
  await W.pass([t('PROJ-1', { watch: { cron: 'slipway-ui', started: new Date(T0 - 8 * 24 * 3600e3).toISOString() } })], d, { now: T0 });
  assert.deepEqual(d.stops, ['PROJ-1:the 7-day limit']);
  await W.pass([t('PROJ-2', { blocked: { reason: 'x' } })], d, { now: T0 });
  assert.deepEqual(d.stops.slice(1), ['PROJ-2:the ticket is blocked']);
  assert.equal(d.snaps.length, 0, 'neither was snapshotted');
  d.events = [{ type: 'main_closed', state: 'MERGED' }, { type: 'check_failed' }];
  await W.pass([t('PROJ-3')], d, { now: T0 });
  assert.deepEqual(d.closed, ['PROJ-3:MERGED']);
  assert.equal(d.runs.length, 0, 'no agent run for a merged PR');
});

test('a snapshot that fails is recorded, starts nothing, and is tried again in 10 minutes', async () => {
  const d = deps({ snapshot: async () => { throw new Error('gh: rate limited'); } });
  assert.deepEqual(await W.pass([t('PROJ-1')], d, { now: T0 }), []);
  assert.equal(W.status(t('PROJ-1'), T0).error, 'gh: rate limited');
  assert.deepEqual(W.due([t('PROJ-1')], { now: T0 + 9 * 60e3 }), []);
  assert.deepEqual(W.due([t('PROJ-1')], { now: T0 + 10 * 60e3 }), ['PROJ-1']);
});

test('skips what is not watched by slipway-ui, stopped, running, blocked, or behind the emergency brake', () => {
  const tickets = [
    t('PROJ-1', { watch: { cron: 'abc123' } }), // a Claude Code session's cron watches it
    t('PROJ-2', { watch: null }),
    t('PROJ-3', { stage: 'merged' }),
    t('PROJ-4', { control: { stopped: true } }),
    t('PROJ-5', { control: { run: { status: 'running' } } }),
    t('SBX-1'), // a sandbox never has PRs
    t('PROJ-7', { sandbox: true }),
    t('PROJ-8', { blocked: { reason: 'x' } }),
  ];
  assert.deepEqual(W.due(tickets, { now: T0 }), []);
  assert.deepEqual(W.due([t('PROJ-6')], { now: T0, stopAll: true }), []);
  assert.equal(W.status(t('PROJ-2', { watch: null })), null);
});
