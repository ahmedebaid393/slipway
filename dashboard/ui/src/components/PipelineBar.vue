<script setup lang="ts">
import { computed } from 'vue';
import Tag from 'primevue/tag';
import { PhCheck, PhClock, PhCoins, PhGitPullRequest, PhRobot, PhWarningCircle, PhStopCircle } from '@phosphor-icons/vue';
import { STAGES, stageIndex, usd, msDur, allPrs, plural, tagSev, type Sev, type Stage } from '@/lib/format';
import type { ReviewDoc, Ticket } from '@/types';

const props = withDefaults(defineProps<{ ticket: Ticket; running?: boolean; stopped?: boolean; waitingGate?: ReviewDoc | null }>(), { running: false, stopped: false, waitingGate: null });

type Step = Stage & { i: number; state: 'done' | 'current' | 'upcoming'; gateState: 'waiting' | 'approved' | 'pending' | null; to: string | null; title: string };

const currentIdx = computed(() => stageIndex(props.ticket));
const doneAll = computed(() => !!(props.ticket.finished || props.ticket.stage === 'merged'));
const isProblem = computed(() => props.stopped || !!props.ticket.blocked);

const steps = computed<Step[]>(() => {
  const t = props.ticket;
  const idx = currentIdx.value;
  return STAGES.map((st, i) => {
    const state = doneAll.value || i < idx ? 'done' : i === idx ? 'current' : 'upcoming';
    const rg = st.gate ? t.review?.gates?.[st.gate] : null;
    const approved = !!(st.gate && (t.gates?.[st.gate]?.approvedAt || rg?.decision?.decision === 'approve'));
    const waiting = !!rg?.waiting;
    const gateState = !st.gate ? null : waiting ? 'waiting' : approved ? 'approved' : 'pending';
    const doc = st.gate ? t.review?.docs?.find((d) => d.gate === st.gate)?.doc : null;
    const title = [st.desc, gateState === 'approved' ? `${st.gateLabel} approved` : gateState === 'waiting' ? `${st.gateLabel} waiting for your review` : null].filter(Boolean).join(' · ');
    return { ...st, i, state, gateState, to: doc ? `/${t.key}/review/${doc}` : null, title };
  });
});

const statusPill = computed<{ label: string; severity: Sev; pulse?: boolean } | null>(() => {
  if (props.stopped) return { label: 'Stopped', severity: 'danger' };
  if (props.ticket.blocked) return { label: 'Blocked', severity: 'danger' };
  if (props.waitingGate) return { label: `Waiting on ${props.waitingGate.label}`, severity: 'warn' };
  if (doneAll.value) return { label: 'Done', severity: 'success' };
  if (props.running) return { label: 'Running', severity: 'info', pulse: true };
  return null;
});

const spend = computed(() => {
  const agents = props.ticket.agents || [];
  const total = props.ticket.effort?.cost?.total ?? props.ticket.cost ?? 0;
  const hasCursor = agents.some((a) => a.runtime === 'cursor');
  const hasOllama = agents.some((a) => a.runtime === 'ollama');
  if (total > 0) return { label: hasCursor ? `${usd(total)} + Cursor` : `${usd(total)} spent`, title: hasCursor ? 'Recorded USD spend (Cursor runs use Cursor credits)' : 'Recorded USD spend' };
  if (hasOllama && !hasCursor) return { label: 'Free (Local)', title: 'Runs executed locally on Ollama at $0.00 cost' };
  if (hasCursor) return { label: 'Cursor credits', title: 'Cursor CLI runs use Cursor credits; USD cost is only reported for API-billed runs' };
  return null;
});
const activeTime = computed(() => { const ms = props.ticket.effort?.time?.activeMs; return ms ? msDur(ms) : null; });
const agentCount = computed(() => (props.ticket.agents || []).length);
const prCount = computed(() => allPrs(props.ticket).length);

