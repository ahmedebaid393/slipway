<script setup lang="ts">
import { computed } from 'vue';
import { msDur, usd } from '@/lib/format';
import type { Kpis, SpendByGroup, Ticket } from '@/types';

const props = defineProps<{
  /** Workspace-wide KPIs from /api/overview */
  kpis?: Kpis | null;
  /** Workspace tickets (used for aggregate spend-by-phase and fallback counts) */
  tickets?: Ticket[];
  /** Single ticket mode (for NowTab): shows ticket spend, active time, and spend by phase */
  ticket?: Ticket | null;
}>();

function groupFromAgents(t: Ticket): Required<SpendByGroup> {
  const by = t.effort?.cost?.byGroup;
  if (by && (by.build || by.review || by.coord)) {
    return { build: by.build || 0, review: by.review || 0, coord: by.coord || 0 };
  }
  let build = 0;
  let review = 0;
  let coord = 0;
  for (const a of t.agents || []) {
    const c = a.cost || 0;
    if (!c) continue;
    const role = String(a.role || '').toLowerCase();
    if (a.kind === 'coordinator' || role === 'coordinator') coord += c;
    else if (role.includes('review') || role.includes('verif')) review += c;
    else build += c;
  }
  return { build, review, coord };
}

const isTicketMode = computed(() => !!props.ticket);

const phaseSpend = computed<Required<SpendByGroup>>(() => {
  if (props.ticket) return groupFromAgents(props.ticket);
  const acc = { build: 0, review: 0, coord: 0 };
  for (const t of props.tickets || []) {
    if (t.sandbox) continue;
    const g = groupFromAgents(t);
    acc.build += g.build;
    acc.review += g.review;
    acc.coord += g.coord;
  }
  return acc;
});

const phaseTotal = computed(() => phaseSpend.value.build + phaseSpend.value.review + phaseSpend.value.coord);

const phases = computed(() => {
  const total = phaseTotal.value;
  return [
    { key: 'build', label: 'Build', amount: phaseSpend.value.build, pct: total ? (phaseSpend.value.build / total) * 100 : 0, color: 'bg-cyan-500' },
    { key: 'review', label: 'Review', amount: phaseSpend.value.review, pct: total ? (phaseSpend.value.review / total) * 100 : 0, color: 'bg-teal-400' },
    { key: 'coord', label: 'Coord', amount: phaseSpend.value.coord, pct: total ? (phaseSpend.value.coord / total) * 100 : 0, color: 'bg-indigo-400' },
  ];
});

// Workspace KPIs with graceful client-side fallbacks
const realTickets = computed(() => (props.tickets || []).filter((t) => !t.sandbox));
const inFlight = computed(() => props.kpis?.inFlight ?? realTickets.value.filter((t) => !t.finished && t.stage !== 'merged' && !t.control?.stopped).length);
const needsYou = computed(() => props.kpis?.needsYou ?? realTickets.value.filter((t) => t.headline?.owner === 'you' || t.headline?.owner === 'blocked').length);
const running = computed(() => props.kpis?.running ?? realTickets.value.reduce((n, t) => n + (t.agents || []).filter((a) => a.status === 'running').length, 0));
const merged = computed(() => props.kpis?.merged ?? realTickets.value.filter((t) => t.finished || t.stage === 'merged').length);
const totalSpend = computed(() => {
  if (props.ticket) return props.ticket.effort?.cost?.total ?? props.ticket.cost ?? (phaseTotal.value || null);
  if (props.kpis?.spend != null) return props.kpis.spend;
  const sum = realTickets.value.reduce((n, t) => n + (t.effort?.cost?.total ?? t.cost ?? 0), 0);
  return sum || (phaseTotal.value || null);
});
const activeMs = computed(() => {
  if (props.ticket) return props.ticket.effort?.time?.activeMs ?? null;
  if (props.kpis?.activeMs != null) return props.kpis.activeMs;
  const sum = realTickets.value.reduce((n, t) => n + (t.effort?.time?.activeMs ?? 0), 0);
  return sum || null;
});

const ticketAgentsRunning = computed(() => (props.ticket?.agents || []).filter((a) => a.status === 'running').length);
const ticketAgentsTotal = computed(() => (props.ticket?.agents || []).length);
const hasTicketTelemetry = computed(() => !isTicketMode.value || totalSpend.value != null || activeMs.value != null || phaseTotal.value > 0 || ticketAgentsTotal.value > 0);
</script>

