<script setup lang="ts">
import { ref, computed, watch, onMounted, onBeforeUnmount } from 'vue';
import { useRoute, useRouter } from 'vue-router';
import Button from 'primevue/button';
import Checkbox from 'primevue/checkbox';
import Message from 'primevue/message';
import Skeleton from 'primevue/skeleton';
import IconField from 'primevue/iconfield';
import InputIcon from 'primevue/inputicon';
import InputText from 'primevue/inputtext';
import { PhMagnifyingGlass } from '@phosphor-icons/vue';
import MarkdownView from '@/components/MarkdownView.vue';
import EmptyState from '@/components/EmptyState.vue';
import { fetchJson, act } from '@/lib/api';
import { useSessionStore } from '@/stores/session';
import { useUiStore } from '@/stores/ui';
import { useTerminalStore } from '@/stores/terminals';
import { ago, plural, shortPath } from '@/lib/format';
import type { ChatGroup, ChatItem, ChatMessage } from '@/types';

interface Chat { item: ChatItem; messages: ChatMessage[]; truncated?: boolean }
type Row = { m: ChatMessage; steps?: undefined } | { steps: ChatMessage[]; m?: undefined };

const route = useRoute();
const router = useRouter();
const s = useSessionStore();
const ui = useUiStore();
const terminal = useTerminalStore();

const groups = ref<ChatGroup[] | null>(null);
const loadError = ref('');
const search = ref('');
const agentRuns = ref(false);
const collapsed = ref<Record<string, boolean>>({});
const chat = ref<Chat | null>(null);
const chatLoading = ref(false);
const openSteps = ref<Record<number, boolean>>({});

async function loadList() {
  try { groups.value = (await fetchJson<{ groups: ChatGroup[] }>('/api/chats')).groups; loadError.value = ''; } catch (e) { loadError.value = e instanceof Error ? e.message : 'Could not read the chats'; }
}
onMounted(loadList);

const filtered = computed(() => (groups.value || []).map((g) => ({
  ...g,
  items: g.items.filter((c) => (agentRuns.value || !c.agentRun) && (!search.value || `${c.title} ${c.preview || ''} ${c.cwd || ''}`.toLowerCase().includes(search.value.toLowerCase()))),
})).filter((g) => g.items.length || g.error));

const selId = computed(() => (route.params.id ? String(route.params.id) : null));
const selSource = computed(() => (route.params.source ? String(route.params.source) : null));

async function loadChat() {
  chat.value = null; openSteps.value = {};
  if (!selId.value || !selSource.value) return;
  chatLoading.value = true;
  try { chat.value = await fetchJson<Chat>(`/api/chat?${new URLSearchParams({ source: selSource.value, id: selId.value })}`); } catch (e) { ui.fail(e); }
  chatLoading.value = false;
}
watch([selSource, selId], loadChat);
onBeforeUnmount(() => { chat.value = null; });
onMounted(loadChat);

const pick = (c: ChatItem) => router.push(`/chats/${c.source}/${encodeURIComponent(c.id)}`);

// consecutive tool calls collapse into one "N steps" row
const rows = computed<Row[]>(() => {
  const out: Row[] = [];
  for (const m of chat.value?.messages || []) {
    if (m.role === 'tool') {
      const last = out[out.length - 1];
      if (last?.steps) last.steps.push(m); else out.push({ steps: [m] });
    } else out.push({ m });
  }
  return out;
});

async function cont() {
  const c = chat.value?.item;
  if (!c) return;
  try {
    if (c.continue) terminal.open({ cwd: c.continue.cwd, cmd: c.continue.cmd, title: c.title.slice(0, 24) });
    else { await act('/api/open', 'open', { what: 'chat', source: c.source, id: c.id }); ui.notify('Opening in Cursor', 'ok'); }
  } catch (e) { ui.fail(e); }
}
</script>

