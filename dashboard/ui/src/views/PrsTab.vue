<script setup lang="ts">
import { computed } from 'vue';
import Tag from 'primevue/tag';
import EmptyState from '@/components/EmptyState.vue';
import DiffInspector from '@/components/DiffInspector.vue';
import { useTicket } from '@/composables/useTicket';
import { prState, byTarget, when, safeUrl, shortPath, tagSev } from '@/lib/format';
import type { Pr } from '@/types';

const { ticket: t } = useTicket();
const repos = computed(() => Object.entries(t.value?.work || {}).map(([repo, w]) => ({ repo, w, prs: [...(w.prs || [])].sort(byTarget) })));
const repoNames = computed(() => repos.value.map((r) => r.repo));
const REVIEW: Record<string, string> = { APPROVED: 'Approved', CHANGES_REQUESTED: 'Changes requested', REVIEW_REQUIRED: 'Review required' };
const reviewText = (p: Pr) => REVIEW[p.reviewDecision || ''] || (p.base === (t.value?.mergeTarget || 'main') && t.value?.requireApproval !== false ? 'Review required' : 'Not required');
</script>

<template>
  <div v-if="t" class="flex flex-col gap-8">
    <EmptyState v-if="!repos.length" title="No work yet" subtitle="The worktree and its pull requests appear once the build starts." />
    <section v-for="r in repos" :key="r.repo" class="flex flex-col gap-3">
      <div class="flex flex-wrap items-baseline gap-x-3">
        <h2 class="m-0 text-base font-semibold">{{ r.repo }}</h2>
        <code class="mono text-xs muted">{{ r.w.branch || '—' }}</code>
        <code v-if="r.w.worktree" class="mono text-xs muted">{{ shortPath(r.w.worktree) }}</code>
      </div>

      <div v-if="r.prs.length" class="grid gap-3 md:grid-cols-3">
        <article v-for="p in r.prs" :key="p.number" class="sheet flex flex-col gap-3 p-4">
          <div class="flex items-center justify-between gap-2">
            <h3 class="m-0 text-sm font-semibold">{{ p.base }}<span v-if="p.base === t.mergeTarget" class="ml-1.5 text-xs font-normal muted">merge target</span></h3>
            <Tag :severity="tagSev(prState(p).sev)" :value="prState(p).text" />
          </div>
          <div class="text-sm">
            <a v-if="safeUrl(p.url)" :href="p.url" target="_blank" rel="noopener noreferrer" class="text-primary no-underline hover:underline">#{{ p.number }}</a>
            <span v-if="p.isDraft" class="muted"> · draft</span>
          </div>
          <dl class="m-0 grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 text-sm">
            <dt class="muted">Checks</dt>
            <dd class="m-0">
              <template v-if="p.checks"><b :class="p.checks.failed ? 'text-danger' : 'text-success'">{{ p.checks.failed ? `${p.checks.failed} failing` : 'all passing' }}</b> · {{ p.checks.passed }} passed<span v-if="p.checks.pending"> · {{ p.checks.pending }} running</span></template>
              <template v-else>—</template>
              <div v-if="p.checks?.failing?.length" class="text-xs muted">{{ p.checks.failing.join(', ') }}</div>
            </dd>
            <dt class="muted">Review</dt><dd class="m-0">{{ reviewText(p) }}</dd>
            <dt class="muted">Merge</dt>
            <dd class="m-0"><b v-if="p.mergeable === 'CONFLICTING'" class="text-danger">Conflicts with base</b><template v-else-if="p.mergeable === 'MERGEABLE'">Clean</template><template v-else>{{ (p.mergeable || '—').toLowerCase() }}</template></dd>
            <dt class="muted">Threads</dt>
            <dd class="m-0"><b v-if="p.openThreads" class="text-warning">{{ p.openThreads }} open</b><template v-else-if="p.openThreads === 0">none open</template><template v-else>—</template></dd>
          </dl>
        </article>
      </div>
      <p v-else class="m-0 text-sm muted">No pull requests yet. They open after the automated review.</p>

      <details v-if="r.w.git" class="text-sm" :open="r.w.git.commits.length > 0 && r.w.git.commits.length <= 8">
        <summary class="cursor-pointer text-sm font-semibold">Commits on the branch · {{ r.w.git.commits.length }}</summary>
        <ol v-if="r.w.git.commits.length" class="sheet m-0 mt-2 list-none divide-y divide-surface-200 p-0 dark:divide-surface-800">
          <li v-for="c in r.w.git.commits" :key="c.sha" class="flex items-baseline gap-3 px-4 py-2">
            <code class="mono text-xs text-primary">{{ c.sha }}</code>
            <span class="min-w-0 flex-1 truncate">{{ c.subject }}</span>
            <span class="shrink-0 text-xs muted">{{ when(c.at) }}</span>
          </li>
        </ol>
        <p v-else class="m-0 mt-2 muted">No commits yet.</p>
        <template v-if="r.w.git.uncommitted?.length">
          <h4 class="mb-1 mt-4 text-sm font-semibold">Uncommitted in the worktree · {{ r.w.git.uncommitted.length }}</h4>
          <ul class="sheet m-0 list-none divide-y divide-surface-200 p-0 dark:divide-surface-800">
            <li v-for="f in r.w.git.uncommitted.slice(0, 40)" :key="f.file" class="flex gap-3 px-4 py-1.5">
              <code class="mono w-6 text-xs muted">{{ f.code || '?' }}</code><code class="mono text-xs">{{ f.file }}</code>
            </li>
          </ul>
        </template>
      </details>
      <p v-if="Object.keys(r.w.rounds || {}).length" class="m-0 text-xs muted">Rounds so far: {{ Object.entries(r.w.rounds || {}).map(([k, v]) => `${k} ${v}`).join(' · ') }}</p>
    </section>

    <!-- Interactive Git/PR Code Diff Inspector -->
    <DiffInspector v-if="repoNames.length" :ticket-key="t.key" :repos="repoNames" />
  </div>
</template>
