// The Chats tab: every chat of the agents you chose at install, grouped by agent, newest first.
// - Only agents on the repo's allowlist (settings/agents.json) AND in your ~/.claude/slipway.json "chats.sources"
//   are read. Anything else (e.g. a personal tool) is never opened, even if someone adds it to the config.
// - Summaries are kept in ~/.slipway/chats-index.json (mode 600), so the tab is full as soon as slipway-ui starts, and are
//   refreshed in the background. Messages are read only when you open a chat. Nothing leaves this machine.
import fs from 'node:fs';
import path from 'node:path';
import os from 'node:os';
import * as claude from './claude.mjs';
import * as cursorIde from './cursor-ide.mjs';

const HERE = path.dirname(new URL(import.meta.url).pathname);
const ADAPTERS = { claude, 'cursor-ide': cursorIde };
const REFRESH_MS = 60e3;
const indexFile = () => path.join(os.homedir(), '.slipway', 'chats-index.json');
const readJson = (f, d) => { try { return JSON.parse(fs.readFileSync(f, 'utf8')); } catch { return d; } };
const expand = (p) => String(p).replace(/^~(?=\/|$)/, os.homedir());

export function allowlist() {
  return (readJson(path.join(HERE, '../../settings/agents.json'), { agents: [] }).agents || []);
}
// The agents to read: chosen by you, on the allowlist, with an adapter. Missing config = none.
export function sources() {
  const chosen = readJson(path.join(os.homedir(), '.claude', 'slipway.json'), {})?.chats?.sources;
  if (!Array.isArray(chosen)) return [];
  return allowlist().filter((a) => a.adapter && ADAPTERS[a.id] && chosen.includes(a.id));
}
export const detected = () => allowlist().filter((a) => (a.detect || []).every((p) => fs.existsSync(expand(p))));

const when = (x) => Date.parse(x?.updatedAt || x?.startedAt || '') || 0;
const newestFirst = (x, y) => when(y) - when(x);

let state = null; // { at, groups: { [source]: { items, error } } }
let refreshing = null;

async function build() {
  const worktrees = readJson(path.join(os.homedir(), '.claude', 'slipway.json'), {})?.worktrees;
  const groups = {};
  for (const a of sources()) {
    try {
      const items = (await ADAPTERS[a.id].list({ worktrees: worktrees ? expand(worktrees) : null })).filter((x) => x && x.id);
      items.sort(newestFirst);
      groups[a.id] = { name: a.name, items, error: null };
    } catch (e) { groups[a.id] = { name: a.name, items: state?.groups?.[a.id]?.items || [], error: `couldn't read: ${String(e.message).slice(0, 160)}` }; }
  }
  state = { at: new Date().toISOString(), groups };
  try {
    fs.mkdirSync(path.dirname(indexFile()), { recursive: true });
    fs.writeFileSync(indexFile(), JSON.stringify(state), { mode: 0o600 });
    fs.chmodSync(indexFile(), 0o600);
  } catch { /* best effort */ }
  return state;
}

export function refresh() { refreshing ??= build().finally(() => { refreshing = null; }); return refreshing; }

// The list for the page: answer from what we have, refresh in the background when it's older than a minute.
export async function listAll() {
  if (!state) {
    const saved = readJson(indexFile(), null);
    const ids = new Set(sources().map((a) => a.id));
    if (saved?.groups) state = { ...saved, groups: Object.fromEntries(Object.entries(saved.groups).filter(([k]) => ids.has(k))) };
  }
  if (!state) await refresh();
  else if (Date.now() - Date.parse(state.at) > REFRESH_MS) refresh();
  return {
    at: state.at,
    // newest first: the chats inside each agent, and the agents by their latest chat
    groups: sources().map((a) => {
      const g = state.groups[a.id] || { name: a.name, items: [], error: 'not read yet' };
      return { source: a.id, name: a.name, count: g.items.length, error: g.error, items: g.items.map(({ file, ...x }) => x).sort(newestFirst) };
    }).sort((x, y) => when(y.items[0]) - when(x.items[0])),
  };
}

export async function chat(source, id) {
  if (!sources().some((a) => a.id === source)) return null;
  const item = state?.groups?.[source]?.items.find((x) => x.id === id) || (await refresh()).groups?.[source]?.items.find((x) => x.id === id);
  if (!item) return null;
  const all = await ADAPTERS[source].messages(item);
  const msgs = all.slice(-400).map((m) => ({ ...m, text: String(m.text).slice(0, 12000), ...(m.detail ? { detail: String(m.detail).slice(0, 12000) } : {}) }));
  const { file, ...pub } = item;
  return { item: pub, messages: msgs, truncated: all.length > msgs.length };
}
