<script setup lang="ts">
import { ref, computed, watch } from 'vue';
import Dialog from 'primevue/dialog';
import Button from 'primevue/button';
import Textarea from 'primevue/textarea';
import Message from 'primevue/message';
import { act, fetchJson } from '@/lib/api';
import { useSessionStore } from '@/stores/session';
import { useUiStore } from '@/stores/ui';
import { plural, trackerName } from '@/lib/format';
import type { ReviewDoc } from '@/types';

// The gate decision: approve exactly the versions shown here, ask the agent to revise against your open
// comments, or stop the ticket. The workflow continues by itself right after.
type Decision = 'approve' | 'changes' | 'stop';
const props = withDefaults(defineProps<{ decision: Decision | null; ticketKey: string; gate: string; gateLabel: string; gateDocs?: ReviewDoc[]; openCount?: number }>(), { gateDocs: () => [], openCount: 0 });
const emit = defineEmits<{ close: []; done: [] }>();
const s = useSessionStore();
const ui = useUiStore();

const note = ref('');
const latest = ref<Record<string, number>>({});
const busy = ref(false);
const loadError = ref('');

watch(() => props.decision, async (d) => {
  if (!d) return;
  note.value = ''; loadError.value = ''; latest.value = {};
  try {
    const entries = await Promise.all(props.gateDocs.map(async (x) => [x.doc, (await fetchJson<{ latest: number }>(`/api/doc?${new URLSearchParams({ key: props.ticketKey, doc: x.doc })}`)).latest] as const));
    latest.value = Object.fromEntries(entries);
  } catch { loadError.value = 'Couldn\'t read the documents; close this and try again.'; }
});

const META = computed(() => ({
  approve: { title: `Approve ${props.gateLabel}?`, ok: 'Approve', danger: false },
  changes: { title: `Send ${plural(props.openCount, 'comment')} to the agent?`, ok: 'Request changes', danger: false },
  stop: { title: 'Stop this ticket?', ok: 'Stop ticket', danger: true },
}[props.decision || 'approve']));

async function confirm() {
  busy.value = true;
  try {
    const r = await act<{ continued?: { prompt?: string; error?: string } }>('/api/gate', 'gate', { key: props.ticketKey, gate: props.gate, decision: props.decision, seen: latest.value, note: note.value });
    const said = { approve: `${props.gateLabel} approved`, changes: 'Changes requested', stop: 'Ticket stopped at this gate' }[props.decision!];
    ui.notify(`${said}. ${r.continued?.prompt ? 'The workflow continues by itself.' : r.continued?.error ? `It couldn't continue: ${r.continued.error}` : ''}`, 'ok');
    emit('done'); emit('close'); s.refreshNow();
  } catch (e) { ui.fail(e); } finally { busy.value = false; }
}
</script>

<template>
  <Dialog :visible="!!decision" modal :header="META.title" class="w-[34rem] max-w-[95vw]" @update:visible="(v: boolean) => { if (!v) emit('close'); }">
    <div class="flex flex-col gap-3 text-sm">
      <Message v-if="loadError" severity="error" :closable="false">{{ loadError }}</Message>
      <template v-if="decision === 'approve'">
        <p class="m-0">You approve exactly these versions. If any of them changes afterwards, the workflow asks you again.</p>
        <ul class="m-0 pl-5"><li v-for="x in gateDocs" :key="x.doc"><b>{{ x.label }}</b> v{{ latest[x.doc] ?? '…' }}</li></ul>
        <Message v-if="openCount" severity="warn" :closable="false">{{ plural(openCount, 'comment is', 'comments are') }} still open. They are not sent when you approve; request changes instead if they matter.</Message>
      </template>
      <p v-else-if="decision === 'changes'" class="m-0">The agent revises the documents against your open comments, replies to each one, and asks you again with a new version. The workflow continues by itself as soon as you confirm.</p>
      <p v-else-if="decision === 'stop'" class="m-0">The workflow records the ticket as stopped at this gate. Nothing is written to {{ trackerName() }} or the repo.</p>
      <label class="font-medium" for="decision-note">{{ decision === 'changes' ? 'Note for the agent (optional; all open comments are sent)' : 'Note for the audit trail (optional)' }}</label>
      <Textarea id="decision-note" v-model="note" rows="3" :maxlength="2000" auto-resize />
    </div>
    <template #footer>
      <Button severity="secondary" outlined :disabled="busy" label="Cancel" @click="emit('close')" />
      <Button :severity="META.danger ? 'danger' : undefined" :loading="busy" :disabled="!!loadError || (gateDocs.length > 0 && Object.keys(latest).length === 0)" :label="META.ok" @click="confirm" />
    </template>
  </Dialog>
</template>
