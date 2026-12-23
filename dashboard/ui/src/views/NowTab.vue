<script setup lang="ts">
import { ref, computed } from 'vue';
import Button from 'primevue/button';
import Tag from 'primevue/tag';
import { PhCopy, PhCheckCircle, PhArrowSquareOut } from '@phosphor-icons/vue';
import PendingCard from '@/components/PendingCard.vue';
import LiveActivity from '@/components/LiveActivity.vue';
import KpiStrip from '@/components/KpiStrip.vue';
import EmptyState from '@/components/EmptyState.vue';
import { useTicket } from '@/composables/useTicket';
import { useSessionStore } from '@/stores/session';
import { useUiStore } from '@/stores/ui';
import { allPrs, prState, roleName, dur, ago, safeUrl, OWNER_LABEL, usd, plural, hours, tagSev } from '@/lib/format';
import type { AttentionItem } from '@/types';

const s = useSessionStore();
const ui = useUiStore();
const { ticket: t } = useTicket();

const RUN_LABEL: Record<string, string> = { 'fix-review': 'Fix review threads', merge: 'Merge', watch: 'Watch the PRs', 'watch stop': 'Stop watching', '': 'Continue' };
const attention = computed(() => t.value?.attention || []);
// items the header's primary button already does (resume, open review, continue, merge) aren't repeated as buttons
const covered = (i: AttentionItem) => i.control === 'continue' || i.control === 'resume' || !!i.review || i.run === 'merge';
const focus = computed(() => attention.value.filter((i) => (i.level === 'you' || i.level === 'blocked') && i.control !== 'resume'));
const also = computed(() => attention.value.filter((i) => i.level === 'warn' || i.level === 'others'));
const live = computed(() => (t.value?.agents || []).filter((x) => x.status === 'running' && !String(x.role).includes(' › ')).slice(0, 4));
const pickedId = ref<string | null>(null);
const watched = computed(() => live.value.find((x) => x.id === pickedId.value) || live.value[0] || null);
const prs = computed(() => (t.value ? allPrs(t.value) : []));
const run = computed(() => t.value?.control?.run);
const working = computed(() => run.value?.status === 'running' || run.value?.status === 'waiting' || live.value.length > 0);
const onCursor = computed(() => (run.value?.runtime === 'cursor' ? ' · on Cursor' : ''));
const runLine = computed(() => {
  const r = run.value;
  if (!r) return null;
  if (r.status === 'running') return `${r.prompt} · running for ${dur(r.startedAt)}${onCursor.value}${r.pending?.length ? ` · waiting for you (${r.pending.length})` : ''}`;
  if (r.status === 'waiting') return `${r.prompt} · stopped for your answer; it continues the same session${onCursor.value}`;
  return `${r.prompt} · ${r.status} ${ago(r.endedAt)}${onCursor.value}${r.cost != null ? ` · ${usd(r.cost)}` : ''}${r.error ? ` · ${r.error}` : ''}`;
});
const gateOwner = computed(() => t.value?.headline?.owner || '');

async function copy(cmd: string) {
  try { await navigator.clipboard.writeText(cmd); ui.notify(`Copied: ${cmd}`, 'ok'); } catch { ui.notify('Copy is blocked here; select the text instead', 'info'); }
}
</script>

