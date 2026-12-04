// Run: node --test dashboard/*.test.mjs   (no dependencies)
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { ticketAttention, headline } from './attention.mjs';

const NOW = Date.parse('2026-11-25T20:00:00Z');
const pr = (base, extra = {}) => ({
  base, number: { development: 1, 'non-prod': 2, main: 3 }[base], url: 'https://github.com/x/y/pull/1', state: 'OPEN',
  reviewDecision: base === 'main' ? 'REVIEW_REQUIRED' : '', mergeable: 'MERGEABLE', openThreads: 0,
  checks: { passed: 10, failed: 0, pending: 0, failing: [] }, ...extra,
});
const ticket = (extra = {}) => ({
  key: 'PROJ-1', stage: 'in-review', gates: { ticket: {}, plan: {} }, agents: [], guard: [],
  work: { backend: { prs: [pr('development'), pr('non-prod'), pr('main')], git: { uncommitted: [] } } }, ...extra,
});
const titles = (items, level) => items.filter((i) => !level || i.level === level).map((i) => i.title);

test('a clean in-review ticket only waits on a teammate', () => {
  const t = ticket();
  const items = ticketAttention(t, { now: NOW });
  assert.deepEqual(items.map((i) => i.level), ['others']);
  assert.equal(headline(t, items).owner, 'others');
});

test('an approved, green main PR with no threads is ready to merge', () => {
  const t = ticket({ work: { backend: { prs: [pr('main', { reviewDecision: 'APPROVED' })], git: { uncommitted: [] } } } });
  const items = ticketAttention(t, { now: NOW });
  assert.equal(items[0].level, 'you');
  assert.equal(items[0].command, '/slipway PROJ-1 merge');
});

