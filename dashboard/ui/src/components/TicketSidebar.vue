<script setup lang="ts">
import { computed, ref, watch } from 'vue';
import { useRoute } from 'vue-router';
import Tag from 'primevue/tag';
import { PhChatCircleText, PhSlidersHorizontal, PhLightning } from '@phosphor-icons/vue';
import { useSessionStore } from '@/stores/session';
import { useUiStore } from '@/stores/ui';
import { act } from '@/lib/api';
import { stageLabel, kindTag, shortModel, tagSev, type Sev } from '@/lib/format';
import type { RuntimeInfo, Ticket } from '@/types';

const route = useRoute();
const s = useSessionStore();
const ui = useUiStore();

const DOT: Record<string, string> = { blocked: 'bg-danger', you: 'bg-primary', agents: 'bg-primary animate-pulse motion-reduce:animate-none', others: 'bg-surface-400', done: 'bg-success' };
const activeKey = computed(() => route.params.key || null);
const rt = computed(() => s.session.runtime);
const RT_LABELS: Record<string, string> = {
  ollama: 'Ollama',
  claude: 'Claude',
  cursor: 'Cursor',
  codex: 'Codex',
  gemini: 'Gemini',
};
const rtLabel = computed(() => (rt.value ? (RT_LABELS[rt.value.default] || rt.value.default) : '—'));
const isFreeRt = computed(() => rt.value?.default === 'ollama');
const autoOn = computed(() => rt.value?.autoApprove !== false);
const autoTooltip = computed(() => (autoOn.value
  ? 'Auto mode is ON: routine shell commands and file edits run without approval cards. slipway-guard rules, agent questions, and Gates 1–3 still stop for you. Click to switch to manual approvals.'
  : 'Auto mode is OFF: non-read-only commands pause and ask for your approval on a card. Click to turn Auto mode on.'));
async function toggleAuto() {
  try {
    const r = await act<RuntimeInfo>('/api/runtime', 'runtime', { scope: 'global', autoApprove: !autoOn.value });
    s.setRuntimeInfo(r);
    ui.notify(r.autoApprove ? 'Auto mode on: routine commands run without approval (guard, questions and gates still stop for you).' : 'Auto mode off: non-read-only commands will ask for approval.', 'ok');
  } catch (e) { ui.fail(e); }
}
const reasonModel = computed(() => (rt.value ? shortModel(rt.value.models?.[rt.value.default]?.reason) : ''));
const STAGE_SEV: Record<string, Sev> = { intake: 'secondary', refine: 'warn', plan: 'warn', implement: 'info', review: 'info', pr: 'info', 'in-review': 'secondary', merged: 'success', blocked: 'danger' };
const stageTag = (t: Ticket): { label: string; severity: Sev } => {
  if (t.control?.stopped) return { label: 'Stopped', severity: 'danger' };
  if (t.blocked && !t.finished) return { label: 'Blocked', severity: 'danger' };
  return { label: stageLabel(t.stage), severity: STAGE_SEV[t.stage || ''] || 'secondary' };
};

