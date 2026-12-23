<script setup lang="ts">
import { computed, onMounted, ref } from 'vue';
import Button from 'primevue/button';
import Tag from 'primevue/tag';
import Skeleton from 'primevue/skeleton';
import { PhArrowsClockwise, PhGlobe, PhLock, PhShieldCheck, PhShieldWarning, PhWarning } from '@phosphor-icons/vue';
import { fetchPolicy } from '@/lib/api';
import { ago, shortPath } from '@/lib/format';
import type { PolicyStatus } from '@/types';

const policy = ref<PolicyStatus | null>(null);
const loading = ref(true);
const error = ref('');

async function load() {
  loading.value = true;
  error.value = '';
  try {
    policy.value = await fetchPolicy();
  } catch (e) {
    error.value = e instanceof Error ? e.message : 'Could not load policy status';
  } finally {
    loading.value = false;
  }
}

onMounted(load);

const sandboxBadge = computed(() => {
  const p = policy.value;
  if (!p) return { sev: 'secondary' as const, label: 'Unknown' };
  if (p.sandboxEnabled && p.failClosed && !p.allowUnsandboxed) return { sev: 'success' as const, label: 'Active · Fail-closed' };
  if (p.sandboxEnabled && p.allowUnsandboxed) return { sev: 'warn' as const, label: 'Active · Unsandboxed allowed' };
  if (p.sandboxEnabled) return { sev: 'info' as const, label: 'Active' };
  return { sev: 'danger' as const, label: 'Disabled' };
});
</script>

<template>
  <section class="sheet flex flex-col gap-4 p-4" aria-label="Guard and macOS Sandbox policy">
    <div class="flex flex-wrap items-center justify-between gap-2">
      <div class="flex items-center gap-2">
        <component :is="policy?.globalStop || !policy?.sandboxEnabled ? PhShieldWarning : PhShieldCheck" :size="18" :class="policy?.globalStop ? 'text-danger' : 'text-primary'" />
        <h3 class="m-0 text-sm font-semibold">Guard &amp; macOS Sandbox Policy</h3>
        <Tag v-if="policy" :severity="sandboxBadge.sev" :value="sandboxBadge.label" />
        <Tag v-if="policy?.globalStop" severity="danger" value="Emergency brake ON" />
      </div>
      <Button text severity="secondary" size="small" :loading="loading" title="Refresh policy status" @click="load">
        <PhArrowsClockwise :size="14" />
        <span>Refresh</span>
      </Button>
    </div>

    <div v-if="loading && !policy" class="grid gap-3 sm:grid-cols-4">
      <Skeleton v-for="n in 4" :key="n" height="3.25rem" />
    </div>

    <p v-else-if="error" class="m-0 text-sm text-danger">{{ error }}</p>

    <template v-else-if="policy">
      <!-- Top status tiles -->
      <div class="grid grid-cols-2 gap-3 sm:grid-cols-4">
        <div class="hairline flex flex-col gap-0.5 rounded-lg border bg-surface-50/70 px-3 py-2.5 dark:bg-surface-950/60">
          <span class="flex items-center gap-1 text-[11px] font-medium uppercase tracking-wider muted"><PhWarning :size="12" /> Emergency Brake</span>
          <span class="text-sm font-semibold" :class="policy.globalStop ? 'text-danger' : 'text-success'">
            {{ policy.globalStop ? 'ENGAGED (STOP)' : 'Disarmed' }}
          </span>
        </div>

        <div class="hairline flex flex-col gap-0.5 rounded-lg border bg-surface-50/70 px-3 py-2.5 dark:bg-surface-950/60">
          <span class="flex items-center gap-1 text-[11px] font-medium uppercase tracking-wider muted"><PhLock :size="12" /> Protected Paths</span>
          <span class="text-sm font-semibold tabular">{{ policy.protectedPaths.length }}</span>
        </div>

        <div class="hairline flex flex-col gap-0.5 rounded-lg border bg-surface-50/70 px-3 py-2.5 dark:bg-surface-950/60">
          <span class="text-[11px] font-medium uppercase tracking-wider muted">Guard Denied</span>
          <span class="text-sm font-semibold tabular" :class="policy.guardSummary.denied > 0 ? 'text-danger' : ''">{{ policy.guardSummary.denied }}</span>
        </div>

        <div class="hairline flex flex-col gap-0.5 rounded-lg border bg-surface-50/70 px-3 py-2.5 dark:bg-surface-950/60">
          <span class="text-[11px] font-medium uppercase tracking-wider muted">Guard Asked</span>
          <span class="text-sm font-semibold tabular" :class="policy.guardSummary.asked > 0 ? 'text-warning' : ''">{{ policy.guardSummary.asked }}</span>
        </div>
      </div>

      <!-- Allowlisted domains -->
      <div class="flex flex-col gap-1.5">
        <div class="flex items-center gap-1.5 text-xs font-medium muted">
          <PhGlobe :size="13" />
          <span>Allowlisted domains ({{ policy.allowedDomains.length }})</span>
        </div>
        <div v-if="policy.allowedDomains.length" class="flex flex-wrap gap-1.5">
          <span
            v-for="domain in policy.allowedDomains"
            :key="domain"
            class="hairline mono rounded-md border bg-surface-50 px-2 py-0.5 text-[11px] text-color dark:bg-surface-950"
          >{{ domain }}</span>
        </div>
        <p v-else class="m-0 text-xs muted">No network domains allowlisted (full network isolation).</p>
      </div>

      <!-- Protected paths collapsible -->
      <details v-if="policy.protectedPaths.length" class="text-xs">
        <summary class="cursor-pointer font-medium muted">Protected paths ({{ policy.protectedPaths.length }})</summary>
        <ul class="m-0 mt-1.5 flex list-none flex-wrap gap-1.5 p-0">
          <li
            v-for="p in policy.protectedPaths"
            :key="p"
            class="hairline mono rounded border bg-surface-50 px-2 py-0.5 text-[11px] dark:bg-surface-950"
          >{{ shortPath(p) }}</li>
        </ul>
      </details>

      <!-- Recent guard events across workspace -->
      <div v-if="policy.guardSummary.recent.length" class="flex flex-col gap-1.5">
        <div class="text-xs font-medium muted">Recent guard decisions ({{ policy.guardSummary.total }} total)</div>
        <ul class="hairline m-0 list-none divide-y divide-surface-200 overflow-hidden rounded-lg border p-0 dark:divide-surface-800">
          <li v-for="(ev, idx) in policy.guardSummary.recent.slice(0, 6)" :key="`${ev.ts || ''}-${idx}`" class="flex items-start gap-2.5 px-3 py-2 text-xs">
            <Tag :severity="ev.decision === 'deny' ? 'danger' : 'warn'" :value="ev.decision === 'deny' ? 'Denied' : 'Asked'" class="!px-1.5 !py-0 !text-[10px]" />
            <div class="min-w-0 flex-1">
              <div class="flex flex-wrap items-baseline gap-1.5">
                <b v-if="ev.ticket" class="text-color">{{ ev.ticket }}</b>
                <span>{{ ev.reason }}</span>
              </div>
              <code v-if="ev.input || ev.tool" class="mono mt-0.5 block truncate text-[11px] muted">{{ [ev.tool, ev.input].filter(Boolean).join(': ') }}</code>
            </div>
            <span v-if="ev.ts" class="shrink-0 muted tabular">{{ ago(ev.ts) }}</span>
          </li>
        </ul>
      </div>
    </template>
  </section>
</template>
