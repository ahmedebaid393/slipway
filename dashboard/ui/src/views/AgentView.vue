<script setup lang="ts">
import { ref, computed, watch, onBeforeUnmount } from 'vue';
import Tag from 'primevue/tag';
import Message from 'primevue/message';
import Checkbox from 'primevue/checkbox';
import IconField from 'primevue/iconfield';
import InputIcon from 'primevue/inputicon';
import InputText from 'primevue/inputtext';
import { PhArrowLeft, PhMagnifyingGlass } from '@phosphor-icons/vue';
import TokenBreakdown from '@/components/TokenBreakdown.vue';
import { useTicket } from '@/composables/useTicket';
import { getJson } from '@/lib/api';
import { roleName, ROLE_DESC, AGENT_STATUS, when, dur, usd, num, tokensTotal, clockS, msDur, plural, tagSev, type Sev } from '@/lib/format';
import type { AgentEvent } from '@/types';

interface Detail { events?: AgentEvent[]; todos?: { text: string; status: string }[]; title?: string; model?: string; prompt?: string }
const { ticket: t, route } = useTicket();
const agent = computed(() => t.value?.agents.find((x) => x.id === route.params.id) || null);
const detail = ref<Detail | null>(null);
let etag: string | null = null; let timer: ReturnType<typeof setTimeout> | undefined;
const filter = ref('all');
const search = ref('');
const follow = ref(true);
const FILTERS = [['all', 'Everything'], ['tools', 'Actions'], ['errors', 'Errors'], ['say', 'Messages']];
const SEV: Record<string, Sev> = { running: 'primary', paused: 'warn', done: 'success', failed: 'danger', stopped: 'secondary', idle: 'secondary' };
const KIND_LABEL: Record<string, string> = { say: 'Said', prompt: 'Asked to', system: 'System' };

async function poll() {
  clearTimeout(timer);
  try {
    const r = await getJson<Detail>(`/api/agent?id=${String(route.params.id)}`, etag);
    if (!r.notModified) { detail.value = r.json; etag = r.etag; }
  } catch { /* the live dot in the top bar reports the connection */ }
  timer = setTimeout(poll, 2000);
}
watch(() => route.params.id, () => { detail.value = null; etag = null; poll(); }, { immediate: true });
onBeforeUnmount(() => clearTimeout(timer));

const visible = (e: AgentEvent) => {
  if (filter.value === 'tools' && e.kind !== 'tool') return false;
  if (filter.value === 'errors' && !(e.kind === 'tool' && e.result?.isError)) return false;
  if (filter.value === 'say' && !(e.kind === 'say' || e.kind === 'prompt')) return false;
  const q = search.value.trim().toLowerCase();
  return !q || [e.text, e.summary, e.detail, e.result?.text, e.verb].some((x) => String(x || '').toLowerCase().includes(q));
};
const events = computed(() => (detail.value?.events || []).filter(visible));
const todos = computed(() => detail.value?.todos || agent.value?.todos || []);
const todosDone = computed(() => todos.value.filter((x) => x.status === 'completed').length);
const lastSay = computed(() => [...(detail.value?.events || [])].reverse().find((e) => e.kind === 'say')?.text);
const status = computed(() => agent.value?.status || 'idle');
const long = (e: AgentEvent) => (e.text || '').length > 500;

watch(() => events.value.length, () => {
  if (!follow.value) return;
  const el = document.querySelector<HTMLElement>('[data-main]');
  if (el && el.scrollHeight - el.scrollTop - el.clientHeight < 240) requestAnimationFrame(() => { el.scrollTop = el.scrollHeight; });
});
</script>

