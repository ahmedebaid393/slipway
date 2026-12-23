// Safe Markdown parser producing structured blocks with stable FNV-1a IDs and inline tokens.
// Never emits HTML: HTML comments are stripped, raw tags remain literal text, and links are
// allowed only for https://github.com/ and Jira Cloud (*.atlassian.net) URLs.
import type { Block } from '@/types';

export interface InlineToken {
  t: 'text' | 'code' | 'strong' | 'em' | 'link';
  v?: string;
  kids?: InlineToken[];
  href?: string;
}

const LINK_OK = /^https:\/\/(github\.com|[a-z0-9][a-z0-9-]*\.atlassian\.net)\//;
const INLINE_RE = /(`+)([\s\S]*?)\1|\*\*([\s\S]+?)\*\*|__([\s\S]+?)__|\*([^*\s][^*]*?)\*|(?<![\w])_([^_\s][^_]*?)_(?![\w])|\[([^\]]+)\]\(([^)\s]+)\)/g;

function fnv1a(text: string): string {
  let h = 0x811c9dc5;
  for (let i = 0; i < text.length; i += 1) {
    h ^= text.charCodeAt(i);
    h = Math.imul(h, 0x01000193) >>> 0;
  }
  return h.toString(36);
}

export function normalize(s: unknown): string {
  return String(s || '')
    .toLowerCase()
    .replace(/[`*_[\]()>#|]/g, ' ')
    .replace(/\s+/g, ' ')
    .trim();
}

type InternalBlock = Omit<Block, 'id'> & { id?: string; lang?: string; path: string[] };

export function parseBlocks(src: unknown): Block[] {
  const cleaned = String(src || '').replace(/\r\n?/g, '\n').replace(/<!--[\s\S]*?-->/g, '');
  const lines = cleaned.split('\n');
  const blocks: InternalBlock[] = [];
  const headingPath: string[] = [];
  let para: InternalBlock | null = null;
  let item: InternalBlock | null = null;

  const flush = () => {
    if (para) {
      blocks.push(para);
      para = null;
    }
  };
  const push = (b: InternalBlock) => {
    flush();
    blocks.push(b);
  };

  for (let i = 0; i < lines.length; ) {
    const line = lines[i];
    if (!line.trim()) {
      flush();
      item = null;
      i += 1;
      continue;
    }

    const fenceMatch = line.match(/^\s*(```|~~~)\s*([\w-]*)\s*$/);
    if (fenceMatch) {
      const fence = fenceMatch[1];
      const lang = fenceMatch[2] || '';
      const body: string[] = [];
      i += 1;
      while (i < lines.length && !lines[i].trim().startsWith(fence)) {
        body.push(lines[i]);
        i += 1;
      }
      push({ type: 'code', lang, text: body.join('\n'), path: [...headingPath] });
      item = null;
      i += 1;
      continue;
    }

    const headingMatch = line.match(/^(#{1,6})\s+(.*?)\s*#*\s*$/);
    if (headingMatch) {
      const level = headingMatch[1].length;
      const text = headingMatch[2];
      headingPath.splice(level - 1);
      push({ type: 'heading', level, text, path: [...headingPath] });
      while (headingPath.length < level - 1) headingPath.push('');
      headingPath.push(text);
      item = null;
      i += 1;
      continue;
    }

    if (/^\s*([-*_])(\s*\1){2,}\s*$/.test(line)) {
      push({ type: 'rule', text: '', path: [...headingPath] });
      item = null;
      i += 1;
      continue;
    }

    if (/^\s*\|/.test(line)) {
      const rows: string[][] = [];
      while (i < lines.length && /^\s*\|/.test(lines[i])) {
        const stripped = lines[i].trim().replace(/^\||\|$/g, '');
        const cells = stripped.split(/(?<!\\)\|/).map((c) => c.trim().replace(/\\\|/g, '|'));
        if (!cells.every((c) => /^:?-{2,}:?$/.test(c))) rows.push(cells);
        i += 1;
      }
      push({ type: 'table', rows, text: rows.map((r) => r.join(' | ')).join('\n'), path: [...headingPath] });
      item = null;
      continue;
    }

    const quoteMatch = line.match(/^>\s?(.*)$/);
    if (quoteMatch) {
      if (para && para.type === 'quote') para.text += `\n${quoteMatch[1]}`;
      else {
        flush();
        para = { type: 'quote', text: quoteMatch[1], path: [...headingPath] };
        item = null;
      }
      i += 1;
      continue;
    }

    const listMatch = line.match(/^(\s*)([-*+]|\d+[.)])\s+(.*)$/);
    if (listMatch) {
      flush();
      const indentLen = listMatch[1].replace(/\t/g, '    ').length;
      const marker = listMatch[2];
      item = {
        type: 'item',
        ordered: /\d/.test(marker),
        marker,
        depth: Math.floor(indentLen / 2),
        text: listMatch[3],
        path: [...headingPath],
      };
      blocks.push(item);
      i += 1;
      continue;
    }

    if (item && /^\s+\S/.test(line) && !para) {
      item.text += ` ${line.trim()}`;
      i += 1;
      continue;
    }

    if (para && para.type === 'para') {
      para.text += `\n${line.trim()}`;
      i += 1;
      continue;
    }

    flush();
    para = { type: 'para', text: line.trim(), path: [...headingPath], indent: /^\s{2,}/.test(line) };
    i += 1;
  }

  flush();

  const seen = new Map<string, number>();
  return blocks.map((b) => {
    const key = `${b.path.join('/')}|${b.type}|${normalize(b.text)}`;
    const base = `b${fnv1a(key)}`;
    const count = (seen.get(base) || 0) + 1;
    seen.set(base, count);
    const id = count === 1 ? base : `${base}-${count}`;
    return { ...b, id } as Block;
  });
}

export function inline(src: unknown): InlineToken[] {
  const out: InlineToken[] = [];
  const s = String(src || '');
  const re = new RegExp(INLINE_RE.source, 'g');
  let last = 0;
  let m: RegExpExecArray | null;
  while ((m = re.exec(s)) !== null) {
    if (m.index > last) out.push({ t: 'text', v: s.slice(last, m.index) });
    if (m[1]) out.push({ t: 'code', v: m[2] });
    else if (m[3] || m[4]) out.push({ t: 'strong', kids: inline(m[3] || m[4]) });
    else if (m[5] || m[6]) out.push({ t: 'em', kids: inline(m[5] || m[6]) });
    else if (m[7]) {
      const href = m[8];
      if (LINK_OK.test(href)) out.push({ t: 'link', href, kids: inline(m[7]) });
      else out.push({ t: 'text', v: m[7] });
    }
    last = re.lastIndex;
  }
  if (last < s.length) out.push({ t: 'text', v: s.slice(last) });
  return out;
}

export function plainText(src: unknown): string {
  const flatten = (tk: InlineToken): string => (tk.kids ? tk.kids.map(flatten).join('') : tk.v || '');
  return inline(src).map(flatten).join('');
}
