// Inline Markdown as Vue nodes. md.mjs returns tokens (never HTML), and every token becomes a text node or a
// known element, so ticket and transcript text can't inject markup.
import { defineComponent, h, type VNodeChild } from 'vue';
import { inline } from '../../../md.mjs';

interface Token { t: 'text' | 'code' | 'strong' | 'em' | 'link'; v?: string; kids?: Token[]; href?: string }

const nodes = (tokens: Token[]): VNodeChild[] => tokens.map((tk) => {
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
  setup: (props) => () => nodes(inline(props.text) as Token[]),
});