<template>
  <div v-if="t" class="flex flex-col gap-6">
    <!-- the one thing in focus -->
    <section class="flex flex-col gap-3" aria-label="What needs you">
      <article v-for="(i, n) in focus" :key="`${i.title}-${n}`" class="sheet flex flex-col gap-3 p-5" :class="i.level === 'blocked' ? 'border-l-4 border-l-rose-500' : 'border-l-4 border-l-primary'">
        <div class="flex items-start gap-3">
          <Tag :severity="i.level === 'blocked' ? 'danger' : undefined" :value="i.level === 'blocked' ? 'Blocked' : 'Needs you'" />
          <div class="min-w-0 flex-1">
            <h2 class="m-0 text-base font-semibold">{{ i.title }}</h2>
            <p v-if="i.detail || i.hint" class="m-0 mt-1 text-sm muted">{{ [i.detail, i.hint].filter(Boolean).join(' · ') }}</p>
          </div>
          <span v-if="i.at" class="shrink-0 text-xs muted">{{ ago(i.at) }}</span>
        </div>
        <PendingCard v-if="i.pending" :ticket-key="t.key" :pending="i.pending" />
        <div v-if="!covered(i) || i.control === 'unblock' || i.command || safeUrl(i.url) || i.agentId" class="flex flex-wrap items-center gap-2">
          <Button v-if="i.control === 'unblock'" :disabled="!s.canWrite || working" label="Unblock & continue" @click="s.runOp(t.key, 'unblock')" />
          <Button v-else-if="i.run !== undefined && !covered(i) && !i.control" severity="secondary" :disabled="!s.canWrite" :label="RUN_LABEL[i.run] || i.run" @click="s.runOp(t.key, 'start', i.run)" />
          <button v-else-if="i.command" type="button" class="hairline mono inline-flex items-center gap-2 rounded-lg border bg-surface-50 px-2.5 py-1.5 text-xs dark:bg-surface-950" title="Copy, then paste it in Claude Code or a terminal" @click="copy(i.command)">
            {{ i.command }}<PhCopy :size="14" />
          </button>
          <a v-if="safeUrl(i.url)" :href="i.url" target="_blank" rel="noopener noreferrer" class="inline-flex items-center gap-1 text-sm text-primary no-underline hover:underline">Open on GitHub<PhArrowSquareOut :size="14" /></a>
          <router-link v-if="i.agentId" :to="`/${t.key}/${i.agentId}`" class="text-sm text-primary no-underline hover:underline">Open the agent</router-link>
        </div>
      </article>

      <div v-if="!focus.length" class="sheet flex items-start gap-3 p-5">
        <PhCheckCircle :size="22" class="mt-0.5 shrink-0" :class="gateOwner === 'blocked' ? 'text-danger' : 'text-success'" />
        <div>
          <div class="text-sm font-semibold">{{ OWNER_LABEL[gateOwner] || 'Status' }}</div>
          <p class="m-0 mt-0.5 text-sm muted">{{ t.headline?.text }}</p>
        </div>
      </div>
    </section>

    <!-- what the agents are doing -->
    <section v-if="runLine || live.length" class="flex flex-col gap-2" aria-label="Running now">
      <h3 class="m-0 text-sm font-semibold">Running now</h3>
      <p v-if="runLine" class="m-0 text-sm muted">{{ runLine }}</p>
      <ul v-if="live.length > 1" class="sheet m-0 list-none divide-y divide-surface-200 p-0 dark:divide-surface-800">
        <li v-for="x in live" :key="x.id">
          <button type="button" class="row-hover flex w-full items-center gap-3 px-4 py-2.5 text-left" :class="x.id === watched?.id ? 'bg-surface-100 dark:bg-surface-800' : ''" :aria-pressed="x.id === watched?.id" @click="pickedId = x.id">
            <span class="pulse-dot" />
            <b class="shrink-0 text-sm text-color">{{ roleName(x.role) }}</b>
            <span class="min-w-0 flex-1 truncate text-sm muted">{{ x.now || 'starting…' }}</span>
            <span class="shrink-0 text-xs muted tabular">{{ dur(x.startedAt) }}</span>
          </button>
        </li>
      </ul>
      <template v-if="watched">
        <p class="m-0 flex items-center gap-2 text-sm"><span class="pulse-dot" /><b>{{ roleName(watched.role) }}</b><span class="muted">· running for {{ dur(watched.startedAt) }}</span></p>
        <LiveActivity :ticket-key="t.key" :agent-id="watched.id" />
      </template>
    </section>

    <!-- ticket telemetry & spend by phase -->
    <KpiStrip :ticket="t" />

    <!-- pull requests -->
    <section v-if="prs.length" class="flex flex-col gap-2" aria-label="Pull requests">
      <div class="flex items-baseline justify-between">
        <h3 class="m-0 text-sm font-semibold">Pull requests</h3>
        <router-link :to="`/${t.key}/prs`" class="text-sm text-primary no-underline hover:underline">Details</router-link>
      </div>
      <ul class="sheet m-0 list-none divide-y divide-surface-200 p-0 dark:divide-surface-800">
        <li v-for="p in prs" :key="`${p.repo}-${p.number}`" class="flex items-center gap-3 px-4 py-2.5">
          <span class="w-28 shrink-0 truncate text-sm font-semibold">{{ p.base }}</span>
          <a v-if="safeUrl(p.url)" :href="p.url" target="_blank" rel="noopener noreferrer" class="shrink-0 text-sm text-primary no-underline hover:underline">#{{ p.number }}</a>
          <span class="min-w-0 flex-1 truncate text-sm muted">{{ p.repo }}{{ p.isDraft ? ' · draft' : '' }}</span>
          <span v-if="p.checks" class="shrink-0 text-xs muted tabular">{{ p.checks.failed ? `${p.checks.failed} failing` : p.checks.pending ? `${p.checks.pending} running` : 'checks passing' }}</span>
          <Tag :severity="tagSev(prState(p).sev)" :value="prState(p).text" />
        </li>
      </ul>
    </section>
    <EmptyState v-else-if="t.stage === 'in-review' || t.stage === 'pr'" title="No pull requests yet" subtitle="They open after the automated review." />

    <!-- how it went: metrics.json, written at in-review and merged -->
    <section v-if="t.metrics" class="flex flex-col gap-2" aria-label="Metrics">
      <h3 class="m-0 text-sm font-semibold">How it went</h3>
      <dl class="sheet m-0 grid grid-cols-2 gap-4 p-5 text-sm sm:grid-cols-4">
        <div><dt class="muted">To the PRs</dt><dd class="m-0 text-lg font-semibold tabular">{{ hours(t.metrics.leadTime.hoursToPr) }}</dd></div>
        <div><dt class="muted">You stepped in</dt><dd class="m-0 text-lg font-semibold tabular">{{ plural(t.metrics.interventions.total, 'time') }}</dd><dd class="m-0 text-xs muted">{{ t.metrics.interventions.gateDecisions }} gate · {{ t.metrics.interventions.allows }} allow · {{ t.metrics.interventions.answers }} answer</dd></div>
        <div><dt class="muted">Cost</dt><dd class="m-0 text-lg font-semibold tabular">{{ usd(t.metrics.cost.totalUsd) }}</dd><dd class="m-0 text-xs muted">{{ usd(t.metrics.cost.headlessUsd) }} agents · {{ usd(t.metrics.cost.uiUsd) }} coordinator</dd></div>
        <div><dt class="muted">Blocked</dt><dd class="m-0 text-lg font-semibold tabular">{{ plural(t.metrics.blockedCount, 'time') }}</dd><dd class="m-0 text-xs muted">{{ t.metrics.continuations }} continuation(s)</dd></div>
      </dl>
    </section>

    <!-- everything else, quietly -->
    <details v-if="also.length" class="text-sm">
      <summary class="cursor-pointer text-sm muted">Also on this ticket · {{ plural(also.length, 'item') }}</summary>
      <ul class="m-0 mt-2 flex list-none flex-col gap-1.5 p-0">
        <li v-for="(i, n) in also" :key="`${i.title}-${n}`" class="flex gap-2">
          <Tag :severity="i.level === 'warn' ? 'warn' : 'secondary'" :value="i.level === 'warn' ? 'Check' : 'Waiting'" />
          <span>{{ i.title }}<span v-if="i.detail" class="muted"> · {{ i.detail }}</span></span>
        </li>
      </ul>
    </details>
  </div>
</template>