<template>
  <div class="mx-auto max-w-7xl px-8 py-7">
    <EmptyState v-if="!s.canWrite" title="Chats are private" subtitle="Open slipway-ui from the launch link to read your agent chats." />
    <div v-else class="grid min-h-[32rem] gap-4 lg:grid-cols-[20rem_minmax(0,1fr)]">
      <!-- list -->
      <section class="sheet flex max-h-[calc(100vh-8rem)] flex-col overflow-hidden" aria-label="Chats">
        <div class="hairline flex flex-col gap-2 border-b p-3">
          <IconField>
            <InputIcon><PhMagnifyingGlass :size="14" /></InputIcon>
            <InputText v-model="search" size="small" class="w-full" placeholder="Search chats" aria-label="Search chats" />
          </IconField>
          <div class="flex items-center justify-between">
            <div class="flex items-center gap-2">
              <Checkbox v-model="agentRuns" input-id="agent-runs" binary />
              <label for="agent-runs" class="text-sm">Agent runs</label>
            </div>
            <Button text severity="secondary" size="small" label="Refresh" @click="loadList" />
          </div>
        </div>
        <div class="flex-1 overflow-y-auto">
          <Message v-if="loadError" severity="error" :closable="false" class="m-3">{{ loadError }}</Message>
          <div v-if="!groups && !loadError" class="flex flex-col gap-2 p-3"><Skeleton v-for="n in 5" :key="n" height="3rem" /></div>
          <p v-else-if="groups && !filtered.length" class="m-0 p-4 text-sm muted">No chats match.</p>
          <div v-for="g in filtered" :key="g.source">
            <button type="button" class="hairline flex w-full items-center justify-between border-b bg-surface-50 px-3 py-1.5 text-xs font-semibold uppercase tracking-wide muted dark:bg-surface-950" :aria-expanded="!collapsed[g.source]" @click="collapsed[g.source] = !collapsed[g.source]">
              <span>{{ g.name }}</span><span>{{ g.items.length }}</span>
            </button>
            <p v-if="g.error" class="m-0 px-3 py-2 text-xs text-danger">{{ g.error }}</p>
            <ul v-show="!collapsed[g.source]" class="m-0 list-none p-0">
              <li v-for="c in g.items" :key="c.id">
                <button type="button" class="row-hover hairline flex w-full flex-col items-start gap-0.5 border-b px-3 py-2.5 text-left" :class="selId === c.id && selSource === c.source ? 'bg-surface-100 dark:bg-surface-800' : ''" :aria-current="selId === c.id && selSource === c.source ? 'true' : undefined" @click="pick(c)">
                  <span class="line-clamp-2 text-sm font-medium">{{ c.title }}</span>
                  <span class="text-xs muted">{{ ago(c.updatedAt) }} · {{ plural(c.messages, 'message') }}<template v-if="c.cwd"> · {{ shortPath(c.cwd) }}</template></span>
                </button>
              </li>
            </ul>
          </div>
        </div>
      </section>

      <!-- conversation -->
      <section class="sheet flex max-h-[calc(100vh-8rem)] flex-col overflow-hidden" aria-label="Conversation">
        <div v-if="!selId" class="flex flex-1 items-center justify-center p-6"><p class="m-0 text-sm muted">Pick a chat. Read it here, then continue it in the terminal.</p></div>
        <div v-else-if="chatLoading" class="flex flex-col gap-3 p-6"><Skeleton v-for="n in 4" :key="n" height="4rem" /></div>
        <template v-else-if="chat">
          <header class="hairline flex items-center gap-3 border-b px-5 py-3">
            <div class="min-w-0 flex-1">
              <h2 class="m-0 truncate text-base font-semibold">{{ chat.item.title }}</h2>
              <p class="m-0 truncate text-xs muted">{{ chat.item.source }} · {{ ago(chat.item.updatedAt) }}<template v-if="chat.item.cwd"> · {{ shortPath(chat.item.cwd) }}</template></p>
            </div>
            <Button :label="chat.item.continue ? 'Continue in terminal' : 'Open in Cursor'" @click="cont" />
          </header>
          <div class="flex flex-1 flex-col gap-4 overflow-y-auto px-5 py-4">
            <Message v-if="chat.truncated" severity="info" :closable="false">Only the most recent part of this chat is shown.</Message>
            <template v-for="(r, i) in rows" :key="i">
              <div v-if="r.m" class="flex flex-col gap-1" :class="r.m.role === 'you' ? 'items-end' : 'items-start'">
                <span class="text-xs muted">{{ r.m.role === 'you' ? 'You' : 'Agent' }} · {{ ago(r.m.at) }}</span>
                <div class="max-w-[85%] rounded-2xl px-4 py-2.5 text-sm" :class="r.m.role === 'you' ? 'bg-primary text-primary-contrast' : 'bg-surface-50 dark:bg-surface-950'">
                  <MarkdownView v-if="r.m.role !== 'you'" :text="r.m.text" />
                  <p v-else class="m-0 whitespace-pre-wrap">{{ r.m.text }}</p>
                </div>
              </div>
              <div v-else class="text-xs">
                <button type="button" class="muted underline" :aria-expanded="!!openSteps[i]" @click="openSteps[i] = !openSteps[i]">{{ openSteps[i] ? 'Hide' : 'Show' }} {{ plural(r.steps.length, 'step') }}</button>
                <ul v-if="openSteps[i]" class="m-0 mt-2 list-none p-0">
                  <li v-for="(st, k) in r.steps" :key="k" class="mb-1.5">
                    <span class="mono font-semibold" :class="st.err ? 'text-danger' : ''">{{ st.verb }}</span> <span class="muted">{{ st.text }}</span>
                    <pre v-if="st.detail" class="box m-0 mt-1 max-h-40 overflow-auto p-2 text-[11px]">{{ st.detail }}</pre>
                  </li>
                </ul>
              </div>
            </template>
          </div>
        </template>
      </section>
    </div>
  </div>
</template>
