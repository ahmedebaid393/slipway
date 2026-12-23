// Inline Markdown as Vue nodes. lib/md.ts returns tokens (never HTML), and every token becomes a text node or a
// known element, so ticket and transcript text can't inject markup.
import { defineComponent, h, type VNodeChild } from 'vue';
import { inline, type InlineToken } from '@/lib/md';

const nodes = (tokens: InlineToken[]): VNodeChild[] => tokens.map((tk) => {
  if (tk.t === 'text') return tk.v ?? '';
  if (tk.t === 'code') return h('code', tk.v);
  if (tk.t === 'strong') return h('strong', nodes(tk.kids || []));
  if (tk.t === 'em') return h('em', nodes(tk.kids || []));
  if (tk.t === 'link') return h('a', { href: tk.href, target: '_blank', rel: 'noopener noreferrer' }, nodes(tk.kids || []));
  return null;
});

export default defineComponent({
  name: 'InlineMd',
  props: { text: { type: String, default: '' } },
  setup: (props) => () => nodes(inline(props.text)),
});
