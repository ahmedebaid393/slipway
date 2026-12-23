<script setup lang="ts">
import { ref, computed } from 'vue';
import { useRouter } from 'vue-router';
import Tag from 'primevue/tag';
import Checkbox from 'primevue/checkbox';
import EmptyState from '@/components/EmptyState.vue';
import TokenBreakdown from '@/components/TokenBreakdown.vue';
import { useTicket } from '@/composables/useTicket';
import { roleName, ROLE_DESC, AGENT_STATUS, when, dur, tagSev, type Sev } from '@/lib/format';
import type { Agent, Tokens } from '@/types';

const { ticket: t } = useTicket();
const router = useRouter();
const showSub = ref(false);
const ORDER: Record<string, number> = { running: 0, paused: 1 };
const SEV: Record<string, Sev> = { running: 'primary', paused: 'warn', done: 'success', failed: 'danger', stopped: 'secondary', idle: 'secondary' };

const rows = computed(() => (t.value?.agents || [])
  .filter((x) => showSub.value || !String(x.role).includes(' › '))
  .sort((x, y) => (ORDER[x.status] ?? 9) - (ORDER[y.status] ?? 9) || String(y.startedAt).localeCompare(String(x.startedAt))));

const aggregateTokens = computed<Tokens>(() => rows.value.reduce((acc, a) => ({
  input: acc.input + (a.tokens?.input || 0),
  output: acc.output + (a.tokens?.output || 0),
  cacheRead: acc.cacheRead + (a.tokens?.cacheRead || 0),
  cacheWrite: acc.cacheWrite + (a.tokens?.cacheWrite || 0),
}), { input: 0, output: 0, cacheRead: 0, cacheWrite: 0 }));

const aggregateCost = computed<number | null>(() => {
  const sum = rows.value.reduce((n, a) => n + (a.cost || 0), 0);
  return sum > 0 ? sum : (t.value?.effort?.cost?.total ?? t.value?.cost ?? null);
});

const hasTokenData = computed(() => {
  const tok = aggregateTokens.value;
  return tok.input + tok.output + tok.cacheRead + tok.cacheWrite > 0 || aggregateCost.value != null;
});

const open = (x: Agent) => router.push(`/${t.value?.key}/${x.id}`);
</script>

<template>
  <div v-if="t" class="flex flex-col gap-4">
    <div class="flex items-center justify-between">
      <p class="m-0 text-sm muted">Every agent that worked on this ticket, running ones first.</p>
      <div class="flex items-center gap-2">
        <Checkbox v-model="showSub" input-id="show-sub" binary />
        <label for="show-sub" class="text-sm">Show helper subagents</label>
      </div>
    </div>

    <TokenBreakdown
      v-if="rows.length && hasTokenData"
      :tokens="aggregateTokens"
      :cost="aggregateCost"
      title="Ticket token & cost totals"
    />

    <EmptyState v-if="!rows.length" title="No agents yet" subtitle="They appear as soon as the workflow starts working on the ticket." />
    <div v-else class="sheet overflow-x-auto">
      <table class="w-full border-collapse text-sm">
        <thead>
          <tr class="hairline border-b text-left text-xs muted">
            <th class="px-4 py-2.5 font-medium">Agent</th>
            <th class="px-3 py-2.5 font-medium">Status</th>
            <th class="px-3 py-2.5 font-medium">Model</th>
            <th class="px-3 py-2.5 font-medium">Started</th>
            <th class="px-3 py-2.5 text-right font-medium">Ran for</th>
            <th class="px-3 py-2.5 text-right font-medium">Actions</th>
            <th class="px-3 py-2.5 font-medium">Tokens &amp; Spend</th>
            <th class="px-3 py-2.5 font-medium">Doing / last</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="x in rows" :key="x.id" class="row-hover hairline cursor-pointer border-b last:border-0" tabindex="0" @click="open(x)" @keydown.enter="open(x)">
            <td class="px-4 py-2.5">
              <div class="font-semibold">{{ roleName(x.role) }}</div>
              <div class="text-xs muted">{{ x.description || ROLE_DESC[x.role] || x.kind }}</div>
            </td>
            <td class="px-3 py-2.5">
              <Tag :severity="tagSev(SEV[x.status] || 'secondary')" :value="AGENT_STATUS[x.status] || x.status" />
              <div v-if="x.waiting" class="mt-1 text-xs text-primary">waiting for you</div>
            </td>
            <td class="mono px-3 py-2.5 text-xs">{{ (x.model || '—').replace(/^claude-/, '') }}</td>
            <td class="whitespace-nowrap px-3 py-2.5 text-xs muted">{{ when(x.startedAt) }}</td>
            <td class="tabular px-3 py-2.5 text-right">{{ dur(x.startedAt, x.status === 'running' ? null : x.lastAt) }}</td>
            <td class="tabular px-3 py-2.5 text-right">{{ x.counts.tools }}<span v-if="x.counts.errors" class="text-danger"> · {{ x.counts.errors }} err</span></td>
            <td class="px-3 py-2.5">
              <TokenBreakdown :tokens="x.tokens" :cost="x.cost" compact />
            </td>
            <td class="max-w-xs truncate px-3 py-2.5 text-xs muted">{{ x.now || '—' }}</td>
          </tr>
        </tbody>
      </table>
    </div>
  </div>
</template>
