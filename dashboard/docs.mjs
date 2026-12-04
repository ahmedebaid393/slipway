// docs.mjs: the review side of slipway-ui. Documents (intent, spec, plan) with versions, diffs, review comments
// and gate decisions, all under ~/.slipway/<KEY>/:
//   versions/<doc>.v<N>.md + versions/<doc>.json  snapshots, taken by the server whenever the content changes
//   review/<doc>.json                             your comments (written only by slipway-ui; the guard denies agents)
//   review/<doc>.replies.json                     the agent's answer per comment: {<id>: {status, reply, at, v}}
//   pending.json                                  written by the skill when a gate waits for you
//   approvals.json                                your gate decisions (written only by slipway-ui; the guard denies agents)
import fs from 'node:fs';
import path from 'node:path';
import os from 'node:os';
import crypto from 'node:crypto';
import { execFile } from 'node:child_process';
import { parseBlocks, normalize, plainText } from './md.mjs';
import { KEY_RE } from './keys.mjs';

const SLIPWAY = path.join(process.env.HOME, '.slipway');
const DOC_RE = /^(refined|spec|plan-[a-z0-9-]+)$/;
export const KINDS = ['change', 'question', 'suggestion'];

// ---- images on comments: ~/.slipway/<KEY>/review/attachments/<sha256 prefix>.<ext>, written only by slipway-ui ----
// The type comes from the file's own first bytes, never from the browser; SVG (scriptable) is never accepted.
export const IMAGE_MAX = 5 * 1024 * 1024;
export const IMAGES_PER_COMMENT = 6;
const IMAGE_TYPES = { png: 'image/png', jpg: 'image/jpeg', webp: 'image/webp', gif: 'image/gif' };
const ATTACH_RE = /^[a-f0-9]{24}\.(png|jpg|webp|gif)$/;
export function imageKind(buf) {
  if (buf.length > 8 && buf.subarray(0, 8).equals(Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]))) return 'png';
  if (buf.length > 3 && buf[0] === 0xff && buf[1] === 0xd8 && buf[2] === 0xff) return 'jpg';
  if (buf.length > 12 && buf.toString('ascii', 0, 4) === 'RIFF' && buf.toString('ascii', 8, 12) === 'WEBP') return 'webp';
  if (buf.length > 6 && /^GIF8[79]a$/.test(buf.toString('ascii', 0, 6))) return 'gif';
  return null;
}
const attachDir = (key) => path.join(dirOf(key), 'review', 'attachments');
export function saveImage(key, buf) {
  if (!buf.length || buf.length > IMAGE_MAX) throw httpError(413, `an image must be at most ${IMAGE_MAX / 1024 / 1024} MB`);
  const ext = imageKind(buf);
  if (!ext) throw httpError(415, 'only PNG, JPEG, WebP or GIF images');
  const id = `${crypto.createHash('sha256').update(buf).digest('hex').slice(0, 24)}.${ext}`;
  fs.mkdirSync(attachDir(key), { recursive: true });
  const f = path.join(attachDir(key), id);
  if (!fs.existsSync(f)) fs.writeFileSync(f, buf);
  return { id, bytes: buf.length };
}
export function imageFile(key, id) {
  if (!ATTACH_RE.test(String(id))) return null;
  const f = path.join(attachDir(key), id);
  return fs.existsSync(f) ? { file: f, type: IMAGE_TYPES[id.split('.').pop()] } : null;
}
function checkAttachments(key, list) {
  const ids = [...new Set([].concat(list || []).map(String))];
  if (ids.length > IMAGES_PER_COMMENT) throw httpError(400, `at most ${IMAGES_PER_COMMENT} images per comment`);
  for (const id of ids) if (!imageFile(key, id)) throw httpError(400, 'an image is missing; attach it again');
  return ids;
}
const GATES = { ticket: { label: 'Gate 1', name: 'intent' }, plan: { label: 'Gate 2', name: 'plan' } };

const sha = (s) => crypto.createHash('sha256').update(s).digest('hex');
const readJson = (f, d) => { try { return JSON.parse(fs.readFileSync(f, 'utf8')); } catch { return d; } };
const writeJson = (f, v) => { fs.mkdirSync(path.dirname(f), { recursive: true }); const tmp = `${f}.${process.pid}.${crypto.randomBytes(3).toString('hex')}.tmp`; fs.writeFileSync(tmp, `${JSON.stringify(v, null, 2)}\n`); fs.renameSync(tmp, f); };
const dirOf = (key) => { if (!KEY_RE.test(key)) throw httpError(400, 'bad ticket key'); return path.join(SLIPWAY, key); };
export function httpError(code, msg) { const e = new Error(msg); e.code = code; return e; }

