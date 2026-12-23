<script setup lang="ts">
import { ref, computed, watch, onMounted, onBeforeUnmount, nextTick } from 'vue';
import Button from 'primevue/button';
import Select from 'primevue/select';
import Checkbox from 'primevue/checkbox';
import Message from 'primevue/message';
import Skeleton from 'primevue/skeleton';
import { PhChatCircle, PhArrowSquareOut } from '@phosphor-icons/vue';
import MdBlock from '@/components/MdBlock.vue';
import CommentComposer from '@/components/CommentComposer.vue';
import CommentCard from '@/components/CommentCard.vue';
import DecisionModal from '@/components/DecisionModal.vue';
import EmptyState from '@/components/EmptyState.vue';
import { useTicket } from '@/composables/useTicket';
import { getJson, act } from '@/lib/api';
import { useSessionStore } from '@/stores/session';
import { useUiStore } from '@/stores/ui';
import { when, ago, plural } from '@/lib/format';
import type { Comment, DocView } from '@/types';

const s = useSessionStore();
const ui = useUiStore();
const { ticket: t, route } = useTicket();

const docs = computed(() => t.value?.review?.docs || []);
const doc = computed(() => {
  const d = docs.value;
  return (d.find((x) => x.doc === route.params.doc) || d.find((x) => t.value?.review?.gates?.[x.gate]?.waiting) || d[0])?.doc || null;
});

const data = ref<DocView | null>(null);
const v = ref<number | null>(null); // null = the latest version
const compare = ref(false);
const filter = ref('open');
const composer = ref<{ blockId: string | null } | null>(null); // while a comment is being written
const selected = ref<string | null>(null);
const decision = ref<'approve' | 'changes' | 'stop' | null>(null);
const stale = ref<{ data: DocView; newVersion: boolean } | null>(null); // data that arrived while a comment was being written
let etag: string | null = null; let timer: ReturnType<typeof setTimeout> | undefined; let gen = 0;

async function load() {
  clearTimeout(timer);
  const me = gen;
  if (!doc.value || !t.value) return;
  try {
    const q = new URLSearchParams({ key: t.value.key, doc: doc.value, ...(v.value ? { v: String(v.value) } : {}), ...(compare.value ? { compare: '1' } : {}) });
    const r = await getJson<DocView>(`/api/doc?${q}`, etag);
    if (me !== gen) return;
    if (!r.notModified) {
      etag = r.etag;
      const newVersion = !!data.value && r.json.latest > data.value.latest;
      if (composer.value && data.value) stale.value = { data: r.json, newVersion };
      else { data.value = r.json; if (newVersion) ui.notify(`${r.json.label} v${r.json.latest} arrived`, 'info'); }
    }
  } catch { /* the top bar shows the connection */ }
  if (me === gen) timer = setTimeout(load, 3000);
}
function reset() { gen += 1; data.value = null; etag = null; v.value = null; compare.value = false; composer.value = null; stale.value = null; selected.value = null; load(); }
watch(() => `${t.value?.key}/${doc.value}`, reset);
onMounted(reset);
onBeforeUnmount(() => { gen += 1; clearTimeout(timer); });
const reload = () => { etag = null; load(); };

