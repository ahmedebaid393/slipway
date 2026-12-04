// Run: node --test dashboard/*.test.mjs. `agent` is replaced by a fake that prints recorded stream lines; HOME is temporary.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';

const HOME = fs.mkdtempSync(path.join(os.tmpdir(), 'slipway-ui-cursor-'));
process.env.HOME = HOME;
const K = await import('./cursor.mjs');

// a fake agent CLI: prints the NDJSON lines in $FAKE_LINES, then waits unless told to exit
function fakeAgent(lines, { hang = false } = {}) {
  const dir = fs.mkdtempSync(path.join(HOME, 'bin-'));
  fs.writeFileSync(path.join(dir, 'lines.ndjson'), lines.map((l) => JSON.stringify(l)).join('\n') + '\n');
  const bin = path.join(dir, 'agent');
  fs.writeFileSync(bin, `#!/bin/sh\necho "$@" > "${dir}/args"\ncat "${dir}/lines.ndjson"\n${hang ? 'exec sleep 30\n' : ''}`, { mode: 0o755 });
  return { bin, args: () => fs.readFileSync(path.join(dir, 'args'), 'utf8') };
}
const collect = async (it) => { const out = []; for await (const m of it) out.push(m); return out; };
const shell = (command, result) => ({ type: 'tool_call', subtype: 'completed', session_id: 's1', tool_call: { shellToolCall: {
  args: { command, parsingResult: { executableCommands: [{ name: command.split(' ')[0], args: command.split(' ').slice(1).map((value) => ({ value })) }] } }, result } } });
const init = { type: 'system', subtype: 'init', session_id: 's1' };

test('slipwayConfig returns just the function\'s answer (no config: the defaults)', () => {
  assert.equal(K.slipwayConfig('slipway_resolve_model', 'fast', 'cursor'), 'composer-2.5');
  assert.equal(K.slipwayConfig('slipway_resolve_model', 'reason', 'cursor'), 'gemini-4-neon[context=1m,reasoning_effort=medium]');
  assert.equal(K.slipwayConfig('slipway_resolve_model', 'code', 'cursor'), 'gemini-4-carbon[context=1m,reasoning_effort=medium]');
  assert.equal(K.slipwayConfig('slipway_runtime', 'SBX-1'), 'claude');
});

test('models: a ticket\'s own beat every ticket\'s; Claude takes Anthropic models only, Cursor any', () => {
  fs.mkdirSync(path.join(HOME, '.claude'), { recursive: true });
  fs.writeFileSync(path.join(HOME, '.claude/slipway.json'), JSON.stringify({ models: { claude: { code: 'gpt-5.2', fast: 'claude-haiku-5-5' }, cursor: { code: 'gpt-5.2' } } }));
  fs.mkdirSync(path.join(HOME, '.slipway/SBX-7'), { recursive: true });
  fs.writeFileSync(path.join(HOME, '.slipway/SBX-7/state.json'), JSON.stringify({ models: { cursor: { code: 'composer-2.5' }, claude: { reason: 'gemini-4-neon' } } }));
  assert.equal(K.slipwayConfig('slipway_resolve_model', 'code', 'claude'), 'sonnet[1m]', 'a non-Anthropic config value falls back');
  assert.equal(K.slipwayConfig('slipway_resolve_model', 'fast', 'claude'), 'claude-haiku-5-5');
  assert.equal(K.slipwayConfig('slipway_resolve_model', 'gemini-4-neon', 'claude'), 'sonnet[1m]', 'an explicit non-Anthropic id too');
  assert.equal(K.slipwayConfig('slipway_resolve_model', 'claude-opus-5-5[1m]', 'claude'), 'claude-opus-5-5[1m]');
  assert.equal(K.slipwayConfig('slipway_resolve_model', 'code', 'cursor'), 'gpt-5.2');
  assert.equal(K.slipwayConfig('slipway_resolve_model', 'code', 'cursor', 'SBX-7'), 'composer-2.5', 'the ticket\'s own wins');
  assert.equal(K.slipwayConfig('slipway_resolve_model', 'reason', 'claude', 'SBX-7'), 'opus[1m]', 'a ticket\'s non-Anthropic one falls back too');
  fs.rmSync(path.join(HOME, '.claude/slipway.json'));
});