<template>
  <div v-if="t" class="flex flex-col gap-5">
    <router-link :to="`/${t.key}/agents`" class="inline-flex w-fit items-center gap-1 text-sm text-primary no-underline hover:underline"><PhArrowLeft :size="14" /> All agents</router-link>

    <header class="flex flex-col gap-2">
      <div class="flex flex-wrap items-center gap-2">
        <h2 class="m-0 text-xl font-semibold">{{ agent ? roleName(agent.role) : 'Agent' }}</h2>
        <Tag :severity="tagSev(SEV[status] || 'secondary')" :value="AGENT_STATUS[status] || status" />
        <Tag v-if="agent?.kind" severity="secondary" :value="agent.kind" />
      </div>
      <p class="m-0 text-sm muted">{{ agent?.description || ROLE_DESC[agent?.role || ''] || detail?.title || '' }}</p>
      <p v-if="agent" class="m-0 text-sm tabular muted">
        {{ (agent.model || detail?.model || '—').replace(/^claude-/, '') }} · started {{ when(agent.startedAt) }} · ran {{ dur(agent.startedAt, status === 'running' ? null : agent.lastAt) }} ·
        {{ plural(agent.counts.tools, 'action') }}<template v-if="agent.counts.errors"> ({{ plural(agent.counts.errors, 'error') }})</template> · {{ num(tokensTotal(agent.tokens)) }} tokens · {{ agent.cost ? usd(agent.cost) : '—' }}
      </p>
    </header>

    <TokenBreakdown
      v-if="agent"
      :tokens="agent.tokens"
      :cost="agent.cost"
      :model="agent.model || detail?.model"
      :rate-source="agent.rateSource"
    />

    <Message v-if="agent?.waiting" severity="info" :closable="false">Waiting for you in Claude Code: {{ agent.waiting.text }}</Message>
    <Message v-else-if="status === 'running' && agent?.now" severity="info" :closable="false">Doing now: {{ agent.now }}</Message>

    <div class="grid gap-4 md:grid-cols-2">
      <section class="sheet p-5">
        <h3 class="m-0 mb-2 text-sm font-semibold">Checklist<span v-if="todos.length" class="ml-2 font-normal muted">{{ todosDone }} of {{ todos.length }} done</span></h3>
        <ul v-if="todos.length" class="m-0 flex list-none flex-col gap-1.5 p-0 text-sm">
          <li v-for="(x, n) in todos" :key="n" class="flex gap-2" :class="x.status === 'completed' ? 'muted line-through' : ''">
            <span class="w-4 shrink-0 text-center">{{ x.status === 'completed' ? '✓' : x.status === 'in_progress' ? '▸' : '·' }}</span>{{ x.text }}
          </li>
        </ul>
        <p v-else class="m-0 text-sm muted">This agent didn't write a checklist.</p>
      </section>
      <section class="sheet p-5">
        <h3 class="m-0 mb-2 text-sm font-semibold">{{ agent?.result ? 'Final result' : 'Latest message' }}<span v-if="agent?.result?.durationMs" class="ml-2 font-normal muted">{{ agent.result.turns }} turns · {{ msDur(agent.result.durationMs) }}</span></h3>
        <p class="m-0 whitespace-pre-wrap text-sm">{{ (agent?.result ? agent.result.text : lastSay) || '—' }}</p>
      </section>
    </div>

    <details v-if="detail?.prompt" class="text-sm">
      <summary class="cursor-pointer text-sm font-semibold">The task it was given</summary>
      <pre class="box mt-2">{{ detail.prompt }}</pre>
    </details>

    <section class="flex flex-col gap-3">
      <div class="flex flex-wrap items-center gap-2">
        <h3 class="m-0 mr-2 text-sm font-semibold">Everything it did</h3>
        <button v-for="[k, label] in FILTERS" :key="k" type="button" class="rounded-full px-3 py-1 text-sm transition-colors" :class="filter === k ? 'bg-primary text-primary-contrast' : 'text-muted-color hover:bg-surface-100 dark:hover:bg-surface-800'" :aria-pressed="filter === k" @click="filter = k">{{ label }}</button>
        <span class="flex-1" />
        <IconField class="w-64">
          <InputIcon><PhMagnifyingGlass :size="14" /></InputIcon>
          <InputText v-model="search" size="small" placeholder="Search the timeline" aria-label="Search the timeline" class="w-full" />
        </IconField>
        <Checkbox v-model="follow" input-id="follow-live" binary />
        <label for="follow-live" class="text-sm">Follow live</label>
      </div>
      <p v-if="!events.length" class="sheet m-0 p-4 text-sm muted">{{ search ? 'Nothing matches the search.' : 'Nothing to show yet.' }}</p>
      <ol v-else class="sheet m-0 list-none p-0">
        <li v-for="e in events" :key="e.i" class="hairline flex gap-3 border-b px-4 py-2 last:border-0">
          <span class="w-16 shrink-0 pt-0.5 text-xs muted tabular">{{ clockS(e.ts) }}</span>
          <div class="min-w-0 flex-1 text-sm">
            <template v-if="e.kind === 'tool'">
              <details v-if="e.detail || e.result?.text">
                <summary class="cursor-pointer"><b>{{ e.verb }}</b> {{ e.summary || e.name }}<span v-if="!e.result" class="ml-2 text-xs text-primary">running</span><span v-if="e.result?.isError" class="ml-2 text-xs text-danger">error</span></summary>
                <pre v-if="e.detail" class="box mt-2">{{ e.detail }}</pre>
                <template v-if="e.result?.text"><div class="mt-2 text-xs muted">{{ e.result.isError ? 'Error output' : 'Output' }}</div><pre class="box mt-1" :class="e.result.isError ? 'border-danger' : ''">{{ e.result.text }}</pre></template>
              </details>
              <span v-else><b>{{ e.verb }}</b> {{ e.summary || e.name }}<span v-if="!e.result" class="ml-2 text-xs text-primary">running</span></span>
            </template>
            <template v-else>
              <span class="mr-2 text-xs font-semibold uppercase muted">{{ KIND_LABEL[e.kind] || e.kind }}</span>
              <details v-if="long(e)"><summary class="cursor-pointer">{{ (e.text || '').slice(0, 260) }}…</summary><p class="mt-2 whitespace-pre-wrap">{{ e.text }}</p></details>
              <span v-else class="whitespace-pre-wrap">{{ e.text }}</span>
            </template>
          </div>
        </li>
      </ol>
    </section>
  </div>
</template>
