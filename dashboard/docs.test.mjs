// Run: node --test dashboard/*.test.mjs. Uses a temporary HOME, so ~/.slipway is never touched.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { execFileSync } from 'node:child_process';

const HOME = fs.mkdtempSync(path.join(os.tmpdir(), 'slipway-ui-test-'));
process.env.HOME = HOME;
const KEY = 'PROJ-1';
const D = path.join(HOME, '.slipway', KEY);
fs.mkdirSync(D, { recursive: true });
const GATE_CHECK = path.join(path.dirname(new URL(import.meta.url).pathname), '../skills/slipway/scripts/gate-check.sh');
const gateCheck = (gate) => JSON.parse(execFileSync('bash', [GATE_CHECK, KEY, gate], { env: { ...process.env, HOME } }).toString());
const write = (f, s) => fs.writeFileSync(path.join(D, f), s);

const { parseBlocks, inline } = await import('./md.mjs');
const docs = await import('./docs.mjs');

const V1 = '# Title\n\n## Acceptance Criteria\n1. Missing ids give 403.\n2. Owned parents only.\n\n## Out of scope\n- Frontend\n';
const V2 = '# Title\n\n## Acceptance Criteria\n1. Missing or malformed ids give 403.\n2. Owned parents only.\n3. A new criterion.\n\n## Out of scope\n- Frontend\n';

test('markdown: no raw HTML, links only to GitHub/Jira, stable unique ids', () => {
  const b1 = parseBlocks(`${V1}\n<script>alert(1)</script>\n<!-- hidden -->`);
  const b2 = parseBlocks(`${V1}\n<script>alert(1)</script>`);
  assert.deepEqual(b1.map((b) => b.id), b2.map((b) => b.id));
  assert.equal(new Set(b1.map((b) => b.id)).size, b1.length);
  assert.ok(!b1.some((b) => b.text.includes('hidden')));
  assert.ok(b1.some((b) => b.type === 'para' && b.text.includes('<script>')), 'HTML stays literal text');
  const t = inline('[a](https://evil.example/x) [b](https://github.com/x) [c](javascript:alert(1))');
  assert.deepEqual(t.filter((x) => x.t === 'link').map((x) => x.href), ['https://github.com/x']);
});

test('versions are snapshotted only when the content changes', () => {
  write('refined.md', V1);
  assert.equal(docs.versions(KEY, 'refined').length, 1);
  assert.equal(docs.versions(KEY, 'refined').length, 1);
  write('refined.md', V2);
  assert.equal(docs.versions(KEY, 'refined').length, 2);
  write('refined.md', V1);
});

test('comments anchor to blocks, follow small edits, and go outdated when the block is gone', () => {
  fs.rmSync(path.join(D, 'versions'), { recursive: true, force: true });
  write('refined.md', V1);
  const d1 = docs.getDoc(KEY, 'refined');
  const ac1 = d1.blocks.find((b) => b.text.startsWith('Missing ids'));
  const scope = d1.blocks.find((b) => b.text === 'Frontend');
  const c1 = docs.addComment(KEY, 'refined', { blockId: ac1.id, kind: 'change', text: 'also malformed ids' }, 'me');
  const c2 = docs.addComment(KEY, 'refined', { blockId: scope.id, kind: 'question', text: 'why?' }, 'me');
  const c3 = docs.addComment(KEY, 'refined', { blockId: null, kind: 'suggestion', text: 'overall fine' }, 'me');
  assert.throws(() => docs.addComment(KEY, 'refined', { blockId: 'nope', kind: 'change', text: 'x' }, 'me'), /changed/);
  assert.throws(() => docs.addComment(KEY, 'refined', { blockId: null, kind: 'shout', text: 'x' }, 'me'), /kind/);
  write('refined.md', V2.replace('- Frontend\n', '- Backend only\n'));
  const d2 = docs.getDoc(KEY, 'refined');
  assert.equal(d2.v, 2);
  const by = Object.fromEntries(d2.comments.map((c) => [c.id, c.anchor]));
  assert.equal(by[c1.id], 'moved');
  assert.equal(by[c2.id], 'outdated');
  assert.equal(by[c3.id], 'general');
  assert.equal(docs.getDoc(KEY, 'refined', 1).comments.find((c) => c.id === c1.id).anchor, 'exact');
});

