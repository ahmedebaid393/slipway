// md.mjs: a small, safe Markdown parser shared by the server and the browser (served as /md.js).
// It returns data, never HTML: blocks with stable ids (so review comments can anchor to them) and inline
// tokens. Raw HTML is never rendered (HTML comments are dropped; other tags stay literal text), and links are
// kept only for https://github.com and Jira Cloud sites (https://<site>.atlassian.net).
//
// Block: { id, type: 'heading'|'para'|'item'|'code'|'table'|'quote'|'rule', text, path: [headings above],
//          level (heading), ordered + marker + depth (item), lang (code), rows (table: string[][]) }

const LINK_OK = /^https:\/\/(github\.com|[a-z0-9][a-z0-9-]*\.atlassian\.net)\//;

function fnv(str) {
  let h = 0x811c9dc5;
  for (let i = 0; i < str.length; i++) { h ^= str.charCodeAt(i); h = Math.imul(h, 0x01000193); }
  return (h >>> 0).toString(36);
}
export const normalize = (s) => String(s || '').toLowerCase().replace(/[`*_[\]()>#|]/g, ' ').replace(/\s+/g, ' ').trim();

export function parseBlocks(src) {
  const lines = String(src || '').replace(/\r\n?/g, '\n').replace(/<!--[\s\S]*?-->/g, '').split('\n');
  const blocks = []; const path = [];
  let para = null; let item = null;
  const flush = () => { if (para) { blocks.push(para); para = null; } };
  const push = (b) => { flush(); blocks.push(b); };
  for (let i = 0; i < lines.length; i++) {
    const line = lines[i];
    if (!line.trim()) { flush(); item = null; continue; }
    let m;
    if ((m = line.match(/^\s*(```|~~~)\s*([\w-]*)\s*$/))) {
      const fence = m[1]; const body = [];
      for (i++; i < lines.length && !lines[i].trim().startsWith(fence); i++) body.push(lines[i]);
      push({ type: 'code', lang: m[2] || '', text: body.join('\n'), path: [...path] }); item = null; continue;
    }
    if ((m = line.match(/^(#{1,6})\s+(.*?)\s*#*\s*$/))) {
      const level = m[1].length;
      path.length = Math.min(path.length, level - 1);
      push({ type: 'heading', level, text: m[2], path: [...path] });
      path[level - 1] = m[2]; item = null; continue;
    }
    if (/^\s*([-*_])(\s*\1){2,}\s*$/.test(line)) { push({ type: 'rule', text: '', path: [...path] }); item = null; continue; }
    if (/^\s*\|/.test(line)) {
      const rows = [];
      for (; i < lines.length && /^\s*\|/.test(lines[i]); i++) {
        const cells = lines[i].trim().replace(/^\||\|$/g, '').split(/(?<!\\)\|/).map((c) => c.trim().replace(/\\\|/g, '|'));
        if (!cells.every((c) => /^:?-{2,}:?$/.test(c))) rows.push(cells);
      }
      i--;
      push({ type: 'table', rows, text: rows.map((r) => r.join(' | ')).join('\n'), path: [...path] }); item = null; continue;
    }
    if ((m = line.match(/^>\s?(.*)$/))) {
      if (para?.type === 'quote') { para.text += `\n${m[1]}`; continue; }
      flush(); para = { type: 'quote', text: m[1], path: [...path] }; item = null; continue;
    }
    if ((m = line.match(/^(\s*)([-*+]|\d+[.)])\s+(.*)$/))) {
      flush();
      item = { type: 'item', ordered: /\d/.test(m[2]), marker: m[2], depth: Math.floor(m[1].replace(/\t/g, '    ').length / 2), text: m[3], path: [...path] };
      blocks.push(item); continue;
    }
    if (item && /^\s+\S/.test(line) && !para) { item.text += ` ${line.trim()}`; continue; }
    if (para && para.type === 'para') { para.text += `\n${line.trim()}`; continue; }
    flush();
    para = { type: 'para', text: line.trim(), path: [...path], indent: /^\s{2,}/.test(line) };
  }
  flush();
  const seen = new Map();
  for (const b of blocks) {
    const base = `b${fnv(`${b.path.join('/')}|${b.type}|${normalize(b.text)}`)}`;
    const n = (seen.get(base) || 0) + 1; seen.set(base, n);
    b.id = n === 1 ? base : `${base}-${n}`;
  }
  return blocks;
}

// Inline tokens: { t: 'text'|'code'|'strong'|'em'|'link', v, kids?, href? }. Unsafe links become plain text.
export function inline(src) {
  const out = []; const s = String(src || '');
  const re = /(`+)([\s\S]*?)\1|\*\*([\s\S]+?)\*\*|__([\s\S]+?)__|\*([^*\s][^*]*?)\*|(?<![\w])_([^_\s][^_]*?)_(?![\w])|\[([^\]]+)\]\(([^)\s]+)\)/g;
  let last = 0; let m;
  while ((m = re.exec(s))) {
    if (m.index > last) out.push({ t: 'text', v: s.slice(last, m.index) });
    if (m[1]) out.push({ t: 'code', v: m[2] });
    else if (m[3] || m[4]) out.push({ t: 'strong', kids: inline(m[3] || m[4]) });
    else if (m[5] || m[6]) out.push({ t: 'em', kids: inline(m[5] || m[6]) });
    else if (m[7]) out.push(LINK_OK.test(m[8]) ? { t: 'link', href: m[8], kids: inline(m[7]) } : { t: 'text', v: m[7] });
    last = re.lastIndex;
  }
  if (last < s.length) out.push({ t: 'text', v: s.slice(last) });
  return out;
}

export const plainText = (src) => inline(src).map(function flat(tk) { return tk.kids ? tk.kids.map(flat).join('') : tk.v; }).join('');
