// cursor.mjs: a slipway-ui run on Cursor. `agent -p /slipway <KEY>` in its own folder ~/.slipway/coordinator, read as a
// stream of messages shaped like the Claude Agent SDK's (init, result), so conductor.mjs handles both alike.
//
// Cursor's CLI has no canUseTool: a headless run refuses every command that isn't allowed, and answers AskQuestion with
// "skipped". So:
// - The allowed commands are the skills' own allowed-tools (Bash(git -C *) → Shell(git:-C *)), written with the ones you
//   allowed always or once into ~/.slipway/coordinator/.cursor/cli.json before each run. Only that folder gets them.
// - A refused command (no reason: not on the list) or a question stops the run at once and comes back as one message
//   ({type: 'blocked'} / {type: 'ask'}); the conductor shows it as a card and resumes the session with your answer.
//   A refusal with a reason (the guard, a deny rule) is final and never becomes a card.
// - The stream is kept in ~/.slipway/<KEY>/transcripts/cursor-<session>.ndjson, each line stamped with `timestamp`
//   (Cursor's lines mostly carry none); transcript.mjs reads it.
import fs from 'node:fs';
import path from 'node:path';
import readline from 'node:readline';
import { spawn, execFileSync } from 'node:child_process';
import { config } from './config.mjs';

const HOME = () => process.env.HOME;
const HERE = path.dirname(new URL(import.meta.url).pathname);
const SKILLS = path.join(HERE, '../skills');
const CONFIG_SH = path.join(SKILLS, 'slipway/scripts/slipway-config.sh');
export const workspace = () => path.join(HOME(), '.slipway', 'coordinator');
const alwaysFile = () => path.join(workspace(), 'allow-always.json');
const readJson = (f, dflt) => { try { return JSON.parse(fs.readFileSync(f, 'utf8')); } catch { return dflt; } };

// One function from slipway-config.sh, e.g. slipwayConfig('slipway_resolve_model', 'reason', 'cursor').
export function slipwayConfig(fn, ...args) {
  // sourced as $1, not $0: as $0 the script would think it was run directly and print its summary
  return execFileSync('bash', ['-c', `. "$1"; shift; ${fn} "$@"`, 'slipway-ui', CONFIG_SH, ...args], { encoding: 'utf8', timeout: 10000 }).trim();
}

// The skills' allowed-tools as Cursor permission entries. Read, Grep and Glob need none; Write goes to ~/.slipway only;
// Skill, Agent, AskUserQuestion and the Cron tools have no Cursor permission.
export function skillPermissions(skillsDir = SKILLS) {
  const out = new Set([`Write(${HOME()}/.slipway/**)`]);
  let dirs = [];
  try { dirs = fs.readdirSync(skillsDir); } catch { /* none */ }
  for (const d of dirs) {
    let md = '';
    try { md = fs.readFileSync(path.join(skillsDir, d, 'SKILL.md'), 'utf8'); } catch { continue; }
    const line = md.match(/^allowed-tools:\s*(.+)$/m)?.[1] || '';
    for (const tool of line.split(/,\s*/)) {
      const bash = tool.match(/^Bash\((.+)\)$/);
      if (bash) {
        const [base, ...rest] = bash[1].split(' ');
        const args = rest.join(' ');
        for (const b of base.startsWith('~/') ? [base, path.join(HOME(), base.slice(2))] : [base]) {
          out.add(!args || args === '*' ? `Shell(${b})` : `Shell(${b}:${args})`);
        }
      } else if (tool.startsWith('mcp__')) {
        const [, server, name] = tool.split('__');
        out.add(`Mcp(${server}:${name})`);
      }
    }
  }
  return [...out];
}

export const alwaysAllowed = () => readJson(alwaysFile(), []);
export function allowAlways(entries) {
  fs.mkdirSync(workspace(), { recursive: true });
  fs.writeFileSync(alwaysFile(), `${JSON.stringify([...new Set([...alwaysAllowed(), ...entries])], null, 2)}\n`);
}

function writePermissions(once) {
  const dir = path.join(workspace(), '.cursor');
  fs.mkdirSync(dir, { recursive: true });
  const allow = [...new Set([...skillPermissions(), ...alwaysAllowed(), ...once])];
  fs.writeFileSync(path.join(dir, 'cli.json'), `${JSON.stringify({ permissions: { allow, deny: [] } }, null, 2)}\n`);
}