test('skill allowed-tools become Cursor permissions', () => {
  const dir = path.join(HOME, 'skills/x');
  fs.mkdirSync(dir, { recursive: true });
  fs.writeFileSync(path.join(dir, 'SKILL.md'), '---\nname: x\nallowed-tools: Read, Write, Bash(~/.claude/skills/slipway/scripts/*), Bash(git -C *), Bash(jq *), mcp__atlassian__getJiraIssue\n---\n');
  const p = K.skillPermissions(path.join(HOME, 'skills'));
  assert.ok(p.includes('Shell(~/.claude/skills/slipway/scripts/*)'));
  assert.ok(p.includes(`Shell(${HOME}/.claude/skills/slipway/scripts/*)`));
  assert.ok(p.includes('Shell(git:-C *)'));
  assert.ok(p.includes('Shell(jq)'));
  assert.ok(p.includes('Mcp(atlassian:getJiraIssue)'));
  assert.ok(p.includes(`Write(${HOME}/.slipway/**)`));
});

test('a normal run: init and result, the transcript kept, the permissions written with the once entries', async () => {
  const a = fakeAgent([init, shell('ls', { success: { exitCode: 0 } }), { type: 'result', subtype: 'success', is_error: false, result: 'done', session_id: 's1' }]);
  const out = await collect(K.runCursor({ key: 'SBX-1', prompt: '/slipway SBX-1', model: 'm', env: process.env, bin: a.bin, once: ['Shell(date)'], resume: 'old' }));
  assert.deepEqual(out.map((m) => m.type), ['system', 'result']);
  assert.equal(out[1].result, 'done'); assert.equal(out[1].total_cost_usd, null);
  assert.match(a.args(), /--resume old/); assert.match(a.args(), /--sandbox disabled/); assert.doesNotMatch(a.args(), /--force/);
  assert.equal(fs.readFileSync(path.join(HOME, '.slipway/SBX-1/transcripts/cursor-s1.ndjson'), 'utf8').trim().split('\n').length, 3);
  const cli = JSON.parse(fs.readFileSync(path.join(HOME, '.slipway/coordinator/.cursor/cli.json'), 'utf8'));
  assert.ok(cli.permissions.allow.includes('Shell(date)'));
});

test('a question stops the run at once and comes back as ask', async () => {
  const a = fakeAgent([init, { type: 'tool_call', subtype: 'started', session_id: 's1', tool_call: { askQuestionToolCall: { args: { title: 'T', questions: [{ prompt: 'Which?', options: [{ id: 'a', label: 'A' }], allowMultiple: false }] } } } }], { hang: true });
  const t0 = Date.now();
  const out = await collect(K.runCursor({ key: 'SBX-2', prompt: 'p', model: 'm', env: process.env, bin: a.bin }));
  assert.ok(Date.now() - t0 < 5000, 'the process was stopped, not waited for');
  assert.equal(out.at(-1).type, 'ask');
  assert.equal(out.at(-1).questions[0].question, 'Which?');
  assert.equal(out.at(-1).questions[0].options[0].label, 'A');
});

test('a refusal without a reason becomes blocked; one with a reason (the guard) does not', async () => {
  const a = fakeAgent([init, shell('jq .', { rejected: { reason: 'slipway-guard: no' } }), shell('git -C /x status', { rejected: { reason: '' } })], { hang: true });
  const out = await collect(K.runCursor({ key: 'SBX-3', prompt: 'p', model: 'm', env: process.env, bin: a.bin }));
  assert.equal(out.length, 2);
  assert.deepEqual(out[1], { type: 'blocked', verb: 'Run', what: 'git -C /x status', permissions: ['Shell(git:-C /x status)'] });
});

test('a run that exits without a result fails with its stderr', async () => {
  const dir = fs.mkdtempSync(path.join(HOME, 'bin-'));
  const bin = path.join(dir, 'agent');
  fs.writeFileSync(bin, '#!/bin/sh\necho "Cannot use this model: x" >&2\nexit 1\n', { mode: 0o755 });
  const out = await collect(K.runCursor({ key: 'SBX-4', prompt: 'p', model: 'x', env: process.env, bin }));
  assert.equal(out[0].type, 'result'); assert.equal(out[0].is_error, true); assert.match(out[0].result, /Cannot use this model/);
});

