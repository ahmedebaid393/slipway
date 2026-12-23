<script setup lang="ts">
import { ref, computed } from 'vue';
import Tag from 'primevue/tag';
import EmptyState from '@/components/EmptyState.vue';
import PolicyPanel from '@/components/PolicyPanel.vue';
import { useTicket } from '@/composables/useTicket';
import { clock, day } from '@/lib/format';
import type { GuardLine } from '@/types';

type Item = { heading: string } | { ts: string; kind: 'log'; text: string } | { ts: string; kind: 'guard'; g: GuardLine };
const { ticket: t } = useTicket();
const filter = ref('all'); // all | log | guard
const FILTERS = [['all', 'Everything'], ['log', 'Workflow log'], ['guard', 'Guard']];

// one timeline: the workflow log and the guard's decisions, newest first, one day heading per day
const items = computed<Item[]>(() => {
  const x = t.value; if (!x) return [];
  const log = filter.value === 'guard' ? [] : (x.log || []).filter((l) => l.ts).map((l) => ({ ts: l.ts!, kind: 'log' as const, text: l.text }));
  const guard = filter.value === 'log' ? [] : (x.guard || []).filter((g) => g.ts).map((g) => ({ ts: g.ts!, kind: 'guard' as const, g }));
  return [...log, ...guard].sort((a, b) => String(b.ts).localeCompare(String(a.ts)));
});
const withDays = computed<Item[]>(() => {
  let last = '';
  return items.value.flatMap((i) => { if (!('ts' in i)) return [i]; const d = day(i.ts); const out = d !== last ? [{ heading: d }, i] : [i]; last = d; return out; });
});
const keyOf = (i: Item, n: number) => ('heading' in i ? `d-${i.heading}` : `${i.ts}-${n}`);
</script>

<template>
  <div v-if="t" class="flex flex-col gap-4">
    <PolicyPanel />

    <div class="flex items-center gap-1" role="group" aria-label="Filter">
      <button
        v-for="[k, label] in FILTERS"
        :key="k"
        type="button"
        class="rounded-full px-3 py-1 text-sm transition-colors"
        :class="filter === k ? 'bg-primary text-primary-contrast' : 'text-muted-color hover:bg-surface-100 dark:hover:bg-surface-800'"
        :aria-pressed="filter === k"
        @click="filter = k"
      >{{ label }}</button>
      <span class="ml-auto text-xs muted">~/.slipway/{{ t.key }}/log.md</span>
    </div>
    <EmptyState v-if="!items.length" :title="filter === 'guard' ? 'The guard hasn\'t stopped anything' : 'Nothing logged yet'" subtitle="Workflow steps and guard decisions for this ticket appear here." />
    <ol v-else class="sheet m-0 list-none overflow-hidden p-0">
      <template v-for="(i, n) in withDays" :key="keyOf(i, n)">
        <li v-if="'heading' in i" class="hairline border-b bg-surface-50 px-4 py-1.5 text-xs font-semibold uppercase tracking-wide muted dark:bg-surface-950">{{ i.heading }}</li>
        <li v-else-if="i.kind === 'log'" class="hairline flex items-baseline gap-3 border-b px-4 py-2 last:border-0">
          <span class="w-12 shrink-0 text-xs muted tabular">{{ clock(i.ts) }}</span>
          <span class="min-w-0 flex-1 text-sm">{{ i.text }}</span>
        </li>
        <li v-else class="hairline flex items-start gap-3 border-b px-4 py-2 last:border-0">
          <span class="w-12 shrink-0 pt-0.5 text-xs muted tabular">{{ clock(i.ts) }}</span>
          <Tag :severity="i.g.decision === 'deny' ? 'danger' : 'warn'" :value="i.g.decision === 'deny' ? 'Denied' : 'Asked'" />
          <div class="min-w-0 flex-1 text-sm">
            {{ i.g.reason }}
            <code v-if="i.g.input" class="mono mt-0.5 block break-all text-xs muted">{{ i.g.tool }}: {{ i.g.input }}</code>
          </div>
        </li>
      </template>
    </ol>
  </div>
</template>
