<script setup lang="ts">
import { ref, computed, watch, onBeforeUnmount } from 'vue';
import { getJson } from '@/lib/api';
import { clockS } from '@/lib/format';
import type { AgentEvent } from '@/types';

// The last few things one running agent did, refreshed every 2 s; the full timeline is in the agent view.
const props = defineProps<{ ticketKey: string; agentId: string }>();
const SHOWN = 6;
const MORE = 30;
const events = ref<AgentEvent[]>([]);
const expanded = ref(false);
let etag: string | null = null; let timer: ReturnType<typeof setTimeout> | undefined; let gen = 0;

async function poll() {
  clearTimeout(timer);
  const me = gen;
  try {
    const r = await getJson<{ events?: AgentEvent[] }>(`/api/agent?id=${props.agentId}`, etag);
    if (me !== gen) return;
    if (!r.notModified) { etag = r.etag; events.value = (r.json.events || []).filter((e) => e.kind === 'tool' || e.kind === 'say'); }
  } catch { /* the top bar shows the connection */ }
  if (me === gen) timer = setTimeout(poll, 2000);
}
watch(() => props.agentId, () => { gen += 1; etag = null; events.value = []; poll(); }, { immediate: true });
onBeforeUnmount(() => { gen += 1; clearTimeout(timer); });

const recent = computed(() => events.value.slice(-(expanded.value ? MORE : SHOWN)).reverse());
const line = (e: AgentEvent) => String(e.kind === 'say' ? e.text : e.summary || e.name || '').split('\n')[0];
</script>

<template>
  <div class="sheet flex flex-col overflow-hidden">
    <p v-if="!recent.length" class="m-0 px-4 py-3 text-sm muted">Starting…</p>
    <ol v-else class="m-0 list-none p-0">
      <li v-for="(e, n) in recent" :key="e.i" class="hairline flex gap-3 border-b px-4 py-2 text-sm last:border-0" :class="n ? '' : 'font-medium'">
        <span class="w-16 shrink-0 text-xs muted tabular">{{ clockS(e.ts) }}</span>
        <span class="w-20 shrink-0 truncate text-xs font-semibold uppercase" :class="e.result?.isError ? 'text-danger' : 'muted'">{{ e.kind === 'say' ? 'Said' : e.verb }}</span>
        <span class="min-w-0 flex-1 truncate">{{ line(e) }}</span>
        <span v-if="e.kind === 'tool' && !e.result" class="shrink-0 text-xs text-primary">running</span>
      </li>
    </ol>
    <div class="hairline flex items-center gap-4 border-t px-4 py-2 text-sm">
      <button v-if="events.length > SHOWN" type="button" class="text-primary" @click="expanded = !expanded">{{ expanded ? 'Show less' : `Show the last ${Math.min(MORE, events.length)}` }}</button>
      <router-link :to="`/${ticketKey}/${agentId}`" class="text-primary no-underline hover:underline">Full timeline</router-link>
    </div>
  </div>
</template>