test('a Cursor transcript reads like a Claude one: prompt, model, tool calls with results, a refusal as an error, text', async () => {
  const { readTranscript } = await import('./transcript.mjs');
  const ts = (s) => `2026-11-28T04:00:0${s}.000Z`;
  const lines = [
    { type: 'system', subtype: 'init', session_id: 's9', cwd: '/w', model: 'Composer 2.5', timestamp: ts(0) },
    { type: 'user', message: { role: 'user', content: [{ type: 'text', text: '/slipway SBX-9' }] }, session_id: 's9', timestamp: ts(1) },
    { type: 'tool_call', subtype: 'started', call_id: 'c1', tool_call: { shellToolCall: { args: { command: 'git -C /w log -1' } } }, timestamp: ts(2) },
    { type: 'tool_call', subtype: 'completed', call_id: 'c1', tool_call: { shellToolCall: { args: { command: 'git -C /w log -1' }, result: { success: { exitCode: 0, stdout: 'abc init' } } } }, timestamp: ts(3) },
    { type: 'tool_call', subtype: 'started', call_id: 'c2', tool_call: { shellToolCall: { args: { command: 'whoami' } } }, timestamp: ts(4) },
    { type: 'tool_call', subtype: 'completed', call_id: 'c2', tool_call: { shellToolCall: { args: { command: 'whoami' }, result: { rejected: { reason: '' } } } }, timestamp: ts(5) },
    { type: 'tool_call', subtype: 'started', call_id: 'c3', tool_call: { mcpToolCall: { args: { name: 'atlassian-getJiraIssue', args: { issueIdOrKey: 'PROJ-1' } } } }, timestamp: ts(6) },
    { type: 'assistant', message: { role: 'assistant', content: [{ type: 'text', text: 'All done.' }] }, session_id: 's9', timestamp: ts(7) },
    { type: 'result', subtype: 'success', result: 'All done.', session_id: 's9', timestamp: ts(8) },
  ];
  const f = path.join(HOME, 'cursor-s9.ndjson');
  fs.writeFileSync(f, lines.map((l) => JSON.stringify(l)).join('\n') + '\n');
  const t = readTranscript(f);
  assert.equal(t.sessionId, 's9'); assert.equal(t.model, 'Composer 2.5'); assert.equal(t.prompt, '/slipway SBX-9');
  assert.ok(t.keys.has('SBX-9'));
  const tools = t.events.filter((e) => e.kind === 'tool');
  assert.deepEqual(tools.map((e) => e.name), ['Bash', 'Bash', 'mcp__atlassian__getJiraIssue']);
  assert.equal(tools[0].result.text, 'abc init'); assert.equal(tools[0].result.isError, false);
  assert.equal(tools[1].result.isError, true); assert.match(tools[1].result.text, /refused \(not allowed\)/);
  assert.equal(tools[2].verb, 'Jira');
  assert.equal(t.counts.errors, 1);
  assert.equal(t.events.find((e) => e.kind === 'say').text, 'All done.');
  assert.equal(t.firstTs, ts(0)); assert.equal(t.lastTs, ts(8)); assert.equal(t.busy, false);
});

test('an abort stops the process and throws', async () => {
  const a = fakeAgent([init], { hang: true });
  const ac = new AbortController();
  setTimeout(() => ac.abort(), 200);
  await assert.rejects(collect(K.runCursor({ key: 'SBX-5', prompt: 'p', model: 'm', env: process.env, bin: a.bin, signal: ac.signal })), /aborted/);
});

test('a Cursor run that never ends is stopped at its time limit, and says so', async () => {
  const a = fakeAgent([init], { hang: true });
  const t0 = Date.now();
  const out = await collect(K.runCursor({ key: 'PROJ-9101', prompt: 'p', model: 'm', env: process.env, bin: a.bin, timeoutMs: 200 }));
  assert.ok(Date.now() - t0 < 5000, 'it did not wait for the 30 s sleep');
  const r = out.at(-1);
  assert.equal(r.type, 'result'); assert.equal(r.is_error, true);
  assert.match(r.result, /time limit/);
});
