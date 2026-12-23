<script setup lang="ts">
import { computed } from 'vue';
import Tag from 'primevue/tag';
import { num, tokensTotal, usd } from '@/lib/format';
import type { Tokens } from '@/types';

const props = defineProps<{
  tokens?: Tokens | null;
  cost?: number | null;
  model?: string | null;
  rateSource?: string | null;
  title?: string;
  compact?: boolean;
}>();

const total = computed(() => tokensTotal(props.tokens || undefined));

const segments = computed(() => {
  const t = props.tokens;
  const sum = total.value;
  const rows = [
    { key: 'input', label: 'Input', value: t?.input || 0, color: 'bg-cyan-500' },
    { key: 'output', label: 'Output', value: t?.output || 0, color: 'bg-teal-400' },
    { key: 'cacheRead', label: 'Cache Read', value: t?.cacheRead || 0, color: 'bg-sky-400' },
    { key: 'cacheWrite', label: 'Cache Write', value: t?.cacheWrite || 0, color: 'bg-amber-400' },
  ];
  return rows.map((r) => ({ ...r, pct: sum > 0 ? (r.value / sum) * 100 : 0 }));
});

const displayModel = computed(() => (props.model ? props.model.replace(/^claude-/, '') : null));
</script>

<template>
  <!-- Compact inline mode for table cells -->
  <div v-if="compact" class="flex min-w-[9rem] flex-col gap-1">
    <div class="flex items-baseline justify-between gap-2 text-xs tabular">
      <span class="font-medium text-color">{{ total > 0 ? `${num(total)} tok` : '—' }}</span>
      <span class="muted">{{ cost != null ? usd(cost) : '—' }}</span>
    </div>
    <div
      class="flex h-1.5 w-full overflow-hidden rounded-full bg-surface-200 dark:bg-surface-800"
      :title="total > 0 ? segments.map((s) => `${s.label}: ${num(s.value)}`).join(' · ') : 'No token telemetry'"
    >
      <template v-if="total > 0">
        <div
          v-for="seg in segments"
          :key="seg.key"
          class="h-full"
          :class="seg.color"
          :style="{ width: `${seg.pct}%` }"
        />
      </template>
    </div>
  </div>

  <!-- Full breakdown card -->
  <section v-else class="sheet flex flex-col gap-3 p-4" aria-label="Token and cost breakdown">
    <div class="flex flex-wrap items-center justify-between gap-2">
      <div class="flex flex-wrap items-center gap-2">
        <h3 class="m-0 text-sm font-semibold">{{ title || 'Token & cost breakdown' }}</h3>
        <Tag v-if="displayModel" severity="secondary" :value="displayModel" class="mono !text-[11px]" />
        <Tag v-if="rateSource" severity="info" :value="rateSource" class="!text-[11px]" />
      </div>
      <div class="flex items-baseline gap-3 text-sm tabular">
        <span class="muted">{{ total > 0 ? `${num(total)} total tokens` : 'No token data' }}</span>
        <span class="font-semibold text-color">{{ cost != null ? usd(cost) : '—' }}</span>
      </div>
    </div>

    <div
      class="flex h-2.5 w-full overflow-hidden rounded-full bg-surface-200 dark:bg-surface-800"
      role="img"
      :aria-label="total > 0 ? segments.map((s) => `${s.label} ${num(s.value)}`).join(', ') : 'No token telemetry'"
    >
      <template v-if="total > 0">
        <div
          v-for="seg in segments"
          :key="seg.key"
          class="h-full transition-all duration-300"
          :class="seg.color"
          :style="{ width: `${seg.pct}%` }"
          :title="`${seg.label}: ${num(seg.value)} (${seg.pct.toFixed(1)}%)`"
        />
      </template>
    </div>

    <dl class="m-0 grid grid-cols-2 gap-3 text-xs sm:grid-cols-4">
      <div v-for="seg in segments" :key="seg.key" class="flex flex-col gap-0.5">
        <dt class="flex items-center gap-1.5 muted">
          <span class="h-2 w-2 shrink-0 rounded-full" :class="seg.color" />
          {{ seg.label }}
        </dt>
        <dd class="m-0 flex items-baseline gap-1.5 tabular">
          <span class="text-sm font-semibold text-color">{{ num(seg.value) }}</span>
          <span v-if="total > 0" class="muted">{{ Math.round(seg.pct) }}%</span>
        </dd>
      </div>
    </dl>
  </section>
</template>
