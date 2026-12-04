import { KEY_RE, KEY_SRC } from './keys.mjs';
import { config } from './config.mjs';
// readonly.mjs: is a shell command only reading code and the ticket's files? slipway-ui allows those in its Claude runs
// without a card. Strict on purpose: every part of the command (split on ; && || |) must be one of the forms below,
// with no redirection, substitution, loop or subshell anywhere, and no secret file named. Anything else still asks.
// The guard has already checked the command; a command the guard asks about is never allowed here (conductor.mjs).
//   R=/abs/path                       a variable for a path (used as git -C $R)
//   cd <path>                         only moves; every other part is still checked
//   git [-C <path>] show|grep|log|ls-tree|ls-files|diff|status|rev-parse|cat-file|blame …   (no -c, --output, -O)
//   git [-C <path>] fetch [-q] origin main
//   cat · ls · head · tail · wc · cut · grep · echo · date (no -s) · sort/uniq (no -o) · sed -n '<ranges>p'
//   mkdir -p ~/.slipway/<KEY>
const GIT_READ = new Set(['show', 'grep', 'log', 'ls-tree', 'ls-files', 'diff', 'status', 'rev-parse', 'cat-file', 'blame']);
const FILTERS = new Set(['cat', 'ls', 'head', 'tail', 'wc', 'cut', 'grep', 'rg', 'echo', 'date', 'sort', 'uniq', 'tr', 'nl', 'basename', 'dirname']);
const SECRET = /\.ssh|\.aws|\.gnupg|\.netrc|\.npmrc|(^|\/)\.env|\.ui-token|id_rsa|id_ed25519|credentials|Keychains/;

// split on unquoted ; && || | (quotes kept), or null when the command has anything we don't parse
function parts(cmd) {
  const out = []; let cur = ''; let q = null;
  for (let i = 0; i < cmd.length; i++) {
    const c = cmd[i];
    if (q) { if (c === q) q = null; else if (c === '\\' && q === '"') { cur += c + (cmd[++i] ?? ''); continue; } cur += c; continue; }
    if (c === "'" || c === '"') { q = c; cur += c; continue; }
    if (c === '\\') { cur += c + (cmd[++i] ?? ''); continue; }
    if (c === ';' || c === '|' || (c === '&' && cmd[i + 1] === '&')) { if (c !== ';' && cmd[i + 1] === c) i++; out.push(cur.trim()); cur = ''; continue; }
    if (c === '&' || c === '>' || c === '<' || c === '`' || c === '(' || c === ')' || c === '\n') return null;
    if (c === '$' && cmd[i + 1] === '(') return null;
    cur += c;
  }
  if (q) return null;
  out.push(cur.trim());
  return out.filter(Boolean);
}

// words of one part, quotes removed (only what we need to look at the command name and its options)
const words = (p) => (p.match(/"(?:\\.|[^"])*"|'[^']*'|\S+/g) || []).map((w) => w.replace(/^(['"])(.*)\1$/s, '$2'));
const SED_PRINT = /^(\d+(,(\d+|\$))?p;?)+$/;

function gitOk(w, vars) {
  let i = 1;
  if (w[1] === '-C') {
    if (!w[2] || (w[2].startsWith('$') && !vars.has(w[2].slice(1)))) return false;
    i = 3;
  }
  const rest = w.slice(i + 1);
  if (w[i] === 'fetch') return rest.every((x) => ['-q', '--quiet', 'origin', ...config().targets].includes(x));
  if (!GIT_READ.has(w[i])) return false;
  return !rest.some((x) => /^--output|^--ext-diff$|^--textconv$|^--open-files-in-pager|^-O/.test(x));
}

const LOG_MARK = '\u0000shiplog';
const unknownVar = (x, vars) => [...x.matchAll(/\$\{?(\w+)/g)].some((m) => !vars.has(m[1]));

// key: the run's ticket. Besides reading, `echo "…" >> ~/.slipway/<key>/log.md` (a line in its own log) needs no card.
export function readOnlyShell(command, key = null) {
  let cmd = String(command || '').replace(/\s2>(\/dev\/null|&1)/g, '');
  if (key && KEY_RE.test(key)) cmd = cmd.split(`>> ~/.slipway/${key}/log.md`).join(LOG_MARK);
  const list = parts(cmd);
  if (!list?.length) return false;
  const vars = new Set();
  return list.every((part) => {
    let p = part;
    if (p === 'done') return true;
    if (p.startsWith('do ')) p = p.slice(3).trim(); // the body of a for loop: checked like any other part
    const w = words(p);
    if (w.includes(LOG_MARK)) return w[0] === 'echo' && w.at(-1) === LOG_MARK && w.indexOf(LOG_MARK) === w.length - 1 && !w.some((x) => /\$/.test(x));
    if (w.some((x) => SECRET.test(x))) return false;
    const assign = p.match(/^([a-zA-Z_][a-zA-Z0-9_]*)=['"]?([\w./-]+)['"]?$/);
    if (assign) { vars.add(assign[1]); return true; }
    // for f in <literal words>: $f only ever holds one of them (they're checked for secrets above)
    if (w[0] === 'for' && /^[a-z_]\w*$/i.test(w[1] || '') && w[2] === 'in' && !w.slice(3).some((x) => /\$/.test(x))) { vars.add(w[1]); return true; }
    if (w.slice(1).some((x) => unknownVar(x, vars))) return false; // no other expansion
    if (w[0] === 'git') return gitOk(w, vars);
    if (w[0] === 'cd') return w.length === 2 && !w[1].startsWith('$');
    if (w[0] === 'mkdir') return w.length === 3 && w[1] === '-p' && new RegExp('^~/\\.slipway/' + KEY_SRC + '/?$').test(w[2]);
    if (w[0] === 'sed') return w.length >= 3 && w[1] === '-n' && SED_PRINT.test(w[2]);
    if (w[0] === 'date' && w.some((x) => /^-[a-z]*s/.test(x))) return false;
    if ((w[0] === 'sort' || w[0] === 'uniq') && w.some((x) => /^-[a-z]*o|^--output/.test(x))) return false;
    if (w[0] === 'uniq' && w.filter((x) => !x.startsWith('-')).length > 2) return false; // uniq in out writes out
    return FILTERS.has(w[0]);
  });
}
