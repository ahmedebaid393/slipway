// slipway-ui terminals: tabs in a dock under every page. Each tab is a real shell on this Mac (server: terminal.mjs),
// reached over a WebSocket that needs the launch link. Shells live in slipway-ui, so a reload re-attaches to them.
// xterm instances stay outside Vue's reactivity; the store holds only what the dock draws.
import { defineStore } from 'pinia';
import { computed, reactive, ref } from 'vue';
import { Terminal } from '@xterm/xterm';
import { FitAddon } from '@xterm/addon-fit';
import '@xterm/xterm/css/xterm.css';
import { useUiStore } from '@/stores/ui';

// xterm colours each run of text with setAttribute('style'), which the CSP blocks. Route those through CSSOM
// (allowed by the CSP); markup can still never carry a style attribute.
type Patched = typeof HTMLElement.prototype.setAttribute & { slipwayCssom?: boolean };
if (!(HTMLSpanElement.prototype.setAttribute as Patched).slipwayCssom) {
  const set = HTMLSpanElement.prototype.setAttribute;
  const viaCssom: Patched = function setAttr(this: HTMLSpanElement, name: string, value: string) {
    if (String(name).toLowerCase() === 'style') this.style.cssText = String(value); else set.call(this, name, value);
  };
  viaCssom.slipwayCssom = true;
  HTMLSpanElement.prototype.setAttribute = viaCssom;
}

const MAX_TABS = 6;
const HEIGHT_KEY = 'slipway.termHeight';
const THEME = {
  background: '#0b1220', foreground: '#dbe4ef', cursor: '#5eead4', cursorAccent: '#0b1220',
  selectionBackground: 'rgba(45, 212, 191, 0.28)', selectionInactiveBackground: 'rgba(45, 212, 191, 0.16)',
  black: '#1e293b', red: '#fb7185', green: '#4ade80', yellow: '#facc15', blue: '#60a5fa', magenta: '#c084fc', cyan: '#2dd4bf', white: '#cbd5e1',
  brightBlack: '#64748b', brightRed: '#fda4af', brightGreen: '#86efac', brightYellow: '#fde047', brightBlue: '#93c5fd', brightMagenta: '#d8b4fe', brightCyan: '#5eead4', brightWhite: '#f8fafc',
};
export const DOCK_BG = THEME.background;

export interface TermTab { uid: number; id: string | null; title: string; cwd: string; closed: boolean }
interface Raw { term: Terminal; fit: FitAddon; ws: WebSocket | null; el: HTMLDivElement }
const raw = new Map<number, Raw>();
let seq = 0;