// ---- who is approving: the GitHub login, read live (cached 10 min) ----
let who = { at: 0, login: null };
// Tests run slipway-ui with a temporary HOME, where gh can't log in. Only there may they name the reviewer.
export const TEST_HOME = (() => { try { return fs.realpathSync(process.env.HOME).startsWith(fs.realpathSync(os.tmpdir())); } catch { return false; } })();
export function whoami() {
  if (TEST_HOME && process.env.SLIPWAY_UI_TEST_LOGIN) return Promise.resolve(process.env.SLIPWAY_UI_TEST_LOGIN);
  if (who.login && Date.now() - who.at < 600e3) return Promise.resolve(who.login);
  return new Promise((resolve) => execFile('gh', ['api', 'user', '--jq', '.login'], { timeout: 15000 }, (err, out) => {
    if (!err && out.trim()) who = { at: Date.now(), login: out.trim() };
    resolve(who.login);
  }));
}

// ---- documents and versions ----
export function docList(key) {
  const dir = dirOf(key);
  let files = [];
  try { files = fs.readdirSync(dir); } catch { return []; }
  const out = [];
  if (files.includes('refined.md')) out.push({ doc: 'refined', label: 'Intent', gate: 'ticket' });
  if (files.includes('spec.md')) out.push({ doc: 'spec', label: 'Spec', gate: 'ticket' });
  for (const f of files.filter((x) => /^plan-[a-z0-9-]+\.md$/.test(x)).sort()) {
    const repo = f.slice(5, -3);
    out.push({ doc: `plan-${repo}`, label: `Plan · ${repo}`, gate: 'plan' });
  }
  return out;
}

// Snapshot the current file if it changed since the last version; returns the version list.
export function versions(key, doc) {
  if (!DOC_RE.test(doc)) throw httpError(400, 'bad document');
  const dir = dirOf(key);
  const file = path.join(dir, `${doc}.md`);
  const metaFile = path.join(dir, 'versions', `${doc}.json`);
  const list = readJson(metaFile, []);
  let text;
  try { text = fs.readFileSync(file, 'utf8'); } catch { return list; }
  const hash = sha(text);
  if (list.at(-1)?.hash !== hash) {
    const v = (list.at(-1)?.v || 0) + 1;
    let at = new Date().toISOString();
    try { at = fs.statSync(file).mtime.toISOString(); } catch { /* keep now */ }
    fs.mkdirSync(path.dirname(metaFile), { recursive: true });
    fs.writeFileSync(path.join(dir, 'versions', `${doc}.v${v}.md`), text);
    list.push({ v, hash, at });
    writeJson(metaFile, list);
  }
  return list;
}

function versionText(key, doc, v) {
  try { return fs.readFileSync(path.join(dirOf(key), 'versions', `${doc}.v${v}.md`), 'utf8'); } catch { return null; }
}

// ---- comments ----
const commentsFile = (key, doc) => path.join(dirOf(key), 'review', `${doc}.json`);
const repliesFile = (key, doc) => path.join(dirOf(key), 'review', `${doc}.replies.json`);
const readComments = (key, doc) => readJson(commentsFile(key, doc), { comments: [] }).comments || [];

const words = (s) => new Set(normalize(s).split(' ').filter((w) => w.length > 2));
// How much of the comment's quote (the start of its paragraph, max 240 chars) is still in a block: the share
// of the quote's words found in the block's opening text. A small edit keeps it high; another paragraph doesn't.
function similarity(quote, blockText) {
  const A = words(quote); const B = words(String(blockText).slice(0, String(quote || '').length + 120));
  if (!A.size || !B.size) return 0;
  let n = 0; for (const w of A) if (B.has(w)) n++;
  return (n / A.size) * Math.min(1, B.size / A.size + 0.5);
}

// Where each comment sits in version v: on its block, on a block that moved or changed a little, or outdated.
function anchor(comments, blocks) {
  const byId = new Map(blocks.map((b) => [b.id, b]));
  return comments.map((c) => {
    if (!c.blockId) return { ...c, anchor: 'general', at_block: null };
    if (byId.has(c.blockId)) return { ...c, anchor: 'exact', at_block: c.blockId };
    let best = null; let score = 0;
    for (const b of blocks) {
      const s = similarity(c.quote, plainText(b.text)) + (b.path.at(-1) === c.path?.at(-1) ? 0.1 : 0);
      if (s > score) { score = s; best = b; }
    }
    return score >= 0.7 ? { ...c, anchor: 'moved', at_block: best.id } : { ...c, anchor: 'outdated', at_block: null };
  });
}