test('the merge target comes from the ticket: a green PR to release is the one to merge', () => {
  const t = ticket({ mergeTarget: 'release', work: { backend: { prs: [pr('main'), { ...pr('release', { reviewDecision: 'APPROVED' }), number: 9 }], git: { uncommitted: [] } } } });
  const items = ticketAttention(t, { now: NOW });
  const ready = items.find((i) => i.run === 'merge');
  assert.match(ready.title, /PR #9 \(backend → release\) is approved and green/);
  assert.equal(ready.hint, 'Merge the PRs to main first.');
});

test('with merge.requireApproval false, a green PR without review is ready to merge; requested changes still block', () => {
  const t = ticket({ requireApproval: false, work: { backend: { prs: [pr('main')], git: { uncommitted: [] } } } });
  const items = ticketAttention(t, { now: NOW });
  assert.equal(items[0].command, '/slipway PROJ-1 merge');
  assert.match(items[0].title, /is green: ready to merge/);
  const changes = ticket({ requireApproval: false, work: { backend: { prs: [pr('main', { reviewDecision: 'CHANGES_REQUESTED' })], git: { uncommitted: [] } } } });
  assert.ok(!ticketAttention(changes, { now: NOW }).some((i) => i.run === 'merge'));
});

test('approval is not enough while a thread is open: fix-review, not merge', () => {
  const t = ticket({ work: { backend: { prs: [pr('main', { reviewDecision: 'APPROVED', openThreads: 2 })], git: { uncommitted: [] } } } });
  const items = ticketAttention(t, { now: NOW });
  assert.ok(items.some((i) => i.command === '/slipway PROJ-1 fix-review'));
  assert.ok(!items.some((i) => i.command === '/slipway PROJ-1 merge'));
});

test('threads the agent already answered ask you to resolve them, with no fix button; new ones are one item for all PRs', () => {
  const answered = ticket({ work: { backend: { prs: ['development', 'non-prod', 'main'].map((b) => pr(b, { openThreads: 1, answeredThreads: 1 })), git: { uncommitted: [] } } } });
  const a = ticketAttention(answered, { now: NOW }).filter((i) => /thread/.test(i.title));
  assert.equal(a.length, 1);
  assert.match(a[0].title, /answered by the agent on #1, #2, #3: resolve them on GitHub/);
  assert.equal(a[0].run, undefined);
  const fresh = ticket({ work: { backend: { prs: ['development', 'non-prod', 'main'].map((b) => pr(b, { openThreads: 1 })), git: { uncommitted: [] } } } });
  const f = ticketAttention(fresh, { now: NOW }).filter((i) => /thread/.test(i.title));
  assert.equal(f.length, 1);
  assert.equal(f[0].run, 'fix-review');
});

test('object-shaped state.blocked renders stage, repo and reason instead of [object Object]', () => {
  const t = ticket({ blocked: { stage: 'implement', repo: 'frontend', reason: 'generate-types failed' } });
  const items = ticketAttention(t, { now: NOW });
  assert.equal(items[0].level, 'blocked');
  assert.equal(items[0].title, 'Blocked: implement (frontend): generate-types failed');
  assert.equal(items[0].control, 'unblock');
});

test('a conflict on development is yours (agents never merge development in); on main the watch fixes it', () => {
  const t = ticket({ work: { backend: { prs: [pr('development', { mergeable: 'CONFLICTING' }), pr('main', { mergeable: 'CONFLICTING' })], git: { uncommitted: [] } } } });
  const items = ticketAttention(t, { now: NOW });
  assert.equal(items.find((i) => /development/.test(i.title) && /conflicts/.test(i.title)).level, 'you');
  const main = items.find((i) => /conflicts with main/.test(i.title));
  assert.equal(main.level, 'warn');
  assert.equal(main.command, '/slipway PROJ-1 watch');
});

test('a pending question from Claude comes first and names the question', () => {
  const t = ticket({ agents: [{ id: 'a', kind: 'coordinator', status: 'idle', waiting: { kind: 'question', text: 'Fix or feature?', since: '2026-11-25T19:59:00Z' } }] });
  const items = ticketAttention(t, { now: NOW });
  assert.equal(items[0].level, 'you');
  assert.match(items[0].title, /Fix or feature\?/);
  assert.equal(headline(t, items).owner, 'you');
});

test('a coordinator tool call only counts as waiting after two minutes', () => {
  const at = (iso) => ticket({ agents: [{ id: 'a', kind: 'coordinator', status: 'idle', waiting: { kind: 'tool', text: 'Ran npm test', since: iso } }] });
  assert.equal(titles(ticketAttention(at('2026-11-25T19:59:30Z'), { now: NOW }), 'warn').length, 0);
  assert.equal(titles(ticketAttention(at('2026-11-25T19:50:00Z'), { now: NOW }), 'warn').length, 1);
});

test('blocked and the kill switch outrank everything', () => {
  const t = ticket({ blocked: 'npm ci failed' });
  const items = ticketAttention(t, { stop: true, now: NOW });
  assert.deepEqual(items.slice(0, 2).map((i) => i.level), ['blocked', 'blocked']);
  assert.equal(headline(t, items).owner, 'blocked');
});

test('a gate is waiting only when no agent is running', () => {
  const idle = ticket({ stage: 'plan', gates: { ticket: {} }, work: {} });
  assert.ok(titles(ticketAttention(idle, { now: NOW }), 'you').some((x) => /gate 2/.test(x)));
  const busy = { ...idle, agents: [{ id: 'a', kind: 'coordinator', status: 'running', role: 'coordinator' }] };
  assert.equal(titles(ticketAttention(busy, { now: NOW }), 'you').length, 0);
  assert.equal(headline(busy, ticketAttention(busy, { now: NOW })).owner, 'agents');
});

test('only the latest run of a role is reported as failed', () => {
  const t = ticket({
    agents: [
      { id: 'old', kind: 'headless', role: 'implementer', status: 'failed', startedAt: '2026-11-25T18:00:00Z' },
      { id: 'new', kind: 'headless', role: 'implementer', status: 'done', startedAt: '2026-11-25T19:00:00Z' },
    ],
  });
  assert.equal(titles(ticketAttention(t, { now: NOW }), 'warn').length, 0);
});

test('PRs still loading or unreadable raise nothing', () => {
  const t = ticket({ work: { backend: { prs: [{ base: 'main', number: 3, loading: true }, { base: 'development', number: 1, error: 'gh failed' }], git: { uncommitted: [] } } } });
  assert.equal(ticketAttention(t, { now: NOW }).length, 0);
});

test('a gate waiting in slipway-ui is a "you" card that opens the review, not a chat command', () => {
  const review = { docs: [{ doc: 'refined', label: 'Intent', gate: 'ticket' }, { doc: 'spec', label: 'Spec', gate: 'ticket' }], open: { refined: 2, spec: 0 }, gates: { ticket: { waiting: true, pendingAt: '2026-11-25T19:00:00Z' }, plan: {} } };
  const t = ticket({ stage: 'refine', gates: {}, work: {}, review });
  const items = ticketAttention(t, { now: NOW });
  const card = items.find((i) => i.review);
  assert.equal(card.level, 'you');
  assert.equal(card.review.doc, 'refined');
  assert.match(card.detail, /2 open comments/);
  assert.equal(items.filter((i) => /gate 1/.test(i.title)).length, 0, 'no duplicate chat-gate card');
});

test('a stale Cursor transcript never produces an unanswerable "Answer it in Claude Code" card', () => {
  const t = ticket({
    agents: [{ id: 'old-cur', kind: 'coordinator', runtime: 'cursor', sessionId: 'old', status: 'idle', waiting: { kind: 'question', text: 'Old question?', since: '2026-11-25T19:55:00Z' } }],
    control: {
      stopped: false,
      run: {
        runtime: 'cursor', status: 'waiting', sessionId: 'new',
        pending: [{ id: 'q1', kind: 'question', at: '2026-11-25T19:59:00Z', questions: [{ question: 'New question?', options: [{ label: 'Yes' }] }] }],
      },
    },
  });
  const items = ticketAttention(t, { now: NOW });
  assert.ok(!items.some((i) => /Answer it in Claude Code/.test(i.detail || '')));
  const card = items.find((i) => i.pending);
  assert.ok(card);
  assert.match(card.title, /^Cursor is asking you: New question\?$/);
});

test('a decision made in slipway-ui asks you to continue the workflow', () => {
  const review = { docs: [{ doc: 'plan-backend', label: 'Plan · backend', gate: 'plan' }], open: {}, gates: { ticket: {}, plan: { waiting: false, decidedSinceWaiting: true, decision: { decision: 'changes', at: '2026-11-25T19:30:00Z' } } } };
  const t = ticket({ stage: 'plan', gates: { ticket: {} }, work: {}, review });
  const card = ticketAttention(t, { now: NOW }).find((i) => i.review);
  assert.match(card.title, /revises/);
  assert.equal(card.command, '/slipway PROJ-1');
});