// Status filter: "Open" (default) = everything except stopped and merged; "All"; or one status.
const isClosed = (t: Ticket) => !!t.control?.stopped || t.stage === 'merged';
const FILTER_KEY = 'slipway.statusFilter';
const filter = ref((() => { try { return localStorage.getItem(FILTER_KEY) || 'open'; } catch { return 'open'; } })());
watch(filter, (v) => { try { localStorage.setItem(FILTER_KEY, v); } catch { /* ignore */ } });
const statusOf = (t: Ticket) => stageTag(t).label;
// Scope: real tickets by default; sandbox (rehearsal) tickets never mix in with them.
const SCOPE_KEY = 'slipway.ticketScope';
const scope = ref<'real' | 'sandbox'>((() => { try { return localStorage.getItem(SCOPE_KEY) === 'sandbox' ? 'sandbox' : 'real'; } catch { return 'real'; } })());
watch(scope, (v) => { try { localStorage.setItem(SCOPE_KEY, v); } catch { /* ignore */ } });
const realCount = computed(() => s.tickets.filter((t) => !t.sandbox).length);
const sandboxCount = computed(() => s.tickets.filter((t) => t.sandbox).length);
// no sandbox tickets left: go back to real ones
watch(sandboxCount, (n) => { if (!n && scope.value === 'sandbox') scope.value = 'real'; }, { immediate: true });
const scoped = computed(() => s.tickets.filter((t) => !!t.sandbox === (scope.value === 'sandbox')));
const matches = (t: Ticket) => (filter.value === 'all' ? true : filter.value === 'open' ? !isClosed(t) : statusOf(t) === filter.value);
const options = computed(() => {
  const all = scoped.value;
  const counts = new Map<string, number>();
  for (const t of all) counts.set(statusOf(t), (counts.get(statusOf(t)) || 0) + 1);
  const statuses = [...counts].sort((x, y) => y[1] - x[1] || x[0].localeCompare(y[0]));
  return [
    { value: 'all', label: 'All', n: all.length },
    { value: 'open', label: 'Open', n: all.filter((t) => !isClosed(t)).length },
    ...statuses.map(([label, n]) => ({ value: label, label, n })),
  ];
});
// a saved filter whose status no longer exists falls back to Open
watch(options, (o) => { if (!o.some((x) => x.value === filter.value)) filter.value = 'open'; });
const shown = computed(() => scoped.value.filter(matches));
// the tab title's "Needs You" only looks at the tickets in this list
watch(shown, () => { s.listKeys = new Set(shown.value.map((t) => t.key)); }, { immediate: true });
const SCOPES = computed(() => [{ v: 'real' as const, l: 'Tickets', n: realCount.value }, { v: 'sandbox' as const, l: 'Sandbox', n: sandboxCount.value }]);
</script>

