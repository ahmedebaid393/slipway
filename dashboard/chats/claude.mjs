// Claude Code chats (CLI and the VS Code/Cursor extension share these transcripts): ~/.claude/projects/<slug>/<id>.jsonl.
// Reuses the incremental transcript reader that the agent pages use. Continue: `claude --resume <id>` in its folder.
import fs from 'node:fs';
import path from 'node:path';
import os from 'node:os';
import { readTranscript } from '../transcript.mjs';

const root = () => path.join(os.homedir(), '.claude', 'projects');
const firstLine = (s) => String(s || '').split('\n').find((l) => l.trim())?.trim() || '';

export function list({ worktrees } = {}) {
  const out = [];
  let dirs = [];
  try { dirs = fs.readdirSync(root()); } catch { return out; }
  for (const d of dirs) {
    let files = [];
    try { files = fs.readdirSync(path.join(root(), d)).filter((f) => f.endsWith('.jsonl')); } catch { continue; }
    for (const f of files) {
      const t = readTranscript(path.join(root(), d, f));
      if (!t || !t.sessionId) continue;
      const said = t.events.filter((e) => e.kind === 'prompt' || e.kind === 'say').length;
      if (!said) continue;
      const cwd = t.cwd || null;
      const run = !!(worktrees && cwd && cwd.startsWith(`${worktrees}/`)) || /^#\s*\w+\s+task/i.test(t.prompt || '');
      out.push({
        source: 'claude', id: t.sessionId, file: path.join(root(), d, f),
        title: t.title || firstLine(t.prompt).slice(0, 120) || 'Untitled chat',
        preview: firstLine(t.prompt).slice(0, 240), cwd, startedAt: t.firstTs, updatedAt: t.lastTs || new Date(t.mtimeMs).toISOString(),
        messages: said, model: t.model, agentRun: run,
        continue: cwd ? { cmd: `claude --resume ${t.sessionId}`, cwd } : null,
      });
    }
  }
  return out;
}

export function messages(item) {
  const t = readTranscript(item.file);
  if (!t) return [];
  return t.events.filter((e) => e.kind === 'prompt' || e.kind === 'say' || e.kind === 'tool').map((e) => (e.kind === 'tool'
    ? { role: 'tool', verb: e.verb, text: e.summary || e.name || '', detail: e.detail || '', err: !!e.result?.isError, at: e.ts }
    : { role: e.kind === 'prompt' ? 'you' : 'agent', text: e.text, at: e.ts }));
}