// ---------- derived ----------
const gateState = computed(() => data.value?.gateState || {});
const gateDocs = computed(() => docs.value.filter((x) => x.gate === data.value?.gate));
const openTotal = computed(() => gateDocs.value.reduce((n, x) => n + (t.value?.review?.open?.[x.doc] || 0), 0));
const atLatest = computed(() => !!data.value && data.value.v === data.value.latest);
const writable = computed(() => s.canWrite && atLatest.value);
const lockReason = computed(() => (!s.canWrite ? 'View-only: open the launch link' : !gateState.value.waiting ? 'The workflow is not waiting on this gate right now' : null));
const stateLine = computed(() => {
  const g = gateState.value; const d = g.decision;
  if (g.waiting) return `Waiting for your review since ${when(g.pendingAt)}. Read it, comment on anything that should change, then approve or request changes.`;
  if (g.decidedSinceWaiting && d) {
    const what = d.decision === 'approve' ? 'Approved' : d.decision === 'changes' ? 'Changes requested' : 'Stopped';
    return `${what} by ${d.by}, ${ago(d.at)} · ${t.value?.control?.run?.status === 'running' ? 'the workflow is continuing' : 'see the Now tab for the run'}`;
  }
  return d ? `Last decision: ${d.decision}, ${when(d.at)} by ${d.by}.` : 'Not waiting for a decision. You can still read and comment; approving needs the gate to be open.';
});
const versionOptions = computed(() => [...(data.value?.versions || [])].reverse().map((x) => ({ value: x.v, label: `v${x.v}${x.v === data.value?.latest ? ' (latest)' : ''} · ${when(x.at)}` })));
const counts = computed(() => (data.value?.comments || []).reduce<Record<string, number>>((c, x) => ({ ...c, [x.status]: (c[x.status] || 0) + 1 }), {}));
const FILTERS = computed(() => [['open', `Open · ${counts.value.open || 0}`], ['all', `All · ${data.value?.comments.length || 0}`], ['addressed', `Addressed · ${counts.value.addressed || 0}`], ['declined', `Declined · ${counts.value.declined || 0}`]]);
const byBlock = computed(() => {
  const m = new Map<string, Comment[]>();
  for (const c of data.value?.comments || []) if (c.at_block) m.set(c.at_block, [...(m.get(c.at_block) || []), c]);
  return m;
});
const hasOpen = (id: string) => !!byBlock.value.get(id)?.some((c) => c.status === 'open');
const list = computed(() => {
  const order = new Map((data.value?.blocks || []).map((b, i) => [b.id, i]));
  return (data.value?.comments || []).filter((c) => filter.value === 'all' || c.status === filter.value)
    .sort((a, b) => (order.get(a.at_block || '') ?? -1) - (order.get(b.at_block || '') ?? -1) || a.at.localeCompare(b.at));
});

// ---------- actions ----------
function onVersion(val: number) { v.value = val === data.value?.latest ? null : val; etag = null; data.value = null; load(); }
function onCompare(on: boolean) { compare.value = on; etag = null; load(); }
const openComposer = (blockId: string | null) => { if (!writable.value) return; composer.value = { blockId }; if (blockId) selected.value = blockId; };
function closeComposer() { composer.value = null; if (stale.value) { data.value = stale.value.data; stale.value = null; } }
function saved() { composer.value = null; stale.value = null; filter.value = filter.value === 'all' ? 'all' : 'open'; reload(); }
async function openDoc() {
  try { const r = await act<{ opened: string }>('/api/open', 'open', { key: t.value?.key, what: 'doc', doc: doc.value }); ui.notify(`Opening ${r.opened} in Cursor`, 'ok'); } catch (e) { ui.fail(e); }
}
async function selectComment(c: Comment) {
  if (!c.at_block) return;
  selected.value = c.at_block;
  await nextTick();
  document.getElementById(`blk-${c.at_block}`)?.scrollIntoView({ block: 'center', behavior: 'smooth' });
}
function focusComment(c?: Comment) {
  if (!c) return;
  if (filter.value !== 'all' && c.status !== filter.value) filter.value = 'all';
  nextTick(() => { const el = document.getElementById(`c-${c.id}`); el?.scrollIntoView({ block: 'nearest', behavior: 'smooth' }); el?.focus({ preventScroll: true }); });
}
function onBlockClick(e: MouseEvent, id: string) { if (!(e.target as HTMLElement).closest('a,button,textarea')) selected.value = id; }
function onKey(e: KeyboardEvent) {
  if (!data.value || e.metaKey || e.ctrlKey || e.altKey || (e.target as HTMLElement).closest?.('input,textarea,select,[role=dialog]')) return;
  if (e.key === 'c' && selected.value) { e.preventDefault(); openComposer(selected.value); }
}
onMounted(() => document.addEventListener('keydown', onKey));
onBeforeUnmount(() => document.removeEventListener('keydown', onKey));
</script>

