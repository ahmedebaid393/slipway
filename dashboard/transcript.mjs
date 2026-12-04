// transcript.mjs: incremental, read-only reader for Claude Code session transcripts (~/.claude/projects/**.jsonl).
// Each call reads only the bytes appended since the last call and turns them into plain-language events.
// Cursor runs (~/.slipway/<KEY>/transcripts/*.ndjson: the stream-json lines, each stamped with `timestamp` by slipway) are
// first turned into Claude Code's entries (fromCursor), so both read alike.
import fs from 'node:fs';
import { StringDecoder } from 'node:string_decoder';
import { KEY_ANY } from './keys.mjs';

const MAX_EVENTS = 3000;
const cache = new Map(); // path -> { offset, decoder, rest, t }

const trunc = (s, n) => (typeof s === 'string' && s.length > n ? `${s.slice(0, n)}\n… (${s.length - n} more characters)` : s ?? '');
const keysIn = (s) => [...new Set(String(s).match(KEY_ANY) || [])];

function newState(path) {
  return {
    path, firstTs: null, lastTs: null, mtimeMs: 0, cwd: null, sessionId: null, model: null, title: null,
    prompt: null, events: [], toolIndex: new Map(), seenMsg: new Set(), todos: null, keys: new Set(), mentions: new Set(), busy: false,
    counts: { tools: 0, errors: 0, turns: 0 }, tokens: { input: 0, output: 0, cacheRead: 0, cacheWrite: 0 },
    lastSay: null,
    // Uncapped (unlike events), for effort accounting: one timestamp per active second, one usage row per API message.
    activity: [], usage: [],
  };
}

export function readTranscript(path) {
  let st;
  try { st = fs.statSync(path); } catch { return null; }
  let c = cache.get(path);
  if (!c || st.size < c.offset) {
    c = { offset: 0, decoder: new StringDecoder('utf8'), rest: '', t: newState(path) };
    cache.set(path, c);
  }
  if (st.size > c.offset) {
    const len = st.size - c.offset;
    const buf = Buffer.alloc(len);
    const fd = fs.openSync(path, 'r');
    try { fs.readSync(fd, buf, 0, len, c.offset); } finally { fs.closeSync(fd); }
    c.offset = st.size;
    const lines = (c.rest + c.decoder.write(buf)).split('\n');
    c.rest = lines.pop();
    const cursor = path.endsWith('.ndjson');
    for (const line of lines) {
      if (!line) continue;
      let e;
      try { e = JSON.parse(line); } catch { continue; }
      try { for (const x of cursor ? fromCursor(c.t, e) : [e]) ingest(c.t, x); } catch { /* one odd line never breaks the view */ }
    }
    if (c.t.events.length > MAX_EVENTS) c.t.events.splice(0, c.t.events.length - MAX_EVENTS);
  }
  c.t.mtimeMs = st.mtimeMs;
  return c.t;
}

function textOf(content) {
  if (typeof content === 'string') return content;
  if (Array.isArray(content)) return content.map((x) => (typeof x === 'string' ? x : x?.text ?? (x?.type === 'image' ? '[image]' : ''))).join('\n');
  return '';
}

function push(t, ev) { t.events.push(ev); return ev; }

function ingest(t, e) {
  const ts = e.timestamp || null;
  if (ts) {
    t.firstTs ??= ts; t.lastTs = ts;
    const sec = Math.floor(Date.parse(ts) / 1000) * 1000;
    if (sec && sec !== t.activity.at(-1)) t.activity.push(sec);
  }
  if (e.cwd && !t.cwd) t.cwd = e.cwd;
  if (e.sessionId && !t.sessionId) t.sessionId = e.sessionId;
  switch (e.type) {
    case 'ai-title': t.title = e.aiTitle || t.title; return;
    case 'queue-operation':
      if (e.operation === 'enqueue' && typeof e.content === 'string' && t.prompt == null) {
        t.prompt = trunc(e.content, 20000);
        if (/^\/(slipway|intent|spec|plan-intent|review-intent)/.test(e.content.trim())) keysIn(e.content.slice(0, 300)).forEach((k) => t.keys.add(k));
        push(t, { kind: 'prompt', ts, text: trunc(e.content, 6000) });
      }
      return;
    case 'user': if (!e.isMeta) t.busy = true; return ingestUser(t, e, ts);
    case 'assistant': return ingestAssistant(t, e, ts);
    case 'system':
      if (typeof e.content === 'string' && e.content.trim()) push(t, { kind: 'system', ts, text: trunc(e.content, 2000) });
      return;
    default: return;
  }
}