<template>
  <aside class="hairline flex w-76 shrink-0 flex-col border-r bg-surface-0 dark:bg-surface-900" aria-label="Tickets">
    <div v-if="s.tickets.length" class="hairline shrink-0 border-b px-3 pb-3 pt-3.5">
      <div class="flex items-baseline justify-between px-1 pb-2.5">
        <h2 class="m-0 text-sm font-semibold">{{ scope === 'sandbox' ? 'Sandbox' : 'Tickets' }}</h2>
        <span class="text-xs muted tabular">{{ shown.length }}</span>
      </div>
      <div v-if="sandboxCount" class="mb-2.5 grid grid-cols-2 gap-0.5 rounded-lg bg-surface-100 p-0.5 dark:bg-surface-800" role="group" aria-label="Real or sandbox tickets">
        <button
          v-for="sc in SCOPES"
          :key="sc.v"
          type="button"
          class="rounded-md px-2 py-1 text-xs font-medium transition-colors duration-150"
          :class="scope === sc.v ? 'bg-surface-0 text-color shadow-sm dark:bg-surface-900' : 'muted hover:text-color'"
          :aria-pressed="scope === sc.v"
          @click="scope = sc.v"
        >{{ sc.l }} <span class="muted">{{ sc.n }}</span></button>
      </div>
      <div class="flex flex-wrap gap-1.5" role="group" aria-label="Filter tickets by status">
        <button
          v-for="o in options"
          :key="o.value"
          type="button"
          class="chip"
          :class="filter === o.value
            ? 'border-primary bg-primary text-primary-contrast'
            : 'border-surface-300 bg-transparent text-color hover:bg-surface-100 dark:border-surface-700 dark:hover:bg-surface-800'"
          :aria-pressed="filter === o.value"
          @click="filter = o.value"
        >
          {{ o.label }}
          <span :class="filter === o.value ? 'opacity-80' : 'muted'">{{ o.n }}</span>
        </button>
      </div>
    </div>
    <nav class="min-h-0 flex-1 overflow-y-auto py-2">
      <p v-if="!scoped.length" class="px-4 py-3 text-sm muted"><template v-if="scope === 'sandbox'">No sandbox tickets.</template><template v-else>No tickets yet. Press <b>New ticket</b> to start one.</template></p>
      <p v-else-if="!shown.length" class="px-4 py-3 text-sm muted">No tickets with this status.</p>
      <router-link
        v-for="t in shown"
        :key="t.key"
        :to="`/${t.key}`"
        class="row-hover relative mx-2 flex items-start gap-2.5 rounded-lg px-3 py-2.5 no-underline"
        :class="activeKey === t.key ? 'bg-surface-100 dark:bg-surface-800' : ''"
        :aria-current="activeKey === t.key ? 'page' : undefined"
      >
        <span v-if="activeKey === t.key" class="absolute inset-y-2 left-0 w-0.5 rounded-full bg-primary" />
        <span class="mt-1.5 h-2.5 w-2.5 shrink-0 rounded-full" :class="DOT[t.headline?.owner || ''] || 'bg-surface-400'" :title="t.headline?.owner" />
        <span class="min-w-0 flex-1">
          <span class="flex items-center gap-1.5 text-sm font-semibold text-color">
            {{ t.key }}
            <Tag v-if="kindTag(t)" :severity="tagSev(kindTag(t)?.severity)" :value="kindTag(t)?.label" class="!px-1.5 !py-0 !text-[10px] !leading-4" />
            <Tag :severity="tagSev(stageTag(t).severity)" :value="stageTag(t).label" class="!px-1.5 !py-0 !text-[10px] !leading-4" />
            <span v-if="s.urgentCount(t.key)" class="ml-auto rounded-full bg-primary px-1.5 text-[11px] font-semibold leading-4 text-primary-contrast">{{ s.urgentCount(t.key) }}</span>
          </span>
          <span class="block truncate text-[13px] text-color">{{ t.info?.summary || t.key }}</span>
          <span class="block truncate text-xs muted">{{ t.headline?.text || '' }}</span>
        </span>
      </router-link>
    </nav>
    <div class="hairline shrink-0 border-t p-2">
      <router-link
        to="/chats"
        class="row-hover flex items-center gap-2 rounded-lg px-3 py-2 text-sm text-color no-underline"
        :class="route.name === 'chats' ? 'bg-surface-100 dark:bg-surface-800' : ''"
      >
        <PhChatCircleText :size="18" /> Chats
      </router-link>
      <div class="group relative">
        <button
          type="button"
          class="row-hover flex w-full items-center gap-2 rounded-lg px-3 py-2 text-left text-sm text-color disabled:cursor-not-allowed disabled:opacity-50"
          :disabled="!s.canWrite"
          :aria-describedby="'auto-tip'"
          @click="toggleAuto"
        >
          <PhLightning :size="18" :weight="autoOn ? 'fill' : 'regular'" :class="autoOn ? 'text-success' : 'muted'" />
          <span class="min-w-0 flex-1">Auto mode</span>
          <Tag :severity="autoOn ? 'success' : 'secondary'" :value="autoOn ? 'ON' : 'OFF'" class="!px-1.5 !py-0 !text-[10px] !leading-4" />
        </button>
        <div
          id="auto-tip"
          role="tooltip"
          class="pointer-events-none invisible absolute bottom-0 left-full z-50 ml-2 w-72 rounded-lg border border-surface-700 bg-surface-900 px-3 py-2 text-xs leading-relaxed text-surface-0 opacity-0 shadow-lg transition-opacity duration-150 group-focus-within:visible group-focus-within:opacity-100 group-hover:visible group-hover:opacity-100"
        >
          {{ autoTooltip }}
        </div>
      </div>
      <button
        type="button"
        class="row-hover flex w-full items-center gap-2 rounded-lg px-3 py-2 text-left text-sm text-color disabled:cursor-not-allowed disabled:opacity-50"
        :disabled="!s.canWrite"
        title="Runtime and models for every ticket"
        @click="ui.models = { scope: 'global' }"
      >
        <PhSlidersHorizontal :size="18" />
        <span class="min-w-0 flex-1">
          <span class="flex items-center gap-1.5">
            <span>Runs on <b>{{ rtLabel }}</b></span>
            <Tag v-if="isFreeRt" severity="success" value="Free" class="!px-1 !py-0 !text-[10px] !leading-4" />
          </span>
          <span class="block truncate text-xs muted">{{ reasonModel }}</span>
        </span>
      </button>
    </div>
  </aside>
</template>