function nodeClass(s: Step) {
  if (s.state === 'done') return 'bg-emerald-600 text-white border-emerald-600 dark:bg-emerald-500 dark:border-emerald-500';
  if (s.state === 'current') {
    if (isProblem.value) return 'bg-rose-600 text-white border-rose-600 ring-4 ring-rose-500/20';
    if (s.gateState === 'waiting') return 'bg-amber-500 text-white border-amber-500 ring-4 ring-amber-500/20';
    return `bg-primary text-primary-contrast border-primary ${props.running ? 'ring-4' : 'ring-2'} ring-primary/20`;
  }
  return 'bg-surface-0 dark:bg-surface-900 border-surface-300 dark:border-surface-600 text-muted-color';
}
function gateClass(g: Step['gateState']) {
  if (g === 'approved') return 'bg-emerald-500/10 text-emerald-700 dark:text-emerald-400 border-emerald-500/25';
  if (g === 'waiting') return 'bg-amber-500/15 text-amber-700 dark:text-amber-300 border-amber-500/35 font-medium';
  return 'bg-surface-100 text-muted-color border-surface-200 dark:bg-surface-800 dark:border-surface-700';
}
const PILL = 'inline-flex items-center gap-1 rounded-md border border-surface-200 bg-surface-50 px-2 py-0.5 text-muted-color dark:border-surface-700 dark:bg-surface-800/60';
</script>

<template>
  <section class="sheet flex flex-col gap-4 px-5 py-4">
    <div class="flex flex-wrap items-center justify-between gap-2">
      <div class="flex flex-wrap items-center gap-2 text-xs">
        <span class="font-semibold text-color">Step {{ currentIdx + 1 }} of {{ STAGES.length }}</span>
        <span class="muted">·</span>
        <span class="font-medium text-color">{{ STAGES[currentIdx]?.label }}</span>
        <Tag v-if="statusPill" :severity="tagSev(statusPill.severity)" class="!px-2 !py-0.5 !text-[11px]">
          <span class="inline-flex items-center gap-1.5"><span v-if="statusPill.pulse" class="pulse-dot" />{{ statusPill.label }}</span>
        </Tag>
      </div>
      <div class="flex flex-wrap items-center gap-1.5 text-xs tabular">
        <span v-if="activeTime" :class="PILL" title="Active agent time (idle gaps over 10 min excluded)"><PhClock :size="13" />{{ activeTime }}</span>
        <span v-if="spend" :class="PILL" :title="spend.title"><PhCoins :size="13" />{{ spend.label }}</span>
        <span v-if="agentCount" :class="PILL" title="Agent runs on this ticket"><PhRobot :size="13" />{{ plural(agentCount, 'agent') }}</span>
        <span v-if="prCount" :class="PILL" title="Pull requests opened"><PhGitPullRequest :size="13" />{{ plural(prCount, 'PR') }}</span>
      </div>
    </div>

    <ol class="m-0 flex list-none items-start overflow-x-auto p-0 pt-1">
      <li v-for="(st, idx) in steps" :key="st.key" class="flex min-w-[78px] flex-1 flex-col items-center text-center" :title="st.title">
        <div class="flex w-full items-center">
          <span class="h-[2px] flex-1" :class="idx === 0 ? 'invisible' : st.state !== 'upcoming' ? 'bg-emerald-600/70 dark:bg-emerald-500/70' : 'bg-surface-200 dark:bg-surface-700'" />
          <component
            :is="st.to ? 'router-link' : 'span'"
            :to="st.to || undefined"
            class="flex h-7 w-7 shrink-0 items-center justify-center rounded-full border text-[11px] font-semibold no-underline transition-transform duration-150"
            :class="[nodeClass(st), st.to ? 'cursor-pointer hover:scale-110' : '']"
          >
            <PhCheck v-if="st.state === 'done'" :size="13" weight="bold" />
            <PhStopCircle v-else-if="st.state === 'current' && stopped" :size="14" weight="bold" />
            <PhWarningCircle v-else-if="st.state === 'current' && ticket.blocked" :size="14" weight="bold" />
            <span v-else>{{ idx + 1 }}</span>
          </component>
          <span class="h-[2px] flex-1" :class="idx === steps.length - 1 ? 'invisible' : st.state === 'done' ? 'bg-emerald-600/70 dark:bg-emerald-500/70' : 'bg-surface-200 dark:bg-surface-700'" />
        </div>
        <span class="mt-1.5 text-[11px] leading-tight" :class="st.state === 'current' ? 'font-semibold text-color' : st.state === 'done' ? 'font-medium text-color' : 'muted'">{{ st.label }}</span>
        <component
          :is="st.to ? 'router-link' : 'span'"
          v-if="st.gateLabel"
          :to="st.to || undefined"
          class="mt-1 inline-flex items-center gap-0.5 rounded-full border px-1.5 py-px text-[10px] leading-tight no-underline"
          :class="[gateClass(st.gateState), st.to ? 'hover:opacity-80' : '']"
        >
          {{ st.gateLabel }}<span v-if="st.gateState === 'approved'"> ✓</span>
        </component>
      </li>
    </ol>
  </section>
</template>
