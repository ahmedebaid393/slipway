// The page's main store: the overview polled every 3 s, the session (who you are, may you write), the runtime info,
// alerts (tab title, favicon dot, in-page and desktop notifications) and the actions every view shares.
import { defineStore } from 'pinia';
import { computed, reactive, ref, watch } from 'vue';
import { act, getJson } from '@/lib/api';
import { plural, setConfig } from '@/lib/format';
import { logoSvg } from '@/logo';
import { useUiStore } from '@/stores/ui';
import type { AttentionItem, Overview, RuntimeInfo, Session, Ticket } from '@/types';

const OWNER_RANK: Record<string, number> = { blocked: 0, you: 1, agents: 2, others: 3, done: 4 };
const ALERTS_KEY = 'slipway:alerts';

function setFavicon(dot: boolean) {
  let link = document.querySelector<HTMLLinkElement>('link[rel="icon"]');
  if (!link) { link = document.createElement('link'); link.rel = 'icon'; document.head.append(link); }
  link.href = `data:image/svg+xml,${encodeURIComponent(logoSvg(dot))}`;
}

export const useSessionStore = defineStore('session', () => {
  const ui = useUiStore();
  const data = ref<Overview | null>(null);
  const lastOk = ref(0);
  const tick = ref(Date.now()); // bumps every second so "x min ago" and the live dot stay fresh
  const session = reactive<Session>({ canWrite: false, login: null, macNotify: false, runtime: null });
  const sessionLoaded = ref(false);
  // tickets in the sidebar's current list (set by the sidebar); null until it has set it
  const listKeys = ref<Set<string> | null>(null);
  const alertsOn = ref((() => { try { return JSON.parse(localStorage.getItem(ALERTS_KEY) || 'false') === true; } catch { return false; } })());

  const canWrite = computed(() => session.canWrite);
  const live = computed(() => tick.value - lastOk.value < 10000);
  const tickets = computed(() => {
    const rank = (t: Ticket) => OWNER_RANK[t.headline?.owner || ''] ?? 5;
    return [...(data.value?.tickets || [])].sort((a, b) => String(b.createdAt || '').localeCompare(String(a.createdAt || '')) || rank(a) - rank(b));
  });
  const ticketByKey = (key: unknown) => (data.value?.tickets || []).find((t) => t.key === key) || null;
  const urgentCount = (key: string) => (data.value?.attention || []).filter((i) => i.key === key && (i.level === 'you' || i.level === 'blocked')).length;

  // ---------- alerts ----------
  let firstBuild: string | null = null;
  let toldNewCode = false;
  let knownAlerts: Set<string> | null = null;
  const urgentItems = (): AttentionItem[] => (data.value?.attention || []).filter((i) => i.level === 'you' || i.level === 'blocked');

  function reloadIfNewCode(build?: string) {
    if (!build) return;
    firstBuild ??= build;
    if (build === firstBuild) return;
    const busy = document.querySelector('[role=dialog]') || [...document.querySelectorAll<HTMLInputElement | HTMLTextAreaElement>('textarea, input[type=text]')].some((x) => x.value.trim());
    if (!busy) { location.reload(); return; }
    if (!toldNewCode) { toldNewCode = true; ui.notify('slipway-ui was updated. Reload the page when you\'re done typing.', 'info'); }
  }
  function refreshTitle() {
    // only what needs you among the tickets you are looking at (items without a ticket always count)
    const needsYou = urgentItems().some((i) => !i.key || !listKeys.value || listKeys.value.has(i.key));
    document.title = needsYou ? 'Slipway - Needs You' : 'Slipway';
  }
  watch(listKeys, refreshTitle);
  function alerts() {
    const urgent = urgentItems();
    const id = (i: AttentionItem) => `${i.key || ''}|${i.title}`;
    refreshTitle();
    setFavicon(urgent.length > 0);
    if (knownAlerts) {
      for (const i of urgent) {
        if (knownAlerts.has(id(i))) continue;
        ui.notify(`${i.key ? `${i.key}: ` : ''}${i.title}`, 'you');
        if (alertsOn.value && !session.macNotify && 'Notification' in window && Notification.permission === 'granted') {
          try { new Notification(`slipway${i.key ? ` · ${i.key}` : ''}`, { body: i.title, tag: id(i) }); } catch { /* ignore */ }
        }
      }
    }
    knownAlerts = new Set(urgent.map(id));
  }
  async function toggleAlerts() {
    const on = !alertsOn.value;
    if (on) {
      if (!('Notification' in window)) { ui.notify('Desktop alerts aren\'t available in this browser. The tab title and the in-page alerts still tell you.', 'info'); return; }
      const p = Notification.permission === 'default' ? await Notification.requestPermission() : Notification.permission;
      if (p !== 'granted') { ui.notify('Alerts are blocked for this page in the browser settings.', 'info'); return; }
      ui.notify('Desktop alerts on: you\'ll hear about anything that needs you.', 'ok');
    }
    alertsOn.value = on;
    try { localStorage.setItem(ALERTS_KEY, JSON.stringify(on)); } catch { /* storage blocked */ }
  }

  // ---------- polling ----------
  let timer: ReturnType<typeof setTimeout> | undefined;
  async function pollOnce() {
    try {
      const r = await getJson<Overview>('/api/overview');
      if (r.notModified) return;
      data.value = r.json; lastOk.value = Date.now();
      reloadIfNewCode(r.json.build);
      alerts();
    } catch { /* the live dot shows the lost connection */ }
  }
  function loop() { timer = setTimeout(async () => { await pollOnce(); loop(); }, 3000); }
  async function refreshNow() { clearTimeout(timer); await pollOnce(); loop(); }
  function refreshSoon() { clearTimeout(timer); timer = setTimeout(async () => { await pollOnce(); loop(); }, 400); }

  async function loadSession() {
    try { Object.assign(session, await (await fetch('/api/session')).json()); setConfig(session); } catch { /* view-only */ }
    sessionLoaded.value = true;
  }
  const setRuntimeInfo = (r: RuntimeInfo) => { session.runtime = r; };
  async function start() {
    setInterval(() => { tick.value = Date.now(); }, 1000);
    await Promise.all([loadSession(), pollOnce()]);
    loop();
  }

  // ---------- shared actions ----------
  async function runOp(key: string, op: string, sub = '') {
    try {
      const r = await act<{ killed?: number; prompt?: string }>('/api/run', 'run', { key, op, sub });
      ui.notify(op === 'stop' ? `${key} stopped${r.killed ? `; ${plural(r.killed, 'process', 'processes')} ended` : ''}` : `${key}: ${r.prompt || 'started'}`, 'ok');
    } catch (e) { ui.fail(e); }
    refreshSoon();
  }
  // take a ticket's run lock away from a terminal session (only you; the button asks first)
  async function takeOverLock(key: string) {
    try { const r = await act<{ was?: string }>('/api/lock-takeover', 'lock-takeover', { key }); ui.notify(`${key}: took over the run lock${r.was ? ` from ${r.was}` : ''}`, 'ok'); } catch (e) { ui.fail(e); }
    refreshSoon();
  }
  // "Allow one more round": the only way past a round limit (a file no agent can write)
  async function allowRound(key: string, kind: string) {
    try { await act('/api/override', 'override', { key, kind }); ui.notify(`${key}: one more ${kind} round allowed`, 'ok'); } catch (e) { ui.fail(e); return false; }
    return true;
  }
  async function openInCursor(body: Record<string, unknown>) {
    try { const r = await act<{ opened: string }>('/api/open', 'open', body); ui.notify(`Opening ${r.opened} in Cursor`, 'ok'); } catch (e) { ui.fail(e); }
  }

  return {
    data, tick, session, sessionLoaded, listKeys, alertsOn, canWrite, live, tickets, ticketByKey, urgentCount,
    toggleAlerts, refreshNow, refreshSoon, setRuntimeInfo, start, runOp, takeOverLock, allowRound, openInCursor,
  };
});
