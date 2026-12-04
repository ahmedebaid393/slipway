// keys.mjs: the ticket-key rules follow `tracker` in ~/.claude/slipway.json.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { execFileSync } from 'node:child_process';

const HERE = path.dirname(new URL(import.meta.url).pathname);
function keysWith(cfg) {
  const home = fs.mkdtempSync(path.join(os.tmpdir(), 'slipway-keys-'));
  fs.mkdirSync(path.join(home, '.claude'));
  if (cfg) fs.writeFileSync(path.join(home, '.claude/slipway.json'), JSON.stringify(cfg));
  const code = `import * as k from ${JSON.stringify(path.join(HERE, 'keys.mjs'))};
    import { ticketUrl } from ${JSON.stringify(path.join(HERE, 'config.mjs'))};
    console.log(JSON.stringify({ p: k.PROJECT, ok: ['PROJ-1','ABC-2','SBX-3','GH-4'].filter((x) => k.KEY_RE.test(x)), any: 'see PROJ-7 and ABC-8 and SBX-9'.match(k.KEY_ANY),
      url: ticketUrl(k.PROJECT + '-12'), sbx: ticketUrl('SBX-1') }));`;
  const out = execFileSync(process.execPath, ['--input-type=module', '-e', code], { env: { ...process.env, HOME: home } }).toString();
  fs.rmSync(home, { recursive: true, force: true });
  return JSON.parse(out);
}

test('the default project is PROJ; SBX is always a ticket', () => {
  const r = keysWith(null);
  assert.equal(r.p, 'PROJ');
  assert.deepEqual(r.ok, ['PROJ-1', 'SBX-3']);
  assert.deepEqual(r.any, ['PROJ-7', 'SBX-9']);
  assert.equal(r.url, null, 'no Jira site: no link');
});

test('tracker.jira.project changes the rule; the site makes the link', () => {
  const r = keysWith({ tracker: { type: 'jira', jira: { project: 'ABC', site: 'acme.atlassian.net' } } });
  assert.equal(r.p, 'ABC');
  assert.deepEqual(r.ok, ['ABC-2', 'SBX-3']);
  assert.deepEqual(r.any, ['ABC-8', 'SBX-9']);
  assert.equal(r.url, 'https://acme.atlassian.net/browse/ABC-12');
  assert.equal(r.sbx, null, 'a sandbox ticket has no link');
});

test('GitHub Issues: GH-<n>, linked to the configured repo', () => {
  const r = keysWith({ tracker: { type: 'github', github: { repo: 'me/app' } } });
  assert.equal(r.p, 'GH');
  assert.deepEqual(r.ok, ['SBX-3', 'GH-4']);
  assert.equal(r.url, 'https://github.com/me/app/issues/12');
});

test('a malformed project falls back to PROJ', () => {
  assert.equal(keysWith({ tracker: { jira: { project: 'a b; rm' } } }).p, 'PROJ');
});