test('only your own open comments can be edited or deleted', () => {
  const c = docs.addComment(KEY, 'refined', { blockId: null, kind: 'change', text: 'x' }, 'me');
  assert.throws(() => docs.editComment(KEY, 'refined', c.id, { text: 'y' }, 'someone-else'), /own/);
  docs.editComment(KEY, 'refined', c.id, { text: 'y' }, 'me');
  fs.writeFileSync(path.join(D, 'review', 'refined.replies.json'), JSON.stringify({ [c.id]: { status: 'addressed', reply: 'done', v: 2 } }));
  assert.equal(docs.getDoc(KEY, 'refined').comments.find((x) => x.id === c.id).status, 'addressed');
  assert.throws(() => docs.editComment(KEY, 'refined', c.id, { text: 'z' }, 'me'), /answered/);
});

test('diff marks removed, added and changed words', () => {
  const ops = docs.diff(V1, V2);
  assert.ok(ops.some((o) => o.op === 'add' && o.text.includes('A new criterion')));
  const changed = ops.find((o) => o.op === 'add' && o.text.includes('malformed'));
  assert.ok(changed.words.some(([mark, w]) => mark && w === 'malformed'));
});

test('gates: waiting → changes → waiting again → approve bound to the exact versions', () => {
  const now = () => new Date().toISOString();
  write('pending.json', JSON.stringify({ type: 'gate', gate: 'ticket', docs: ['refined.md'], at: now() }));
  assert.equal(gateCheck('ticket').status, 'waiting');
  assert.equal(docs.gateState(KEY, 'ticket').waiting, true);
  const v = docs.versions(KEY, 'refined').at(-1).v;
  assert.throws(() => docs.decide(KEY, 'ticket', 'approve', { refined: v - 1 }, 'me'), /changed/);
  assert.throws(() => docs.decide(KEY, 'ticket', 'approve', { refined: v }, null), /GitHub login/);
  docs.decide(KEY, 'ticket', 'changes', { refined: v }, 'me');
  const ch = gateCheck('ticket');
  assert.equal(ch.status, 'changes');
  assert.ok(ch.comments.length >= 1 && ch.comments.every((c) => c.text && c.doc === 'refined'));
  assert.equal(docs.gateState(KEY, 'ticket').decidedSinceWaiting, true);

  // the agent revises and asks again; the old decision no longer counts
  write('refined.md', `${V2}\n4. Revised.\n`);
  const later = new Date(Date.now() + 2000); // the agent asks again a moment later (the file's own time says so too)
  write('pending.json', JSON.stringify({ type: 'gate', gate: 'ticket', docs: ['refined.md'], at: later.toISOString() }));
  fs.utimesSync(path.join(D, 'pending.json'), later, later);
  assert.equal(gateCheck('ticket').status, 'waiting');
  const v2 = docs.versions(KEY, 'refined').at(-1).v;
  const entry = docs.decide(KEY, 'ticket', 'approve', { refined: v2 }, 'me');
  // decided "now" but pending is 1 s in the future in this test, so move pending back
  write('pending.json', JSON.stringify({ type: 'gate', gate: 'ticket', docs: ['refined.md'], at: new Date(Date.parse(entry.at) - 1000).toISOString() }));
  const ok = gateCheck('ticket');
  assert.equal(ok.status, 'approved');
  assert.equal(ok.versions.refined, v2);
  write('refined.md', `${V2}\n4. Sneaky edit after approval.\n`);
  assert.equal(gateCheck('ticket').status, 'stale');
  assert.match(fs.readFileSync(path.join(D, 'log.md'), 'utf8'), /slipway-ui: Gate 1 \(intent\) approved by me/);
});

test('requesting changes needs a comment; bad keys and docs are refused', () => {
  write('plan-backend.md', '# Plan\n\n1. Step\n');
  const v = docs.versions(KEY, 'plan-backend').at(-1).v;
  assert.throws(() => docs.decide(KEY, 'plan', 'changes', { 'plan-backend': v }, 'me'), /at least one comment/);
  assert.throws(() => docs.getDoc('../etc', 'refined'), /key/);
  assert.throws(() => docs.versions(KEY, '../../x'), /document/);
});