function ingestUser(t, e, ts) {
  const content = e.message?.content;
  if (typeof content === 'string') return userText(t, content, ts, e.isMeta);
  if (!Array.isArray(content)) return;
  for (const item of content) {
    if (item?.type === 'tool_result') {
      const ev = t.toolIndex.get(item.tool_use_id);
      const result = { isError: !!item.is_error, text: trunc(textOf(item.content), 4000) };
      if (result.isError) t.counts.errors++;
      if (ev) ev.result = result;
    } else if (item?.type === 'text') userText(t, item.text, ts, e.isMeta);
  }
}

function userText(t, text, ts, isMeta) {
  if (!text || isMeta) return;
  // slash commands typed by the user: <command-name>/slipway</command-name> … <command-args>PROJ-1234 …</command-args>
  const cmd = text.match(/<command-name>\/?([\w:-]+)<\/command-name>(?:[\s\S]*?<command-args>([^<]*)<\/command-args>)?/);
  if (cmd) {
    const line = `/${cmd[1]} ${cmd[2] || ''}`.trim();
    if (/^(slipway|intent|spec|plan-intent|review-intent)/.test(cmd[1])) keysIn(cmd[2] || '').forEach((k) => (t.prompt == null ? t.keys : t.mentions).add(k));
    if (t.prompt == null || t.prompt === line) { t.prompt = line; if (t.events.at(-1)?.text === line) return; }
    push(t, { kind: 'prompt', ts, text: line });
    return;
  }
  if (/^<task-notification>/.test(text.trim())) {
    const tag = (n) => text.match(new RegExp(`<${n}>([\\s\\S]*?)</${n}>`))?.[1]?.trim();
    push(t, { kind: 'system', ts, text: `Background task ${tag('status') || 'update'}${tag('summary') ? `: ${tag('summary')}` : ''}` });
    return;
  }
  if (/^<(local-command|command-|system-reminder)/.test(text.trim())) return;
  if (/^\[Request interrupted/.test(text.trim())) t.busy = false;
  if (t.prompt == null) { t.prompt = trunc(text, 20000); keysIn(text.slice(0, 2000)).forEach((k) => (/^\/(slipway|intent|spec|plan-intent|review-intent)/.test(text.trim()) ? t.keys : t.mentions).add(k)); }
  push(t, { kind: 'prompt', ts, text: trunc(text, 6000) });
}

function ingestAssistant(t, e, ts) {
  const m = e.message || {};
  if (m.model && m.model !== '<synthetic>') t.model = m.model;
  if (m.id && !t.seenMsg.has(m.id)) {
    t.seenMsg.add(m.id);
    t.counts.turns++;
    const u = m.usage || {};
    t.tokens.input += u.input_tokens || 0;
    t.tokens.output += u.output_tokens || 0;
    t.tokens.cacheRead += u.cache_read_input_tokens || 0;
    t.tokens.cacheWrite += u.cache_creation_input_tokens || 0;
    if (m.model && m.model !== '<synthetic>') {
      t.usage.push({ ms: ts ? Date.parse(ts) : 0, model: m.model, input: u.input_tokens || 0, output: u.output_tokens || 0, cacheRead: u.cache_read_input_tokens || 0, cacheWrite: u.cache_creation_input_tokens || 0 });
    }
  }
  if ((m.content || []).length) t.busy = (m.content || []).some((c) => c.type === 'tool_use');
  for (const c of m.content || []) {
    if (c.type === 'text' && c.text?.trim()) {
      t.lastSay = trunc(c.text, 400);
      push(t, { kind: 'say', ts, text: trunc(c.text, 8000) });
    } else if (c.type === 'tool_use') {
      t.counts.tools++;
      const d = describe(c.name, c.input || {}, t.cwd);
      if (c.name === 'TodoWrite' && Array.isArray(c.input?.todos)) t.todos = c.input.todos.map((x) => ({ text: x.content, status: x.status }));
      if (c.name === 'Skill' && /^(slipway|intent|spec|plan-intent|review-intent)/.test(c.input?.skill || '')) keysIn(c.input?.args).forEach((k) => t.mentions.add(k));
      const ev = push(t, { kind: 'tool', ts, id: c.id, name: c.name, verb: d.verb, summary: d.summary, detail: d.detail, result: null });
      t.toolIndex.set(c.id, ev);
    }
  }
}

// A Cursor stream-json line as Claude Code transcript entries: a tool call's start is a tool_use, its end a tool_result.
const CURSOR_TOOLS = { shellToolCall: 'Bash', readToolCall: 'Read', editToolCall: 'Edit', writeToolCall: 'Write', deleteToolCall: 'Write', grepToolCall: 'Grep', globToolCall: 'Glob', askQuestionToolCall: 'AskUserQuestion', taskToolCall: 'Task' };
function cursorTool(kind, a) {
  const name = CURSOR_TOOLS[kind];
  switch (name) {
    case 'Bash': return { name, input: { command: a.command } };
    case 'Read': return { name, input: { file_path: a.path } };
    case 'Edit': case 'Write': return { name: 'Write', input: { file_path: a.path, content: a.fileText ?? a.content ?? '' } };
    case 'Grep': return { name, input: { pattern: a.pattern, path: a.path, glob: a.glob } };
    case 'Glob': return { name, input: { pattern: a.globPattern ?? a.pattern, path: a.targetDirectory ?? a.path } };
    case 'AskUserQuestion': return { name, input: { questions: (a.questions || []).map((q) => ({ question: q.prompt })) } };
    case 'Task': return { name, input: { description: a.description, prompt: a.prompt, subagent_type: a.subagentType } };
    default: {
      if (kind === 'mcpToolCall' && a.name) { const [server, ...tool] = String(a.name).split('-'); return { name: `mcp__${server}__${tool.join('-')}`, input: a.args || {} }; }
      return { name: kind.replace(/ToolCall$/, ''), input: a };
    }
  }
}
function cursorResult(r) {
  if (r.rejected) return { isError: true, text: `refused${r.rejected.reason ? `: ${r.rejected.reason}` : ' (not allowed)'}` };
  const s = r.success;
  if (s) return { isError: Number(s.exitCode) > 0, text: [s.stdout, s.stderr].filter(Boolean).join('\n') || (s.content ? JSON.stringify(s.content) : '') };
  return { isError: true, text: JSON.stringify(r) };
}
function fromCursor(t, m) {
  const timestamp = m.timestamp || (m.timestamp_ms ? new Date(m.timestamp_ms).toISOString() : null);
  const base = { timestamp, sessionId: m.session_id };
  if (m.type === 'system' && m.subtype === 'init') { t.model = m.model || t.model; return [{ ...base, cwd: m.cwd }]; }
  if (m.type === 'user' || m.type === 'assistant') return [{ ...base, type: m.type, message: m.message }];
  if (m.type === 'result') { t.busy = false; return [base]; }
  if (m.type !== 'tool_call') return timestamp ? [base] : [];
  const [kind, b] = Object.entries(m.tool_call || {})[0] || [];
  if (!b) return [];
  if (m.subtype === 'started') {
    const { name, input } = cursorTool(kind, b.args || {});
    return [{ ...base, type: 'assistant', message: { content: [{ type: 'tool_use', id: m.call_id, name, input }] } }];
  }
  const r = cursorResult(b.result || {});
  return [{ ...base, type: 'user', isMeta: true, message: { content: [{ type: 'tool_result', tool_use_id: m.call_id, is_error: r.isError, content: r.text }] } }];
}

function rel(p, cwd) {
  if (!p) return '';
  if (cwd && p.startsWith(`${cwd}/`)) return p.slice(cwd.length + 1);
  const home = process.env.HOME;
  return home && p.startsWith(home) ? `~${p.slice(home.length)}` : p;
}

// Plain words for a tool call: verb (badge), summary (one line) and detail (shown on expand).
export function describe(name, i, cwd) {
  const one = (s) => String(s ?? '').split('\n')[0].slice(0, 200);
  switch (name) {
    case 'Bash': return { verb: 'Ran', summary: i.description || one(i.command), detail: trunc(i.command, 4000) };
    case 'Read': return { verb: 'Read', summary: rel(i.file_path, cwd), detail: '' };
    case 'Edit': return { verb: 'Edited', summary: rel(i.file_path, cwd), detail: diff(i.old_string, i.new_string) };
    case 'MultiEdit': return { verb: 'Edited', summary: `${rel(i.file_path, cwd)} (${(i.edits || []).length} changes)`, detail: (i.edits || []).map((x) => diff(x.old_string, x.new_string)).join('\n\n') };
    case 'Write': return { verb: 'Wrote', summary: `${rel(i.file_path, cwd)} (${String(i.content ?? '').split('\n').length} lines)`, detail: trunc(i.content, 4000) };
    case 'NotebookEdit': return { verb: 'Edited', summary: rel(i.notebook_path, cwd), detail: trunc(i.new_source, 2000) };
    case 'Grep': return { verb: 'Searched', summary: `for "${i.pattern}"${i.path ? ` in ${rel(i.path, cwd)}` : ''}${i.glob ? ` (${i.glob})` : ''}`, detail: '' };
    case 'Glob': return { verb: 'Listed', summary: `files matching ${i.pattern}${i.path ? ` in ${rel(i.path, cwd)}` : ''}`, detail: '' };
    case 'TodoWrite': {
      const todos = i.todos || [];
      const done = todos.filter((x) => x.status === 'completed').length;
      const now = todos.find((x) => x.status === 'in_progress');
      return { verb: 'Planned', summary: `checklist ${done}/${todos.length} done${now ? ` · now: ${now.activeForm || now.content}` : ''}`, detail: todos.map((x) => `${x.status === 'completed' ? '✓' : x.status === 'in_progress' ? '▸' : '·'} ${x.content}`).join('\n') };
    }
    case 'Agent': case 'Task': return { verb: 'Delegated', summary: `${i.subagent_type || 'subagent'}: ${i.description || ''}`, detail: trunc(i.prompt, 3000) };
    case 'Skill': return { verb: 'Skill', summary: `/${i.skill}${i.args ? ` ${i.args}` : ''}`, detail: '' };
    case 'WebFetch': return { verb: 'Fetched', summary: i.url, detail: i.prompt || '' };
    case 'WebSearch': return { verb: 'Searched', summary: `the web for "${i.query}"`, detail: '' };
    case 'AskUserQuestion': return { verb: 'Asked', summary: (i.questions || []).map((q) => q.question).join(' · '), detail: JSON.stringify(i.questions, null, 2) };
    default:
      if (name.startsWith('mcp__atlassian__')) return { verb: 'Jira', summary: `${name.slice(16)} ${i.issueIdOrKey || i.name || i.jql || ''}`.trim(), detail: trunc(JSON.stringify(i, null, 2), 3000) };
      if (name.startsWith('mcp__')) return { verb: 'Tool', summary: name.replace(/^mcp__/, '').replace(/__/g, ' · '), detail: trunc(JSON.stringify(i, null, 2), 3000) };
      return { verb: 'Tool', summary: name, detail: trunc(JSON.stringify(i, null, 2), 3000) };
  }
}

function diff(a, b) {
  const minus = String(a ?? '').split('\n').map((l) => `- ${l}`);
  const plus = String(b ?? '').split('\n').map((l) => `+ ${l}`);
  return trunc([...minus, ...plus].join('\n'), 4000);
}
