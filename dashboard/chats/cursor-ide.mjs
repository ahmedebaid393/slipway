// Cursor IDE chats, from Cursor's own database (globalStorage/state.vscdb), opened read-only with Node's built-in
// SQLite. A chat is composerData:<id>; its messages are bubbleId:<id>:<bubble> (type 1 = you, 2 = the assistant).
// Cursor can only continue a chat inside the IDE, so the action is "Open in Cursor".
import fs from 'node:fs';
import path from 'node:path';
import os from 'node:os';

const DB = () => path.join(os.homedir(), 'Library/Application Support/Cursor/User/globalStorage/state.vscdb');
let sqlite = null;
async function open() {
  sqlite ??= (await import('node:sqlite')).DatabaseSync;
  return new sqlite(DB(), { readOnly: true });
}
const iso = (ms) => (Number.isFinite(+ms) && +ms > 0 ? new Date(+ms).toISOString() : null);

export async function list() {
  if (!fs.existsSync(DB())) return [];
  const db = await open();
  try {
    const rows = db.prepare(`select substr(key, 14) id, json_extract(value, '$.name') name, json_extract(value, '$.createdAt') created,
      json_extract(value, '$.lastUpdatedAt') updated, json_extract(value, '$.workspaceIdentifier.uri.fsPath') folder,
      json_array_length(value, '$.fullConversationHeadersOnly') n, json_extract(value, '$.unifiedMode') mode
      from cursorDiskKV where key like 'composerData:%' and json_array_length(value, '$.fullConversationHeadersOnly') > 0`).all();
    return rows.map((r) => ({
      source: 'cursor-ide', id: String(r.id), title: r.name || 'Untitled chat', preview: '', cwd: r.folder || null,
      startedAt: iso(r.created), updatedAt: iso(r.updated) || iso(r.created), messages: r.n, mode: r.mode || null,
      continue: null, open: { folder: r.folder || null },
    }));
  } finally { db.close(); }
}

export async function messages(item) {
  if (!/^[0-9a-f-]{36}$/.test(item.id)) return [];
  const db = await open();
  try {
    const rows = db.prepare('select value from cursorDiskKV where key >= ? and key < ?').all(`bubbleId:${item.id}:`, `bubbleId:${item.id};`);
    return rows.map((r) => { try { return JSON.parse(r.value); } catch { return null; } })
      .filter((b) => b && (b.type === 1 || b.type === 2) && String(b.text || '').trim())
      .map((b) => ({ role: b.type === 1 ? 'you' : 'agent', text: String(b.text), at: b.createdAt || null }))
      .sort((a, b) => String(a.at).localeCompare(String(b.at)));
  } finally { db.close(); }
}
