// Run: node --test dashboard/*.test.mjs. The Chats tab against fixtures in a temporary HOME: a Claude transcript,
// a tiny Cursor database in Cursor's schema, and a folder of an agent that is not on the allowlist (never read).
import { test } from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { execFileSync } from 'node:child_process';
import { DatabaseSync } from 'node:sqlite';

const HOME = fs.mkdtempSync(path.join(os.tmpdir(), 'slipway-ui-chats-'));
process.env.HOME = HOME;
const HERE = path.dirname(new URL(import.meta.url).pathname);
const put = (rel, s) => { const f = path.join(HOME, rel); fs.mkdirSync(path.dirname(f), { recursive: true }); fs.writeFileSync(f, s); return f; };
const jsonl = (rows) => `${rows.map((r) => JSON.stringify(r)).join('\n')}\n`;

// Claude Code: one chat in a project folder
put('.claude/projects/-Users-x-code-app/s1.jsonl', jsonl([
  { type: 'user', sessionId: 's1', cwd: '/Users/x/code/app', timestamp: '2026-11-20T10:00:00Z', message: { role: 'user', content: 'Why does the build fail?' } },
  { type: 'assistant', sessionId: 's1', timestamp: '2026-11-20T10:00:05Z', message: { id: 'm1', model: 'claude-x', content: [{ type: 'text', text: 'Because of a missing import.' }] } },
  { type: 'assistant', sessionId: 's1', timestamp: '2026-11-20T10:00:06Z', message: { id: 'm2', model: 'claude-x', content: [{ type: 'tool_use', id: 'tu1', name: 'Edit', input: { file_path: '/Users/x/code/app/src/a.ts', old_string: 'foo()', new_string: "import { foo } from './foo';\nfoo()" } }] } },
  { type: 'assistant', sessionId: 's1', timestamp: '2026-11-20T10:00:07Z', message: { id: 'm3', model: 'claude-x', content: [{ type: 'text', text: 'Because of a missing import.' }] } },
  { type: 'ai-title', aiTitle: 'Fix the failing build', sessionId: 's1' },
]));
// and an older one, to check the order inside a group
put('.claude/projects/-Users-x-code-app/s0.jsonl', jsonl([
  { type: 'user', sessionId: 's0', cwd: '/Users/x/code/app', timestamp: '2026-11-19T10:00:00Z', message: { role: 'user', content: 'An older question' } },
]));
// Cursor IDE: composerData + bubbles, as in Cursor's state.vscdb
const dbFile = put('Library/Application Support/Cursor/User/globalStorage/state.vscdb', '');
fs.rmSync(dbFile);
const db = new DatabaseSync(dbFile);
db.exec('create table cursorDiskKV (key text unique on conflict replace, value blob)');
const kv = db.prepare('insert into cursorDiskKV values (?, ?)');
const CID = '11111111-2222-3333-4444-555555555555';
kv.run(`composerData:${CID}`, JSON.stringify({ composerId: CID, name: 'Refactor the parser', createdAt: Date.parse('2026-11-22T08:00:00Z'), lastUpdatedAt: Date.parse('2026-11-22T08:30:00Z'), fullConversationHeadersOnly: [{ bubbleId: 'b1' }, { bubbleId: 'b2' }] }));
kv.run('composerData:99999999-2222-3333-4444-555555555555', JSON.stringify({ composerId: 'empty', fullConversationHeadersOnly: [] })); // a draft: not listed
kv.run(`bubbleId:${CID}:b1`, JSON.stringify({ type: 1, text: 'Split parse() in two', createdAt: '2026-11-22T08:00:00Z' }));
kv.run(`bubbleId:${CID}:b2`, JSON.stringify({ type: 2, text: 'Done: parseHead and parseBody.', createdAt: '2026-11-22T08:00:09Z' }));
db.close();
// an agent that is not on the allowlist
put('.gemini/tmp/app/chats/session-1.jsonl', 'NOT LISTED');
put('.claude/slipway.json', JSON.stringify({ repos: {}, worktrees: path.join(HOME, 'wt') }));

const chats = await import('./chats/index.mjs');

test('install offers only allowlisted agents that are installed', () => {
  const ids = chats.detected().map((a) => a.id);
  assert.deepEqual(ids.sort(), ['claude', 'cursor-ide']);
  assert.ok(!chats.allowlist().some((a) => /gemini/i.test(`${a.id} ${a.name}`)), 'Gemini is not on the allowlist');
  const out = execFileSync(process.execPath, ['--no-warnings', path.join(HERE, 'chats/setup.mjs')], { env: { ...process.env, HOME }, input: '' }).toString();
  assert.match(out, /listing chats from: Claude Code, Cursor/);
  assert.match(out, /indexed 3 chats/);
  assert.equal(fs.statSync(path.join(HOME, '.slipway/chats-index.json')).mode & 0o777, 0o600);
});

test('grouped by agent, newest first, with the right continue action', async () => {
  const all = await chats.listAll();
  // newest first: agents by their latest chat (Cursor 22nd, Claude 20th), and the chats inside each
  assert.deepEqual(all.groups.map((g) => [g.source, g.count]), [['cursor-ide', 1], ['claude', 2]]);
  const g = Object.fromEntries(all.groups.map((x) => [x.source, x.items]));
  assert.deepEqual(g.claude.map((x) => x.id), ['s1', 's0']);
  const [c] = g.claude;
  assert.equal(c.title, 'Fix the failing build');
  assert.deepEqual(c.continue, { cmd: 'claude --resume s1', cwd: '/Users/x/code/app' });
  assert.equal(g['cursor-ide'][0].continue, null, 'Cursor chats open in Cursor');
  assert.ok(!JSON.stringify(all).includes('"file"'), 'no file paths of transcripts in the answer');
});

test('a chat opens with its messages; unknown or non-chosen sources are refused', async () => {
  const cur = await chats.chat('cursor-ide', CID);
  assert.deepEqual(cur.messages.map((m) => [m.role, m.text]), [['you', 'Split parse() in two'], ['agent', 'Done: parseHead and parseBody.']]);
  assert.equal((await chats.chat('claude', 's1')).messages.at(-1).text, 'Because of a missing import.');
  // an edit keeps its diff, so the chat view can show what changed
  const edit = (await chats.chat('claude', 's1')).messages.find((m) => m.role === 'tool');
  assert.equal(edit.verb, 'Edited');
  assert.match(edit.text, /src\/a\.ts/);
  assert.match(edit.detail, /^- foo\(\)\n\+ import \{ foo \}/);
  assert.equal(await chats.chat('gemini', 'x'), null);
  // someone adds an agent to the config by hand: still ignored
  const cfgFile = path.join(HOME, '.claude/slipway.json');
  const cfg = JSON.parse(fs.readFileSync(cfgFile, 'utf8'));
  cfg.chats.sources = ['claude', 'gemini'];
  fs.writeFileSync(cfgFile, JSON.stringify(cfg));
  assert.deepEqual(chats.sources().map((a) => a.id), ['claude']);
  assert.equal(await chats.chat('cursor-ide', CID), null, 'not chosen any more');
});
