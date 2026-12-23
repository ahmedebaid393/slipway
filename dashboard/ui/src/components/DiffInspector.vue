<script setup lang="ts">
import { computed, ref, watch } from 'vue';
import Button from 'primevue/button';
import Tag from 'primevue/tag';
import Message from 'primevue/message';
import Skeleton from 'primevue/skeleton';
import InputText from 'primevue/inputtext';
import IconField from 'primevue/iconfield';
import InputIcon from 'primevue/inputicon';
import { PhArrowsClockwise, PhFileCode, PhGitBranch, PhGitDiff, PhMagnifyingGlass, PhSparkle } from '@phosphor-icons/vue';
import { fetchDiff } from '@/lib/api';
import { plural, tagSev, type Sev } from '@/lib/format';
import type { DiffFile, DiffResponse } from '@/types';

const props = defineProps<{
  ticketKey: string;
  repos: string[];
}>();

const selectedRepo = ref<string>(props.repos[0] || '');
const mode = ref<'branch' | 'uncommitted'>('branch');
const diff = ref<DiffResponse | null>(null);
const loading = ref(false);
const explaining = ref(false);
const error = ref('');
const selectedPath = ref<string | null>(null);
const fileFilter = ref('');

watch(() => props.repos, (list) => {
  if (!list.length) { selectedRepo.value = ''; return; }
  if (!list.includes(selectedRepo.value)) selectedRepo.value = list[0];
}, { immediate: true });

async function load(explain = false) {
  if (!selectedRepo.value) { diff.value = null; return; }
  if (explain) explaining.value = true;
  else loading.value = true;
  error.value = '';
  try {
    const res = await fetchDiff(props.ticketKey, selectedRepo.value, mode.value, explain);
    diff.value = res;
    if (!selectedPath.value || !res.files.some((f) => f.path === selectedPath.value)) {
      selectedPath.value = res.files[0]?.path || null;
    }
  } catch (e) {
    error.value = e instanceof Error ? e.message : 'Could not load git diff';
    diff.value = null;
  } finally {
    loading.value = false;
    explaining.value = false;
  }
}

watch([() => props.ticketKey, selectedRepo, mode], () => {
  selectedPath.value = null;
  fileFilter.value = '';
  load(false);
}, { immediate: true });

const filteredFiles = computed<DiffFile[]>(() => {
  const files = diff.value?.files || [];
  const q = fileFilter.value.trim().toLowerCase();
  if (!q) return files;
  return files.filter((f) => f.path.toLowerCase().includes(q) || (f.oldPath || '').toLowerCase().includes(q));
});

const activeFile = computed<DiffFile | null>(() => {
  const files = diff.value?.files || [];
  return files.find((f) => f.path === selectedPath.value) || filteredFiles.value[0] || null;
});

const RISK_SEV: Record<string, Sev> = {
  Automated: 'success',
  Attested: 'warn',
  Reviewed: 'danger',
};
const riskSeverity = computed(() => tagSev(RISK_SEV[diff.value?.riskTier || ''] || 'secondary'));

const STATUS_BADGE: Record<string, { code: string; cls: string }> = {
  added: { code: 'A', cls: 'bg-emerald-500/15 text-emerald-600 dark:text-emerald-400' },
  untracked: { code: 'U', cls: 'bg-emerald-500/15 text-emerald-600 dark:text-emerald-400' },
  modified: { code: 'M', cls: 'bg-amber-500/15 text-amber-600 dark:text-amber-400' },
  deleted: { code: 'D', cls: 'bg-rose-500/15 text-rose-600 dark:text-rose-400' },
  renamed: { code: 'R', cls: 'bg-sky-500/15 text-sky-600 dark:text-sky-400' },
  copied: { code: 'C', cls: 'bg-sky-500/15 text-sky-600 dark:text-sky-400' },
};
const statusBadge = (st: string) => STATUS_BADGE[st.toLowerCase()] || { code: st.slice(0, 1).toUpperCase() || 'M', cls: 'bg-surface-200 text-muted-color dark:bg-surface-700' };

const splitPath = (p: string) => {
  const idx = p.lastIndexOf('/');
  return idx < 0 ? { dir: '', name: p } : { dir: p.slice(0, idx + 1), name: p.slice(idx + 1) };
};
</script>