function withReplies(key, doc, comments) {
  const replies = readJson(repliesFile(key, doc), {});
  return comments.map((c) => {
    const r = replies[c.id];
    const status = r && ['addressed', 'declined'].includes(r.status) ? r.status : 'open';
    return { ...c, status, reply: r ? { text: String(r.reply || '').slice(0, 4000), at: r.at || null, v: r.v || null } : null };
  });
}

export function getDoc(key, doc, v, compare) {
  const meta = docList(key).find((d) => d.doc === doc);
  if (!meta) throw httpError(404, 'no such document');
  const list = versions(key, doc);
  const latest = list.at(-1)?.v || 0;
  const want = Math.min(Math.max(1, +v || latest), latest);
  const text = versionText(key, doc, want) ?? '';
  const blocks = parseBlocks(text);
  const comments = anchor(withReplies(key, doc, readComments(key, doc)), blocks);
  let diffOps = null;
  if (compare && want > 1) diffOps = diff(versionText(key, doc, want - 1) ?? '', text);
  return { ...meta, key, versions: list.map(({ v: n, at }) => ({ v: n, at })), v: want, latest, text, blocks, comments, diff: diffOps, gateState: gateState(key, meta.gate) };
}

export function addComment(key, doc, { blockId, kind, text, attachments }, by) {
  const d = getDoc(key, doc);
  const body = String(text || '').trim();
  if (!KINDS.includes(kind)) throw httpError(400, 'kind must be change, question or suggestion');
  const images = checkAttachments(key, attachments);
  if ((!body && !images.length) || body.length > 4000) throw httpError(400, 'comment must be 1–4000 characters, or an image');
  let block = null;
  if (blockId != null) {
    block = d.blocks.find((b) => b.id === blockId);
    if (!block) throw httpError(409, 'that paragraph changed; reload the document');
  }
  const c = {
    id: `c${crypto.randomBytes(5).toString('hex')}`, blockId: block?.id || null,
    quote: block ? plainText(block.text).slice(0, 240) : null, path: block?.path || [], kind, text: body,
    by, at: new Date().toISOString(), v: d.latest, ...(images.length ? { attachments: images } : {}),
  };
  const all = readComments(key, doc); all.push(c);
  writeJson(commentsFile(key, doc), { comments: all });
  return c;
}

export function editComment(key, doc, id, { text, kind, attachments }, by, remove) {
  const all = readComments(key, doc);
  const i = all.findIndex((c) => c.id === id);
  if (i < 0) throw httpError(404, 'no such comment');
  if (all[i].by !== by) throw httpError(403, 'you can only change your own comments');
  if (withReplies(key, doc, [all[i]])[0].status !== 'open') throw httpError(409, 'the agent already answered it; add a new comment instead');
  if (remove) all.splice(i, 1);
  else {
    const body = String(text ?? all[i].text).trim();
    const images = attachments === undefined ? all[i].attachments || [] : checkAttachments(key, attachments);
    if ((!body && !images.length) || body.length > 4000) throw httpError(400, 'comment must be 1–4000 characters, or an image');
    if (kind && !KINDS.includes(kind)) throw httpError(400, 'bad kind');
    all[i] = { ...all[i], text: body, kind: kind || all[i].kind, editedAt: new Date().toISOString() };
    if (images.length) all[i].attachments = images; else delete all[i].attachments;
  }
  writeJson(commentsFile(key, doc), { comments: all });
  return { ok: true };
}

// ---- gates ----
const approvalsFile = (key) => path.join(dirOf(key), 'approvals.json');
export const readApprovals = (key) => readJson(approvalsFile(key), { gates: {}, history: [] });
// pending.at is written by an agent: never trust a time later than the file itself (a guessed clock once put it an
// hour ahead, and every approval looked older than the request)
export function readPending(key) {
  const f = path.join(dirOf(key), 'pending.json');
  const p = readJson(f, null);
  if (!p) return p;
  let mtime = NaN; try { mtime = fs.statSync(f).mtimeMs; } catch { /* gone */ }
  const at = Date.parse(p.at || 0);
  if (Number.isFinite(mtime) && (!Number.isFinite(at) || at > mtime)) p.at = new Date(mtime).toISOString();
  return p;
}

export function gateState(key, gate) {
  const pending = readPending(key);
  const last = readApprovals(key).gates?.[gate] || null;
  const waiting = pending?.type === 'gate' && pending.gate === gate;
  const decidedSince = waiting && last && Date.parse(last.at) >= Date.parse(pending.at || 0);
  return {
    gate, label: GATES[gate]?.label, waiting: waiting && !decidedSince, pendingAt: waiting ? pending.at : null,
    decision: last, decidedSinceWaiting: !!decidedSince,
  };
}