<template>
  <section v-if="hasTicketTelemetry" class="sheet overflow-hidden" :aria-label="isTicketMode ? 'Ticket telemetry' : 'Workspace telemetry'">
    <div v-if="!isTicketMode" class="grid grid-cols-2 divide-x divide-y divide-surface-200 dark:divide-surface-800 sm:grid-cols-3 lg:grid-cols-6 lg:divide-y-0">
      <div class="flex flex-col gap-0.5 px-4 py-3">
        <span class="text-[11px] font-medium uppercase tracking-wider muted">In Flight</span>
        <span class="text-xl font-semibold tabular">{{ inFlight }}</span>
      </div>
      <div class="flex flex-col gap-0.5 px-4 py-3">
        <span class="text-[11px] font-medium uppercase tracking-wider muted">Needs You</span>
        <span class="text-xl font-semibold tabular" :class="needsYou > 0 ? 'text-primary' : ''">{{ needsYou }}</span>
      </div>
      <div class="flex flex-col gap-0.5 px-4 py-3">
        <span class="text-[11px] font-medium uppercase tracking-wider muted">Running</span>
        <span class="flex items-center gap-2 text-xl font-semibold tabular">
          <span v-if="running > 0" class="pulse-dot" />
          {{ running }}
        </span>
      </div>
      <div class="flex flex-col gap-0.5 px-4 py-3">
        <span class="text-[11px] font-medium uppercase tracking-wider muted">Merged</span>
        <span class="text-xl font-semibold tabular" :class="merged > 0 ? 'text-success' : ''">{{ merged }}</span>
      </div>
      <div class="flex flex-col gap-0.5 px-4 py-3">
        <span class="text-[11px] font-medium uppercase tracking-wider muted">Total Spend</span>
        <span class="text-xl font-semibold tabular">{{ usd(totalSpend) }}</span>
      </div>
      <div class="flex flex-col gap-0.5 px-4 py-3">
        <span class="text-[11px] font-medium uppercase tracking-wider muted">Active Time</span>
        <span class="text-xl font-semibold tabular">{{ msDur(activeMs) }}</span>
      </div>
    </div>

    <div v-else class="grid grid-cols-2 divide-x divide-surface-200 dark:divide-surface-800 sm:grid-cols-3">
      <div class="flex flex-col gap-0.5 px-4 py-3">
        <span class="text-[11px] font-medium uppercase tracking-wider muted">Total Spend</span>
        <span class="text-lg font-semibold tabular">{{ usd(totalSpend) }}</span>
      </div>
      <div class="flex flex-col gap-0.5 px-4 py-3">
        <span class="text-[11px] font-medium uppercase tracking-wider muted">Active Time</span>
        <span class="text-lg font-semibold tabular">{{ msDur(activeMs) }}</span>
      </div>
      <div class="col-span-2 flex flex-col gap-0.5 border-t border-surface-200 px-4 py-3 dark:border-surface-800 sm:col-span-1 sm:border-t-0">
        <span class="text-[11px] font-medium uppercase tracking-wider muted">Agents</span>
        <span class="flex items-center gap-2 text-lg font-semibold tabular">
          <span v-if="ticketAgentsRunning > 0" class="pulse-dot" />
          {{ ticketAgentsTotal }}<span v-if="ticketAgentsRunning > 0" class="text-xs font-normal text-primary">{{ ticketAgentsRunning }} running</span>
        </span>
      </div>
    </div>

    <!-- Spend by Phase bar -->
    <div class="hairline flex flex-col gap-2 border-t bg-surface-50/70 px-4 py-2.5 dark:bg-surface-950/60">
      <div class="flex flex-wrap items-center justify-between gap-2 text-xs">
        <span class="font-medium uppercase tracking-wider muted">Spend by Phase</span>
        <div class="flex flex-wrap items-center gap-x-4 gap-y-1 tabular">
          <span v-for="p in phases" :key="p.key" class="inline-flex items-center gap-1.5">
            <span class="h-2 w-2 rounded-full" :class="p.color" />
            <span class="muted">{{ p.label }}</span>
            <span class="font-medium text-color">{{ phaseTotal > 0 ? usd(p.amount) : '—' }}</span>
          </span>
        </div>
      </div>
      <div class="flex h-1.5 w-full overflow-hidden rounded-full bg-surface-200 dark:bg-surface-800" role="img" :aria-label="`Spend by phase: Build ${usd(phaseSpend.build)}, Review ${usd(phaseSpend.review)}, Coord ${usd(phaseSpend.coord)}`">
        <template v-if="phaseTotal > 0">
          <div
            v-for="p in phases"
            :key="p.key"
            class="h-full transition-all duration-300"
            :class="p.color"
            :style="{ width: `${p.pct}%` }"
            :title="`${p.label}: ${usd(p.amount)} (${Math.round(p.pct)}%)`"
          />
        </template>
      </div>
    </div>
  </section>
</template>