test('a comment on a long paragraph survives a small edit to it', () => {
  const long = `${'The guard rejects a request with 403 when the configured ID is missing, empty or not a UUID, and it never lets a malformed ID reach Postgres. '.repeat(3)}`;
  write('spec.md', `# S\n\n${long}\n\nAnother paragraph about something else entirely.\n`);
  const d = docs.getDoc(KEY, 'spec');
  const b = d.blocks.find((x) => x.text.startsWith('The guard'));
  const c = docs.addComment(KEY, 'spec', { blockId: b.id, kind: 'change', text: 'x' }, 'me');
  write('spec.md', `# S\n\n${long.replace('with 403 when', 'with 403, before any DB query, when')}\n\nAnother paragraph about something else entirely.\n`);
  const after = docs.getDoc(KEY, 'spec').comments.find((x) => x.id === c.id);
  assert.equal(after.anchor, 'moved');
  assert.ok(docs.getDoc(KEY, 'spec').blocks.find((x) => x.id === after.at_block).text.startsWith('The guard'));
});

test('a pending.json dated in the future (a guessed clock) never hides your decision', () => {
  const K = 'PROJ-2'; const E = path.join(HOME, '.slipway', K);
  fs.mkdirSync(E, { recursive: true });
  fs.writeFileSync(path.join(E, 'plan-backend.md'), '# Plan\n\n1. Step one.\n');
  fs.writeFileSync(path.join(E, 'pending.json'), JSON.stringify({ type: 'gate', gate: 'plan', docs: ['plan-backend.md'], at: new Date(Date.now() + 3600e3).toISOString() }));
  const v = docs.versions(K, 'plan-backend').at(-1).v;
  docs.decide(K, 'plan', 'approve', { 'plan-backend': v }, 'test-reviewer');
  assert.equal(docs.gateState(K, 'plan').decidedSinceWaiting, true);
  const out = JSON.parse(execFileSync('bash', [GATE_CHECK, K, 'plan'], { env: { ...process.env, HOME } }).toString());
  assert.equal(out.status, 'approved');
});

test('images on comments: real PNG/JPEG/WebP/GIF only, de-duplicated, passed to the agent as paths', () => {
  const PNG = Buffer.concat([Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]), Buffer.from('fake image body')]);
  assert.equal(docs.imageKind(PNG), 'png');
  assert.equal(docs.imageKind(Buffer.from('<svg onload="alert(1)"></svg>')), null, 'SVG (scriptable) is never accepted');
  assert.throws(() => docs.saveImage(KEY, Buffer.from('GIF but not really')), /PNG, JPEG, WebP or GIF/);
  assert.throws(() => docs.saveImage(KEY, Buffer.alloc(docs.IMAGE_MAX + 1, 0)), /at most/);
  const a = docs.saveImage(KEY, PNG); const b = docs.saveImage(KEY, PNG);
  assert.equal(a.id, b.id, 'the same image is stored once');
  assert.match(a.id, /^[a-f0-9]{24}\.png$/);
  assert.equal(docs.imageFile(KEY, '../../state.json'), null);
  // a comment with only an image is fine; an unknown image is refused
  const asked = new Date(Date.now() - 60000); // the agent asked a minute ago
  write('pending.json', JSON.stringify({ type: 'gate', gate: 'ticket', docs: ['refined.md'], at: asked.toISOString() }));
  fs.utimesSync(path.join(D, 'pending.json'), asked, asked);
  assert.throws(() => docs.addComment(KEY, 'refined', { blockId: null, kind: 'change', text: 'x', attachments: ['0'.repeat(24) + '.png'] }, 'me'), /missing/);
  const c = docs.addComment(KEY, 'refined', { blockId: null, kind: 'change', text: '', attachments: [a.id] }, 'me');
  assert.deepEqual(c.attachments, [a.id]);
  const seen = Object.fromEntries(docs.docList(KEY).filter((d) => d.gate === 'ticket').map((d) => [d.doc, docs.versions(KEY, d.doc).at(-1).v]));
  docs.decide(KEY, 'ticket', 'changes', seen, 'me');
  const got = gateCheck('ticket').comments.find((x) => x.id === c.id);
  assert.deepEqual(got.images, [path.join(D, 'review/attachments', a.id)]);
});
