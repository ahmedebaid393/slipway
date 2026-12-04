// lock.mjs: one owner per ticket (~/.slipway/<KEY>/run.lock), the same file skills/slipway/scripts/slipway-lock.sh uses.
// slipway-ui's owner is `ui:<runId>` with this server's pid; a terminal session is `term:<pid>`. A lock is stale when
// its pid is dead or its heartbeat is older than STALE_MS: anyone may take a stale lock. A live one is taken away
// only by the user (takeOver, the "Take over" button).
import fs from 'node:fs';
import path from 'node:path';

export const STALE_MS = 30 * 60e3;
const file = (key) => path.join(process.env.HOME, '.slipway', key, 'run.lock');
const httpError = (code, msg) => Object.assign(new Error(msg), { code });
const alive = (pid) => { if (!Number.isInteger(pid) || pid <= 1) return false; try { process.kill(pid, 0); return true; } catch (e) { return e.code === 'EPERM'; } };
const iso = () => new Date().toISOString().replace(/\.\d+Z$/, 'Z');

// The lock as {owner, pid, startedAt, heartbeat, what, stale}, or null when nobody holds it.
export function read(key, now = Date.now()) {
  let l; try { l = JSON.parse(fs.readFileSync(file(key), 'utf8')); } catch { return null; }
  const hb = Date.parse(l.heartbeat);
  return { ...l, stale: !alive(l.pid) || !(now - hb <= STALE_MS) };
}

// Take the lock for `owner`; refuses (409) when someone else holds it live. Returns the lock.
export function acquire(key, { owner, what, pid = process.pid }) {
  const cur = read(key);
  if (cur && cur.owner !== owner) {
    if (!cur.stale) throw httpError(409, `${key} is held by ${cur.owner.startsWith('term:') ? 'a terminal session' : 'another slipway-ui run'} since ${cur.startedAt} (${cur.what}). Finish it there, or press Take over.`);
    fs.rmSync(file(key), { force: true });
  }
  const l = { owner, pid, startedAt: iso(), heartbeat: iso(), what };
  fs.mkdirSync(path.dirname(file(key)), { recursive: true });
  try { fs.writeFileSync(file(key), `${JSON.stringify(l)}\n`, { flag: cur?.owner === owner ? 'w' : 'wx' }); } catch (e) {
    if (e.code === 'EEXIST') throw httpError(409, `${key} was just taken by someone else`);
    throw e;
  }
  return l;
}
export function heartbeat(key, owner) {
  const l = read(key); if (!l || l.owner !== owner) return;
  const { stale, ...rest } = l;
  const tmp = `${file(key)}.${process.pid}.tmp`;
  try { fs.writeFileSync(tmp, `${JSON.stringify({ ...rest, heartbeat: iso() })}\n`); fs.renameSync(tmp, file(key)); } catch { /* best effort */ }
}
export function release(key, owner) {
  const l = read(key);
  if (l && (l.owner === owner || l.stale)) fs.rmSync(file(key), { force: true });
}
// The user's button: remove the lock whoever holds it.
export function takeOver(key) { const l = read(key); fs.rmSync(file(key), { force: true }); return l; }