<template>
  <EmptyState v-if="!docs.length" title="Nothing to review yet" subtitle="The intent appears here once the agent drafts it." />
  <div v-else-if="data && t" class="flex flex-col gap-4">
    <!-- one bar: which document, which version, and the decision -->
    <div class="sheet flex flex-wrap items-center gap-x-4 gap-y-2 px-4 py-3">
      <div class="flex items-center gap-1" role="tablist" aria-label="Documents">
        <router-link
          v-for="x in docs"
          :key="x.doc"
          :to="`/${t.key}/review/${x.doc}`"
          role="tab"
          :aria-selected="x.doc === doc"
          class="flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-sm font-medium no-underline transition-colors"
          :class="x.doc === doc ? 'bg-primary text-primary-contrast' : 'text-color hover:bg-surface-100 dark:hover:bg-surface-800'"
        >
          <span v-if="t.review?.gates?.[x.gate]?.waiting" class="h-1.5 w-1.5 rounded-full" :class="x.doc === doc ? 'bg-primary-contrast' : 'bg-primary'" title="Waiting for your review" />
          {{ x.label }}
          <span v-if="t.review?.open?.[x.doc]" class="rounded-full px-1.5 text-[11px] leading-4" :class="x.doc === doc ? 'bg-primary-contrast text-primary' : 'bg-primary text-primary-contrast'">{{ t.review.open[x.doc] }}</span>
        </router-link>
      </div>
      <div class="flex items-center gap-2">
        <label class="text-xs muted" for="doc-version">Version</label>
        <Select input-id="doc-version" class="w-56" size="small" :model-value="data.v" :options="versionOptions" option-value="value" option-label="label" @update:model-value="onVersion" />
      </div>
      <div v-if="data.v > 1" class="flex items-center gap-2">
        <Checkbox input-id="doc-compare" :model-value="compare" binary @update:model-value="onCompare" />
        <label class="text-sm" for="doc-compare">Changes since v{{ data.v - 1 }}</label>
      </div>
      <span class="flex-1" />
      <Button text severity="secondary" size="small" :disabled="!s.canWrite" title="Opens the latest version of this file in Cursor" @click="openDoc"><PhArrowSquareOut :size="16" /> <span>Cursor</span></Button>
      <Button severity="secondary" outlined size="small" :disabled="!!lockReason || !openTotal" :title="lockReason || (openTotal ? '' : 'Add a comment first')" :label="`Request changes${openTotal ? ` (${openTotal})` : ''}`" @click="decision = 'changes'" />
      <Button size="small" :disabled="!!lockReason" :title="lockReason || ''" :label="`Approve ${gateState.label || ''}`" @click="decision = 'approve'" />
      <Button text severity="danger" size="small" :disabled="!!lockReason" :title="lockReason || ''" label="Stop" @click="decision = 'stop'" />
    </div>
    <p class="m-0 -mt-1 text-sm muted">{{ stateLine }}</p>

    <div class="grid items-start gap-4 lg:grid-cols-[minmax(0,1fr)_23rem]">
      <!-- the document -->
      <article class="sheet px-10 py-7">
        <Message v-if="stale" severity="info" :closable="false" class="mb-4">{{ stale.newVersion ? 'A new version arrived. It shows when you finish this comment.' : 'Updates are waiting until you finish this comment.' }}</Message>
        <Message v-if="!atLatest" severity="warn" :closable="false" class="mb-4">You're reading v{{ data.v }}. Comments go on the latest version (v{{ data.latest }}).</Message>

        <template v-if="data.diff">
          <p class="mb-3 mt-0 text-sm font-semibold">Changes from v{{ data.v - 1 }} to v{{ data.v }}</p>
          <div class="overflow-hidden rounded-lg text-sm">
            <div v-for="(o, n) in data.diff" :key="n" class="dl" :class="o.op">
              <template v-if="o.words"><template v-for="([mark, w], k) in o.words" :key="k"><mark v-if="mark">{{ w }}</mark><template v-else>{{ w }}</template></template></template>
              <template v-else>{{ o.text || ' ' }}</template>
            </div>
          </div>
        </template>
        <template v-else>
          <CommentComposer v-if="composer && composer.blockId === null && doc" :ticket-key="t.key" :doc="doc" @saved="saved" @cancel="closeComposer" />
          <div class="md-doc">
            <template v-for="b in data.blocks" :key="b.id">
              <div
                :id="`blk-${b.id}`"
                class="group relative -mx-3 rounded-lg px-3 transition-colors duration-150"
                :class="[selected === b.id ? 'bg-surface-100 dark:bg-surface-800' : 'hover:bg-surface-50 dark:hover:bg-surface-950', hasOpen(b.id) ? 'border-l-2 border-primary' : '']"
                @click="(e: MouseEvent) => onBlockClick(e, b.id)"
              >
                <button
                  v-if="writable && b.type !== 'rule'"
                  type="button"
                  class="absolute -left-9 top-1 rounded-md bg-surface-0 p-1.5 text-muted-color opacity-0 shadow-sm transition-opacity hover:text-primary focus:opacity-100 group-hover:opacity-100 dark:bg-surface-900"
                  aria-label="Comment on this"
                  title="Comment on this (c)"
                  @click.stop="openComposer(b.id)"
                ><PhChatCircle :size="16" /></button>
                <MdBlock :block="b" />
                <button
                  v-if="byBlock.get(b.id)?.length"
                  type="button"
                  class="absolute -right-2 top-1 flex items-center gap-1 rounded-full px-2 py-0.5 text-xs font-semibold text-white"
                  :class="hasOpen(b.id) ? 'bg-primary' : 'bg-surface-500'"
                  :title="plural(byBlock.get(b.id)?.length || 0, 'comment')"
                  @click.stop="focusComment(byBlock.get(b.id)?.[0])"
                ><PhChatCircle :size="12" weight="fill" />{{ byBlock.get(b.id)?.length }}</button>
              </div>
              <CommentComposer v-if="composer && composer.blockId === b.id && doc" :ticket-key="t.key" :doc="doc" :block-id="b.id" @saved="saved" @cancel="closeComposer" />
            </template>
          </div>
        </template>
      </article>

      <!-- comments -->
      <aside class="sheet sticky top-4 max-h-[calc(100vh-9rem)] overflow-y-auto" aria-label="Comments">
        <header class="hairline sticky top-0 z-10 flex flex-col gap-2 rounded-t-xl border-b bg-surface-0 px-4 py-3 dark:bg-surface-900">
          <div class="flex items-center justify-between">
            <h2 class="m-0 text-sm font-semibold">Comments</h2>
            <Button text severity="secondary" size="small" :disabled="!writable" :title="!s.canWrite ? 'View-only' : !atLatest ? 'Comment on the latest version' : 'A comment about the document as a whole'" label="Add general comment" @click="openComposer(null)" />
          </div>
          <div class="flex flex-wrap gap-1">
            <button v-for="[k, label] in FILTERS" :key="k" type="button" class="rounded-full px-2.5 py-0.5 text-xs transition-colors" :class="filter === k ? 'bg-primary text-primary-contrast' : 'text-muted-color hover:bg-surface-100 dark:hover:bg-surface-800'" :aria-pressed="filter === k" @click="filter = k">{{ label }}</button>
          </div>
        </header>
        <ol v-if="list.length && doc" class="m-0 list-none p-0">
          <CommentCard v-for="c in list" :key="c.id" :c="c" :ticket-key="t.key" :doc="doc" @select="selectComment" @changed="reload" />
        </ol>
        <p v-else class="m-0 px-4 py-6 text-sm muted">{{ filter === 'open' ? (s.canWrite ? 'No open comments. Hover a paragraph and press the bubble on its left to add one.' : 'No open comments.') : 'Nothing here.' }}</p>
      </aside>
    </div>

    <DecisionModal
      :decision="decision"
      :ticket-key="t.key"
      :gate="data.gate"
      :gate-label="gateState.label || 'the gate'"
      :gate-docs="gateDocs"
      :open-count="openTotal"
      @close="decision = null"
      @done="reload"
    />
  </div>
  <Skeleton v-else height="16rem" border-radius="0.75rem" />
</template>
