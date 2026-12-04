// state.mjs: how slipway-ui reads and writes the files that agents write too, without losing anybody's change.
// - updateState(key, jqUpdate, vars): state.json through skills/slipway/scripts/slipway-state.sh (the one writer: the
//   same lock, the same checks, atomic rename). vars become jq --argjson variables.
// - updateJson(file, fn): any other JSON file (sessions.json, ~/.claude/slipway.json): a mkdir lock, then write a
//   temp file and rename it over the original.
import fs from 'node:fs';
import path from 'node:path';
import { execFileSync } from 'node:child_process';

const HERE = path.dirname(new URL(import.meta.url).pathname);
export const SCRIPTS = path.join(path.dirname(HERE), 'skills', 'slipway', 'scripts');
const slipwayDir = () => path.join(process.env.HOME, '.slipway');
const sleep = (ms) => Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, ms);

export const stateFile = (key) => path.join(slipwayDir(), key, 'state.json');
export function readState(key) { try { return JSON.parse(fs.readFileSync(stateFile(key), 'utf8')); } catch { return null; } }

export function updateState(key, update, vars = {}) {
  const args = ['set', key, update, ...Object.entries(vars).flatMap(([k, v]) => ['--argjson', k, JSON.stringify(v)])];
  try {
    execFileSync('bash', [path.join(SCRIPTS, 'slipway-state.sh'), ...args], { env: process.env, stdio: ['ignore', 'pipe', 'pipe'], timeout: 15000 });
  } catch (e) {
    throw Object.assign(new Error(String(e.stderr || e.message).trim().slice(0, 300) || 'state update failed'), { code: 500 });
  }
}

export function updateJson(file, fn, { retries = 50 } = {}) {
  fs.mkdirSync(path.dirname(file), { recursive: true });
  const lock = `${file}.lock`;
  for (let i = 0; ; i += 1) {
    try { fs.mkdirSync(lock); break; } catch (e) {
      if (e.code !== 'EEXIST') throw e;
      try { if (Date.now() - fs.statSync(lock).mtimeMs > 30000) fs.rmdirSync(lock); } catch { /* released meanwhile */ }
      if (i >= retries) throw new Error(`lock timeout on ${file}`);
      sleep(100);
    }
  }
  try {
    let cur; try { cur = JSON.parse(fs.readFileSync(file, 'utf8')); } catch { cur = undefined; }
    const next = fn(cur);
    const tmp = `${file}.${process.pid}.${Date.now()}.tmp`;
    fs.writeFileSync(tmp, `${JSON.stringify(next, null, 2)}\n`);
    fs.renameSync(tmp, file);
    return next;
  } finally { try { fs.rmdirSync(lock); } catch { /* gone */ } }
}