export function decide(key, gate, decision, seen, by, note) {
  if (!GATES[gate]) throw httpError(400, 'gate must be ticket or plan');
  if (!['approve', 'changes', 'stop'].includes(decision)) throw httpError(400, 'decision must be approve, changes or stop');
  if (!by) throw httpError(503, 'cannot read your GitHub login (gh api user); is gh logged in?');
  const docs = docList(key).filter((d) => d.gate === gate);
  if (!docs.length) throw httpError(409, 'there is nothing to review for this gate yet');
  const vers = {}; const hashes = {}; const open = [];
  for (const d of docs) {
    const list = versions(key, d.doc);
    const latest = list.at(-1);
    if (+seen?.[d.doc] !== latest.v) throw httpError(409, `${d.label} changed to v${latest.v} while you were reviewing; reload before deciding`);
    vers[d.doc] = latest.v; hashes[d.doc] = latest.hash;
    for (const c of withReplies(key, d.doc, readComments(key, d.doc))) if (c.status === 'open') open.push({ doc: d.doc, id: c.id });
  }
  if (decision === 'changes' && !open.length) throw httpError(400, 'add at least one comment before requesting changes');
  const entry = {
    gate, decision, at: new Date().toISOString(), by, versions: vers, hashes,
    comments: decision === 'changes' ? open : [], openComments: open.length, note: String(note || '').slice(0, 2000) || null,
  };
  const a = readApprovals(key);
  a.gates = { ...(a.gates || {}), [gate]: entry };
  a.history = [...(a.history || []), entry].slice(-200);
  writeJson(approvalsFile(key), a);
  const what = { approve: 'approved', changes: `changes requested (${open.length} comment${open.length === 1 ? '' : 's'})`, stop: 'stopped' }[decision];
  const line = `${entry.at.replace(/\.\d+Z$/, 'Z')} slipway-ui: ${GATES[gate].label} (${GATES[gate].name}) ${what} by ${by}; ${Object.entries(vers).map(([d, n]) => `${d} v${n}`).join(', ')}\n`;
  fs.appendFileSync(path.join(dirOf(key), 'log.md'), line);
  return entry;
}

// ---- diff: lines by LCS, then words inside a changed line pair ----
function lcs(a, b) {
  const n = a.length; const m = b.length;
  const dp = Array.from({ length: n + 1 }, () => new Uint32Array(m + 1));
  for (let i = n - 1; i >= 0; i--) for (let j = m - 1; j >= 0; j--) dp[i][j] = a[i] === b[j] ? dp[i + 1][j + 1] + 1 : Math.max(dp[i + 1][j], dp[i][j + 1]);
  const ops = []; let i = 0; let j = 0;
  while (i < n && j < m) {
    if (a[i] === b[j]) { ops.push(['eq', a[i]]); i++; j++; } else if (dp[i + 1][j] >= dp[i][j + 1]) ops.push(['del', a[i++]]); else ops.push(['add', b[j++]]);
  }
  while (i < n) ops.push(['del', a[i++]]);
  while (j < m) ops.push(['add', b[j++]]);
  return ops;
}

export function diff(aText, bText) {
  const a = aText.replace(/<!--[\s\S]*?-->/g, '').split('\n'); const b = bText.replace(/<!--[\s\S]*?-->/g, '').split('\n');
  if (a.length * b.length > 4e6) return [{ op: 'del', text: aText }, { op: 'add', text: bText }];
  const ops = lcs(a, b).map(([op, text]) => ({ op, text }));
  // pair a removed line with the added line right after it, and mark the changed words
  for (let k = 0; k < ops.length - 1; k++) {
    if (ops[k].op === 'del' && ops[k + 1].op === 'add' && ops[k].text.trim() && ops[k + 1].text.trim()) {
      const wa = ops[k].text.split(/(\s+)/); const wb = ops[k + 1].text.split(/(\s+)/);
      if (wa.length * wb.length < 250000) {
        const w = lcs(wa, wb);
        ops[k].words = w.filter(([o]) => o !== 'add').map(([o, t]) => [o === 'del' ? 1 : 0, t]);
        ops[k + 1].words = w.filter(([o]) => o !== 'del').map(([o, t]) => [o === 'add' ? 1 : 0, t]);
      }
      k++;
    }
  }
  return ops;
}

// Summary per ticket for the overview: open comments and which gate is waiting.
export function reviewSummary(key) {
  const docs = docList(key);
  const open = {};
  for (const d of docs) open[d.doc] = withReplies(key, d.doc, readComments(key, d.doc)).filter((c) => c.status === 'open').length;
  return { docs, open, gates: { ticket: gateState(key, 'ticket'), plan: gateState(key, 'plan') } };
}
