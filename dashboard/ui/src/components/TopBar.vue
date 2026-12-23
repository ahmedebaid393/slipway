<script setup lang="ts">
import { computed } from 'vue';
import Button from 'primevue/button';
import { PhMoon, PhSun, PhTerminalWindow, PhPlus, PhBell, PhBellSlash } from '@phosphor-icons/vue';
import LogoMark from './LogoMark.vue';
import { useSessionStore } from '@/stores/session';
import { useUiStore } from '@/stores/ui';
import { useThemeStore } from '@/stores/theme';
import { useTerminalStore } from '@/stores/terminals';
import { plural } from '@/lib/format';

const s = useSessionStore();
const ui = useUiStore();
const theme = useThemeStore();
const terminal = useTerminalStore();

const running = computed(() => s.data?.kpis?.running || 0);
const brake = computed(() => !!s.data?.stop);
const restartPending = computed(() => !!s.data?.restartPending);
const macNotify = computed(() => s.session.macNotify);
const bellOn = computed(() => macNotify.value || s.alertsOn);
const bellTitle = computed(() => (macNotify.value
  ? 'Mac notifications are on: Slipway sends them itself, even with this page closed'
  : s.alertsOn ? 'Desktop alerts on. Click to turn off.' : 'Turn on desktop alerts for anything that needs you'));
const connTitle = computed(() => {
  if (s.wsConnected) return 'Live telemetry connected over WebSocket';
  if (s.live) return 'Connected via 3 s HTTP polling (WebSocket reconnecting)';
  return 'Can\'t reach slipway-dashboard. Is it still running?';
});
const connLabel = computed(() => (s.wsConnected ? 'Live' : s.live ? 'Polling' : 'Offline'));

function onTerminal(e: MouseEvent) {
  if (e.shiftKey || !terminal.count) terminal.open();
  else terminal.toggle();
}
function onBell() {
  if (macNotify.value) { ui.notify('Mac notifications are on. Start slipway-dashboard with --no-notify to turn them off.', 'info'); return; }
  s.toggleAlerts();
}
</script>

<template>
  <header class="hairline flex h-14 shrink-0 items-center gap-3 border-b bg-surface-0/90 px-4 backdrop-blur dark:bg-surface-900/90">
    <router-link to="/welcome" class="flex items-center gap-2.5 text-[15px] font-semibold tracking-tight text-color no-underline" title="What Slipway is and how to start">
      <LogoMark :size="28" />
      Slipway
    </router-link>
    <span class="flex items-center gap-1.5 rounded-full border border-surface-200 px-2.5 py-0.5 text-xs muted dark:border-surface-700" :title="connTitle">
      <span class="h-2 w-2 rounded-full" :class="s.wsConnected ? 'bg-success' : s.live ? 'bg-warning' : 'bg-danger'" />
      <span>{{ connLabel }}</span>
      <span v-if="s.wsConnected" class="mono text-[10px] font-semibold tracking-wider text-primary">WS</span>
    </span>
    <span v-if="brake" class="rounded-full bg-danger px-2.5 py-0.5 text-xs font-semibold text-white" title="~/.slipway/STOP exists: every agent is stopped until you remove it from a terminal">Emergency brake on</span>
    <span v-if="restartPending" class="rounded-full bg-warning px-2.5 py-0.5 text-xs font-semibold text-surface-950" title="The code changed: Slipway restarts as soon as no agent is working">Restart pending</span>
    <span v-if="running" class="flex items-center gap-1.5 text-xs muted"><span class="pulse-dot" />{{ plural(running, 'agent') }} working</span>
    <span class="flex-1" />
    <Button text severity="secondary" size="small" :disabled="!s.canWrite" :title="s.canWrite ? 'Show or hide the terminal (Shift-click opens a new one)' : 'View-only: open the launch link'" @click="onTerminal">
      <PhTerminalWindow :size="18" /> <span>Terminal</span><span v-if="terminal.count" class="ml-1 rounded-full bg-primary px-1.5 text-xs text-primary-contrast">{{ terminal.count }}</span>
    </Button>
    <Button text severity="secondary" size="small" aria-label="Alerts" :title="bellTitle" @click="onBell">
      <component :is="bellOn ? PhBell : PhBellSlash" :size="18" />
    </Button>
    <Button text severity="secondary" size="small" :aria-label="theme.mode === 'dark' ? 'Switch to light' : 'Switch to dark'" :title="theme.mode === 'dark' ? 'Switch to light' : 'Switch to dark'" @click="theme.toggle()">
      <component :is="theme.mode === 'dark' ? PhSun : PhMoon" :size="18" />
    </Button>
    <Button size="small" :disabled="!s.canWrite" :title="s.canWrite ? 'Start a ticket from intake' : 'View-only: open the launch link'" @click="ui.newTicket = true">
      <PhPlus :size="16" /> <span>New ticket</span>
    </Button>
  </header>
</template>