// What a refused tool call needs, as permission entries, and how to say it in a card.
function refused(call) {
  const [name, body] = Object.entries(call || {})[0] || [];
  const rej = body?.result?.rejected;
  if (!rej || String(rej.reason || '').trim()) return null;
  if (name === 'shellToolCall') {
    const cmds = body.args?.parsingResult?.executableCommands || [];
    const permissions = cmds.map((c) => {
      const args = (c.args || []).map((a) => a.value).join(' ');
      return args ? `Shell(${c.name}:${args})` : `Shell(${c.name})`;
    });
    return { verb: 'Run', what: String(body.args?.command || rej.command || ''), permissions };
  }
  const file = body.args?.path || body.args?.filePath || body.args?.file_path;
  if (file) return { verb: 'Write', what: String(file), permissions: [`Write(${file})`] };
  return null;
}

function translate(m) {
  if (m.type === 'system' && m.subtype === 'init') return { type: 'system', subtype: 'init', session_id: m.session_id };
  if (m.type === 'result') return { type: 'result', subtype: m.subtype, is_error: !!m.is_error, result: m.result, total_cost_usd: null };
  if (m.type !== 'tool_call') return null;
  const ask = m.tool_call?.askQuestionToolCall?.args;
  if (m.subtype === 'started' && ask) {
    return {
      type: 'ask',
      questions: (ask.questions || []).map((q) => ({
        question: String(q.prompt || ''), header: String(ask.title || ''), multiSelect: !!q.allowMultiple,
        options: (q.options || []).map((o) => ({ label: String(o.label || o.id || ''), description: '' })),
      })),
    };
  }
  if (m.subtype === 'completed') {
    const r = refused(m.tool_call);
    if (r) return { type: 'blocked', ...r };
  }
  return null;
}

// The run: an async iterable of messages. Ends after a 'result', or right after an 'ask' or 'blocked' (the process is
// stopped then). Throws when the signal aborts it.
export async function* runCursor({ key, prompt, model, env, signal, resume = null, once = [], autoApprove = false, bin = 'agent', timeoutMs = null }) {
  const ws = workspace();
  fs.mkdirSync(ws, { recursive: true });
  writePermissions(once);
  const cfg = readJson(path.join(HOME(), '.claude/slipway.json'), {});
  const sc = config();
  const dirs = [path.join(HOME(), '.slipway'), ...sc.repos.map((r) => r.path), sc.worktrees].filter((d) => d && fs.existsSync(d));
  // Coordinator runs with --sandbox disabled; in auto mode --force skips routine allowlist cards while slipway-guard.py
  // (failClosed: true in ~/.cursor/hooks.json) still enforces every guard rule and AskQuestion still pauses for you.
  const args = ['-p', prompt, '--model', model, '--output-format', 'stream-json', '--trust', '--approve-mcps',
    ...(autoApprove ? ['--force'] : []),
    '--sandbox', 'disabled', '--workspace', ws, ...dirs.flatMap((d) => ['--add-dir', d]), ...(resume ? ['--resume', resume] : [])];
  const child = spawn(bin, args, { cwd: ws, env, stdio: ['ignore', 'pipe', 'pipe'] });
  const kill = () => { try { child.kill('SIGTERM'); } catch { /* gone */ } };
  signal?.addEventListener('abort', kill, { once: true });
  // a run that never ends is stopped: 60 minutes, or limits.cursorRunMinutes in slipway.json
  const limitMs = timeoutMs ?? (Number(cfg.limits?.cursorRunMinutes) || 60) * 60e3;
  let timedOut = false;
  const timer = setTimeout(() => { timedOut = true; kill(); }, limitMs);
  timer.unref();
  let stderr = '';
  child.stderr.on('data', (c) => { stderr = (stderr + c).slice(-4000); });
  const exited = new Promise((r) => { child.on('close', r); child.on('error', (e) => { stderr += String(e.message); r(-1); }); });
  const tdir = path.join(HOME(), '.slipway', key, 'transcripts');
  fs.mkdirSync(tdir, { recursive: true });
  let tfile = null; let done = false;
  try {
    for await (const line of readline.createInterface({ input: child.stdout })) {
      if (!line.trim()) continue;
      let m;
      try { m = JSON.parse(line); } catch { continue; }
      if (!tfile && m.session_id) tfile = path.join(tdir, `cursor-${String(m.session_id).replace(/[^\w-]/g, '')}.ndjson`);
      if (tfile) fs.appendFileSync(tfile, `${JSON.stringify({ ...m, timestamp: new Date().toISOString() })}\n`);
      const out = translate(m);
      if (!out) continue;
      yield out;
      if (out.type === 'result') done = true;
      if (out.type === 'ask' || out.type === 'blocked') { done = true; kill(); break; }
    }
  } finally { clearTimeout(timer); signal?.removeEventListener('abort', kill); }
  const code = await exited;
  if (signal?.aborted) throw new Error('aborted');
  if (!done) yield { type: 'result', subtype: 'error', is_error: true, result: timedOut ? 'the Cursor run hit its time limit (' + Math.round(limitMs / 60e3) + ' min); press Continue to go on' : stderr.trim() || `agent exited with code ${code}`, total_cost_usd: null };
}
