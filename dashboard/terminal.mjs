// Terminals inside slipway-ui: real shells (node-pty) behind a WebSocket, so you need nothing else open.
// - Only for the launch link: the upgrade checks Host, same Origin and the slipway_ui token cookie (server.mjs), plus
//   the "slipway-term" subprotocol (a page on another site can't open it). Agents are denied by the guard.
// - Your login shell, in a folder under your home, with slipway-ui's environment minus any Claude Code session identity
//   (cleanEnv). At most MAX terminals. Each keeps SCROLLBACK of output, so a reloaded page re-attaches with history.
// - Nothing typed or printed is logged or stored on disk.
// Protocol (JSON text frames): client {t:'open', id?, cwd?, cmd?, cols, rows} | {t:'in', d} | {t:'resize', cols, rows}
// | {t:'close'}; server {t:'ready', id, title, cwd} | {t:'out', d} | {t:'exit', code} | {t:'error', msg}.
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import crypto from 'node:crypto';
import { createRequire } from 'node:module';
import { cleanEnv } from './conductor.mjs';

const require = createRequire(import.meta.url);
export const MAX = 6;
const SCROLLBACK = 256 * 1024;
const terms = new Map(); // id -> { id, pty, buf, cwd, title, sockets:Set, createdAt }
let pty = null;

function loadPty() {
  if (pty) return pty;
  // npm can leave node-pty's prebuilt spawn-helper without its execute bit ("posix_spawnp failed")
  const helper = path.join(path.dirname(require.resolve('node-pty/package.json')), 'prebuilds', `${process.platform}-${process.arch}`, 'spawn-helper');
  try { const st = fs.statSync(helper); if (!(st.mode & 0o100)) fs.chmodSync(helper, st.mode | 0o755); } catch { /* built from source */ }
  pty = require('node-pty');
  return pty;
}

const HOME = () => os.homedir();
export function safeCwd(cwd) {
  const home = path.resolve(HOME());
  const c = cwd ? path.resolve(String(cwd).replace(/^~(?=$|\/)/, home)) : home;
  return (c === home || c.startsWith(`${home}${path.sep}`)) && fs.existsSync(c) && fs.statSync(c).isDirectory() ? c : home;
}

export const count = () => terms.size;
export const list = () => [...terms.values()].map((t) => ({ id: t.id, title: t.title, cwd: t.cwd.replace(HOME(), '~'), createdAt: t.createdAt, attached: t.sockets.size }));

function create({ cwd, cmd, cols = 100, rows = 30 }) {
  if (terms.size >= MAX) throw new Error(`at most ${MAX} terminals; close one first`);
  const dir = safeCwd(cwd);
  const shell = process.env.SHELL && fs.existsSync(process.env.SHELL) ? process.env.SHELL : '/bin/zsh';
  const env = { ...cleanEnv(), TERM: 'xterm-256color', COLORTERM: 'truecolor', SLIPWAY_UI_TERMINAL: '1' };
  // cmd (e.g. a chat's resume command) runs in an interactive login shell, which stays open when it ends
  const args = cmd ? ['-l', '-i', '-c', `${cmd}; exec ${shell} -l -i`] : ['-l', '-i'];
  const p = loadPty().spawn(shell, args, { name: 'xterm-256color', cols: clamp(cols, 20, 500), rows: clamp(rows, 5, 200), cwd: dir, env });
  const t = { id: `t${crypto.randomBytes(4).toString('hex')}`, pty: p, buf: '', cwd: dir, title: cmd ? String(cmd).slice(0, 60) : path.basename(dir) || '~', sockets: new Set(), createdAt: new Date().toISOString() };
  p.onData((d) => {
    t.buf = (t.buf + d).slice(-SCROLLBACK);
    for (const ws of t.sockets) send(ws, { t: 'out', d });
  });
  p.onExit(({ exitCode }) => {
    for (const ws of t.sockets) { send(ws, { t: 'exit', code: exitCode }); ws.close(1000, 'shell exited'); }
    terms.delete(t.id);
  });
  terms.set(t.id, t);
  return t;
}

const clamp = (n, a, b) => Math.max(a, Math.min(b, Math.round(+n || a)));
const send = (ws, m) => { if (ws.readyState === 1) ws.send(JSON.stringify(m)); };

// One WebSocket = one terminal view. The first message opens a new terminal or attaches to an existing one.
export function attach(ws) {
  let t = null;
  ws.on('message', (raw) => {
    let m; try { m = JSON.parse(String(raw)); } catch { return; }
    try {
      if (!t) {
        if (m.t !== 'open') return;
        t = m.id ? terms.get(String(m.id)) : create(m);
        if (!t) { send(ws, { t: 'error', msg: 'that terminal has ended' }); ws.close(1000); return; }
        t.sockets.add(ws);
        if (m.id && m.cols) t.pty.resize(clamp(m.cols, 20, 500), clamp(m.rows, 5, 200));
        send(ws, { t: 'ready', id: t.id, title: t.title, cwd: t.cwd.replace(HOME(), '~') });
        if (t.buf) send(ws, { t: 'out', d: t.buf });
        return;
      }
      if (m.t === 'in' && typeof m.d === 'string') t.pty.write(m.d.slice(0, 64 * 1024));
      else if (m.t === 'resize') t.pty.resize(clamp(m.cols, 20, 500), clamp(m.rows, 5, 200));
      else if (m.t === 'close') { t.pty.kill(); }
    } catch (e) { send(ws, { t: 'error', msg: String(e.message) }); if (!t) ws.close(1000); }
  });
  ws.on('close', () => { t?.sockets.delete(ws); });
}

export function killAll() { for (const t of terms.values()) { try { t.pty.kill(); } catch { /* gone */ } } }
