<script setup lang="ts">
import { ref, computed, watch } from 'vue';
import { useRouter } from 'vue-router';
import Dialog from 'primevue/dialog';
import Button from 'primevue/button';
import InputText from 'primevue/inputtext';
import Tag from 'primevue/tag';
import ProgressSpinner from 'primevue/progressspinner';
import { useSessionStore } from '@/stores/session';
import { useUiStore } from '@/stores/ui';
import { act } from '@/lib/api';
import { conf, keyOk, trackerName } from '@/lib/format';

interface Mine { key: string; type: string; status: string; summary: string }
const router = useRouter();
const s = useSessionStore();
const ui = useUiStore();
const key = ref('');
const mine = ref<Mine[] | null>(null); // null = loading
const error = ref('');
const starting = ref(false);
const known = computed(() => new Set((s.data?.tickets || []).map((t) => t.key)));
const RT_NAMES: Record<string, string> = { ollama: 'Ollama', claude: 'Claude', cursor: 'Cursor', codex: 'Codex', gemini: 'Gemini' };
const rtLabel = computed(() => (s.session.runtime ? (RT_NAMES[s.session.runtime.default] || s.session.runtime.default) : ''));
const example = computed(() => `${conf.tracker.project}-${conf.tracker.type === 'github' ? '42' : '1234'}`);

async function load(refresh = false) {
  mine.value = null; error.value = '';
  try { mine.value = (await act<{ tickets: Mine[] }>('/api/my-tickets', 'tickets', { refresh })).tickets; } catch (e) { error.value = e instanceof Error ? e.message : String(e); mine.value = []; }
}
watch(() => ui.newTicket, (isOpen) => {
  if (!isOpen) return;
  key.value = '';
  if (s.canWrite) load();
});

async function go() {
  const k = key.value.trim().toUpperCase();
  if (!keyOk(k)) { ui.notify(`A ${conf.tracker.project} key, like ${example.value}`, 'info'); return; }
  starting.value = true;
  try { await s.runOp(k, 'start'); ui.newTicket = false; router.push(`/${k}`); } catch (e) { ui.fail(e); } finally { starting.value = false; }
}
</script>

<template>
  <Dialog :visible="ui.newTicket" modal header="Start a ticket" class="w-[36rem] max-w-[95vw]" @update:visible="(v: boolean) => { if (!v) ui.newTicket = false; }">
    <div class="flex flex-col gap-4">
      <p class="m-0 text-sm muted">
        Slipway reads the ticket, its comments, links and the code it touches, then drafts the intent and asks you to review it here. Nothing is written to {{ trackerName() }} or GitHub before your approvals.
        <span v-if="rtLabel">It runs on <b class="text-color">{{ rtLabel }}</b>; change that for every ticket in the sidebar, or per ticket once it exists.</span>
      </p>
      <div class="flex flex-col gap-1.5">
        <label class="text-sm font-medium" for="new-ticket-key">Ticket key</label>
        <InputText id="new-ticket-key" v-model="key" :placeholder="example" autofocus @keydown.enter="go" />
      </div>
      <div>
        <div class="mb-1.5 flex items-baseline justify-between">
          <h3 class="m-0 text-sm font-semibold">Your open tickets</h3>
          <button v-if="mine" type="button" class="text-xs text-primary underline" @click="load(true)">Refresh</button>
        </div>
        <p v-if="!s.canWrite" class="m-0 text-sm muted">Open the launch link to see your tickets.</p>
        <div v-else-if="mine === null" class="flex items-center gap-2 py-3 text-sm muted"><ProgressSpinner class="!h-4 !w-4" stroke-width="6" /> Reading your open tickets from {{ trackerName() }}…</div>
        <p v-else-if="error" class="m-0 text-sm text-danger">{{ error }}</p>
        <p v-else-if="!mine.length" class="m-0 text-sm muted">No open {{ conf.tracker.project }} tickets assigned to you.</p>
        <ul v-else class="hairline m-0 max-h-64 list-none divide-y divide-surface-200 overflow-y-auto rounded-lg border p-0 dark:divide-surface-800">
          <li v-for="x in mine" :key="x.key">
            <button
              type="button"
              class="row-hover flex w-full items-center gap-2 px-3 py-2 text-left"
              :class="key === x.key ? 'bg-surface-100 dark:bg-surface-800' : ''"
              @click="key = x.key"
            >
              <b class="shrink-0 text-sm">{{ x.key }}</b>
              <Tag severity="secondary" :value="x.type" />
              <span class="min-w-0 flex-1 truncate text-sm">{{ x.summary }}</span>
              <span class="shrink-0 text-xs muted">{{ x.status }}</span>
              <Tag v-if="known.has(x.key)" severity="success" value="in Slipway" />
            </button>
          </li>
        </ul>
      </div>
    </div>
    <template #footer>
      <Button severity="secondary" outlined :disabled="starting" label="Cancel" @click="ui.newTicket = false" />
      <Button :loading="starting" :disabled="!s.canWrite" label="Start" @click="go" />
    </template>
  </Dialog>
</template>