<template>
  <section v-if="repos.length" class="sheet flex flex-col overflow-hidden" aria-label="Git diff inspector">
    <!-- Toolbar -->
    <header class="hairline flex flex-wrap items-center gap-3 border-b bg-surface-50/70 px-4 py-3 dark:bg-surface-950/60">
      <div class="flex items-center gap-2">
        <PhGitDiff :size="18" class="text-primary" />
        <h3 class="m-0 text-sm font-semibold">Code Diff Inspector</h3>
      </div>

      <!-- Repo selector -->
      <div v-if="repos.length > 1" class="flex items-center gap-1" role="group" aria-label="Repository">
        <button
          v-for="r in repos"
          :key="r"
          type="button"
          class="chip"
          :class="selectedRepo === r ? 'border-primary bg-primary text-primary-contrast' : 'border-surface-300 text-color hover:bg-surface-100 dark:border-surface-700 dark:hover:bg-surface-800'"
          :aria-pressed="selectedRepo === r"
          @click="selectedRepo = r"
        >{{ r }}</button>
      </div>
      <code v-else class="mono text-xs muted">{{ selectedRepo }}</code>

      <!-- Branch vs Uncommitted toggle -->
      <div class="grid grid-cols-2 gap-0.5 rounded-lg bg-surface-200/80 p-0.5 dark:bg-surface-800" role="group" aria-label="Diff mode">
        <button
          type="button"
          class="rounded-md px-2.5 py-1 text-xs font-medium transition-colors"
          :class="mode === 'branch' ? 'bg-surface-0 text-color shadow-sm dark:bg-surface-900' : 'muted hover:text-color'"
          :aria-pressed="mode === 'branch'"
          @click="mode = 'branch'"
        >Branch</button>
        <button
          type="button"
          class="rounded-md px-2.5 py-1 text-xs font-medium transition-colors"
          :class="mode === 'uncommitted' ? 'bg-surface-0 text-color shadow-sm dark:bg-surface-900' : 'muted hover:text-color'"
          :aria-pressed="mode === 'uncommitted'"
          @click="mode = 'uncommitted'"
        >Uncommitted</button>
      </div>

      <!-- Risk tier badge -->
      <Tag v-if="diff?.riskTier" :severity="riskSeverity" :value="`Risk: ${diff.riskTier}`" />

      <span class="flex-1" />

      <!-- Diff stats -->
      <div v-if="diff && !error" class="flex items-center gap-2.5 text-xs tabular">
        <span v-if="diff.branch" class="hidden items-center gap-1 muted sm:inline-flex">
          <PhGitBranch :size="13" />
          <code class="mono">{{ diff.base ? `${diff.base}…` : '' }}{{ diff.branch }}</code>
        </span>
        <span class="muted">{{ plural(diff.stats.files, 'file') }}</span>
        <span class="font-semibold text-emerald-600 dark:text-emerald-400">+{{ diff.stats.additions }}</span>
        <span class="font-semibold text-rose-600 dark:text-rose-400">-{{ diff.stats.deletions }}</span>
      </div>

      <Button
        v-if="diff && diff.files.length && !diff.riskSummary"
        text
        severity="secondary"
        size="small"
        :loading="explaining"
        title="Generate structured risk summary for this diff"
        @click="load(true)"
      >
        <PhSparkle :size="14" />
        <span>Explain risk</span>
      </Button>
      <Button text severity="secondary" size="small" :loading="loading" title="Refresh diff" @click="load(false)">
        <PhArrowsClockwise :size="14" />
      </Button>
    </header>

    <!-- Risk summary / truncation banners -->
    <div v-if="diff?.riskSummary || diff?.truncated || diff?.error" class="hairline flex flex-col gap-2 border-b px-4 py-2.5">
      <Message v-if="diff?.riskSummary" :severity="diff.riskTier === 'Reviewed' ? 'warn' : 'info'" :closable="false" class="m-0">
        <b>{{ diff.riskTier || 'Risk' }} summary:</b> {{ diff.riskSummary }}
      </Message>
      <Message v-if="diff?.truncated" severity="warn" :closable="false" class="m-0">
        Diff output was truncated for display performance. Inspect the full diff in the worktree terminal if needed.
      </Message>
      <Message v-if="diff?.error" severity="error" :closable="false" class="m-0">
        {{ diff.error }}
      </Message>
    </div>

    <!-- Body -->
    <div v-if="loading && !diff" class="flex flex-col gap-3 p-4">
      <Skeleton height="2rem" />
      <Skeleton height="12rem" />
    </div>

    <div v-else-if="error" class="p-4 text-sm text-danger">{{ error }}</div>

    <div v-else-if="!diff || !diff.files.length" class="flex flex-col items-center justify-center gap-1 px-6 py-10 text-center">
      <PhFileCode :size="24" class="muted" />
      <div class="text-sm font-medium">{{ mode === 'branch' ? 'No branch changes yet' : 'Working tree is clean' }}</div>
      <p class="m-0 text-xs muted">{{ mode === 'branch' ? 'Commits compared against the merge base appear here.' : 'Unstaged and staged edits in the worktree appear here.' }}</p>
    </div>

    <div v-else class="grid min-h-[24rem] lg:grid-cols-[17.5rem_minmax(0,1fr)]">
      <!-- File sidebar -->
      <aside class="hairline flex max-h-[38rem] flex-col border-b lg:border-b-0 lg:border-r" aria-label="Changed files">
        <div v-if="diff.files.length > 5" class="hairline border-b p-2">
          <IconField>
            <InputIcon><PhMagnifyingGlass :size="13" /></InputIcon>
            <InputText v-model="fileFilter" size="small" class="w-full" placeholder="Filter files" aria-label="Filter changed files" />
          </IconField>
        </div>
        <ul class="m-0 flex-1 list-none divide-y divide-surface-200 overflow-y-auto p-0 dark:divide-surface-800">
          <li v-for="f in filteredFiles" :key="f.path">
            <button
              type="button"
              class="row-hover flex w-full items-start gap-2 px-3 py-2 text-left text-xs"
              :class="activeFile?.path === f.path ? 'bg-surface-100 dark:bg-surface-800' : ''"
              :aria-current="activeFile?.path === f.path ? 'true' : undefined"
              @click="selectedPath = f.path"
            >
              <span class="mt-0.5 flex h-4 w-4 shrink-0 items-center justify-center rounded font-mono text-[10px] font-bold" :class="statusBadge(f.status).cls">
                {{ statusBadge(f.status).code }}
              </span>
              <span class="min-w-0 flex-1">
                <span class="block truncate font-medium text-color" :title="f.path">{{ splitPath(f.path).name }}</span>
                <span v-if="splitPath(f.path).dir" class="block truncate text-[11px] muted">{{ splitPath(f.path).dir }}</span>
              </span>
              <span class="shrink-0 tabular">
                <template v-if="f.binary"><span class="muted">bin</span></template>
                <template v-else>
                  <span v-if="f.additions" class="text-emerald-600 dark:text-emerald-400">+{{ f.additions }}</span>
                  <span v-if="f.deletions" class="ml-1 text-rose-600 dark:text-rose-400">-{{ f.deletions }}</span>
                </template>
              </span>
            </button>
          </li>
        </ul>
      </aside>

      <!-- Active file unified diff hunks -->
      <div v-if="activeFile" class="flex max-h-[38rem] min-w-0 flex-col overflow-hidden">
        <div class="hairline flex flex-wrap items-center gap-2 border-b bg-surface-50 px-4 py-2 text-xs dark:bg-surface-950">
          <code class="mono min-w-0 flex-1 truncate font-medium text-color" :title="activeFile.path">
            <template v-if="activeFile.oldPath && activeFile.oldPath !== activeFile.path">{{ activeFile.oldPath }} → </template>{{ activeFile.path }}
          </code>
          <Tag v-if="activeFile.language" severity="secondary" :value="activeFile.language" class="!px-1.5 !py-0 !text-[10px]" />
          <Tag v-if="activeFile.binary" severity="secondary" value="Binary" class="!px-1.5 !py-0 !text-[10px]" />
          <span v-else class="flex items-center gap-1.5 tabular">
            <span class="font-medium text-emerald-600 dark:text-emerald-400">+{{ activeFile.additions }}</span>
            <span class="font-medium text-rose-600 dark:text-rose-400">-{{ activeFile.deletions }}</span>
          </span>
        </div>

        <div v-if="activeFile.binary" class="flex flex-1 items-center justify-center p-8 text-sm muted">
          Binary file changed — inline diff preview unavailable.
        </div>

        <div v-else-if="!activeFile.hunks.length" class="flex flex-1 items-center justify-center p-8 text-sm muted">
          No textual hunk changes (file mode or metadata only).
        </div>

        <div v-else class="flex-1 overflow-auto bg-surface-0 dark:bg-surface-900">
          <div v-for="(hunk, hi) in activeFile.hunks" :key="`${activeFile.path}-${hi}`">
            <div class="hairline mono border-y bg-cyan-500/8 px-3 py-1 text-[11px] text-primary first:border-t-0 dark:bg-cyan-400/10">
              {{ hunk.header }}
            </div>
            <table class="mono w-full border-collapse text-xs leading-5">
              <tbody>
                <tr
                  v-for="(line, li) in hunk.lines"
                  :key="li"
                  :class="line.type === 'add'
                    ? 'bg-emerald-500/10 dark:bg-emerald-500/15'
                    : line.type === 'del'
                      ? 'bg-rose-500/10 dark:bg-rose-500/15'
                      : ''"
                >
                  <td class="w-10 select-none border-r border-surface-200/70 px-2 text-right text-[11px] muted tabular dark:border-surface-800">
                    {{ line.oldLine ?? '' }}
                  </td>
                  <td class="w-10 select-none border-r border-surface-200/70 px-2 text-right text-[11px] muted tabular dark:border-surface-800">
                    {{ line.newLine ?? '' }}
                  </td>
                  <td
                    class="w-5 select-none pl-2 text-center font-semibold"
                    :class="line.type === 'add' ? 'text-emerald-600 dark:text-emerald-400' : line.type === 'del' ? 'text-rose-600 dark:text-rose-400' : 'muted'"
                  >
                    {{ line.type === 'add' ? '+' : line.type === 'del' ? '-' : ' ' }}
                  </td>
                  <td class="whitespace-pre pr-4 text-color">{{ line.text }}</td>
                </tr>
              </tbody>
            </table>
          </div>
        </div>
      </div>
    </div>
  </section>
</template>