export const useTerminalStore = defineStore('terminals', () => {
  const ui = useUiStore();
  const tabs = ref<TermTab[]>([]);
  const activeUid = ref<number | null>(null);
  const visible = ref(false);
  const height = ref((() => { try { return Math.max(160, Math.min(900, Number(localStorage.getItem(HEIGHT_KEY)) || 300)); } catch { return 300; } })());
  const count = computed(() => tabs.value.filter((t) => !t.closed).length);
  let enabled = false;

  const rawOf = (uid: number | null) => (uid == null ? undefined : raw.get(uid));
  const fitActive = () => { try { rawOf(activeUid.value)?.fit.fit(); } catch { /* not visible yet */ } };

  function connect(tab: TermTab, first: Record<string, unknown>) {
    const r = raw.get(tab.uid)!;
    const ws = new WebSocket(`${location.protocol === 'https:' ? 'wss' : 'ws'}://${location.host}/api/term`, 'slipway-term');
    r.ws = ws;
    ws.onopen = () => ws.send(JSON.stringify({ t: 'open', ...first, cols: r.term.cols, rows: r.term.rows }));
    ws.onmessage = (ev) => {
      let m: { t: string; id?: string; title?: string; cwd?: string; d?: string; code?: number; msg?: string };
      try { m = JSON.parse(ev.data); } catch { return; }
      if (m.t === 'ready') { tab.id = m.id || null; tab.title = tab.title || m.title || 'Terminal'; tab.cwd = m.cwd || ''; }
      else if (m.t === 'out') r.term.write(m.d || '');
      else if (m.t === 'exit') { tab.closed = true; r.term.write(`\r\n\x1b[2m[the shell ended (${m.code}). Close this tab, or press + for a new one]\x1b[0m\r\n`); }
      else if (m.t === 'error') ui.notify(m.msg || 'terminal error', 'info');
    };
    ws.onclose = () => { if (!tab.closed && tabs.value.some((t) => t.uid === tab.uid)) { tab.closed = true; r.term.write('\r\n\x1b[2m[disconnected from slipway-ui]\x1b[0m\r\n'); } };
  }

  function makeTab(title: string, first: { id?: string; cwd?: string; cmd?: string }) {
    const term = new Terminal({
      cursorBlink: true, cursorStyle: 'bar', cursorWidth: 2, fontFamily: '"SF Mono", ui-monospace, SFMono-Regular, Menlo, monospace',
      fontSize: 13, lineHeight: 1.25, fontWeightBold: '600', minimumContrastRatio: 4.5, drawBoldTextInBrightColors: true,
      scrollback: 5000, theme: THEME, allowProposedApi: false,
    });
    const fit = new FitAddon(); term.loadAddon(fit);
    const el = document.createElement('div');
    el.className = 'h-full w-full';
    const tab = reactive<TermTab>({ uid: ++seq, id: first.id || null, title, cwd: '', closed: false });
    raw.set(tab.uid, { term, fit, ws: null, el });
    term.open(el);
    term.onData((d) => { const w = raw.get(tab.uid)?.ws; if (w?.readyState === 1) w.send(JSON.stringify({ t: 'in', d })); });
    term.onResize(({ cols, rows }) => { const w = raw.get(tab.uid)?.ws; if (w?.readyState === 1) w.send(JSON.stringify({ t: 'resize', cols, rows })); });
    tabs.value.push(tab);
    connect(tab, first);
    return tab;
  }

  // a fresh shell in cwd (default ~), optionally running cmd first (e.g. a chat's resume line)
  function open({ cwd, cmd, title }: { cwd?: string; cmd?: string; title?: string } = {}) {
    if (!enabled) { ui.notify('Terminals need the launch link: open slipway from the Slipway app (or the link slipway-dashboard printed).', 'info'); return null; }
    if (count.value >= MAX_TABS) { ui.notify(`At most ${MAX_TABS} terminals: close one first.`, 'info'); return null; }
    const tab = makeTab(title || (cmd ? cmd.split(' ')[0] : 'Terminal'), { cwd, cmd });
    activeUid.value = tab.uid; visible.value = true;
    return tab;
  }
  const select = (uid: number) => { activeUid.value = uid; visible.value = true; };
  const hide = () => { visible.value = false; };
  const toggle = () => { if (!tabs.value.length) open(); else visible.value = !visible.value; };
  function close(uid: number) {
    const i = tabs.value.findIndex((t) => t.uid === uid); const r = raw.get(uid);
    if (i < 0 || !r) return;
    if (r.ws?.readyState === 1) r.ws.send(JSON.stringify({ t: 'close' }));
    tabs.value[i].closed = true; try { r.ws?.close(); } catch { /* already closed */ }
    r.term.dispose(); raw.delete(uid);
    tabs.value.splice(i, 1);
    if (activeUid.value === uid) activeUid.value = tabs.value.at(-1)?.uid ?? null;
    if (!tabs.value.length) visible.value = false;
  }
  function setHeight(px: number, save = false) {
    height.value = Math.max(160, Math.min(window.innerHeight - 160, px));
    if (save) { try { localStorage.setItem(HEIGHT_KEY, String(height.value)); } catch { /* storage blocked */ } }
  }

  // after the session is known: with the launch link, re-attach to the shells slipway-ui is still running
  async function init(canWrite: boolean) {
    enabled = canWrite;
    if (!enabled) return;
    try {
      const r = await fetch('/api/terms'); if (!r.ok) return;
      const { terms } = await r.json() as { terms: { id: string; title: string }[] };
      for (const x of terms) makeTab(x.title, { id: x.id });
      if (tabs.value.length) activeUid.value = tabs.value.at(-1)!.uid;
    } catch { /* server down */ }
    window.addEventListener('resize', () => { if (visible.value) fitActive(); });
  }

  return { tabs, activeUid, visible, height, count, rawOf, fitActive, open, select, hide, toggle, close, setHeight, init };
});
