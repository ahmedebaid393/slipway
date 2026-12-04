<script lang="ts">
import { reactive } from 'vue';

// A question or permission request from a running agent, answered right here. Drafts live outside the component
// instance so they survive switching between tabs.
interface Draft { sel: string | string[]; other: string }
const drafts = reactive<Record<string, Record<string, Draft>>>({});
</script>

<script setup lang="ts">
import { computed, ref, watch } from 'vue';
import Button from 'primevue/button';
import Checkbox from 'primevue/checkbox';
import RadioButton from 'primevue/radiobutton';
import InputText from 'primevue/inputtext';
import Tag from 'primevue/tag';
import { useSessionStore } from '@/stores/session';
import { useUiStore } from '@/stores/ui';
import { act } from '@/lib/api';
import type { Pending, Question } from '@/types';

const props = defineProps<{ ticketKey: string; pending: Pending }>();
const s = useSessionStore();
const ui = useUiStore();
const sending = ref(false);
const locked = computed(() => !s.canWrite);

watch(() => props.pending, (p) => {
  drafts[p.id] ??= {};
  for (const q of p.questions || []) drafts[p.id][q.question] ??= { sel: q.multiSelect ? [] : '', other: '' };
}, { immediate: true, flush: 'sync' });
const draft = computed(() => drafts[props.pending.id] || {});
const answered = computed(() => (props.pending.questions || []).every((q) => {
  const d = draft.value[q.question];
  return d && (d.other.trim() || (Array.isArray(d.sel) ? d.sel.length : d.sel));
}));
const optLabel = (o: { label: string; description?: string }) => (o.description ? `${o.label} — ${o.description}` : o.label);
const fid = (q: Question, i: number) => `${props.pending.id}-${props.pending.questions?.indexOf(q)}-${i}`;

async function send(body: Record<string, unknown>) {
  sending.value = true;
  try {
    await act('/api/answer', 'answer', { key: props.ticketKey, id: props.pending.id, ...body });
    ui.notify('Sent to the agent', 'ok'); s.refreshSoon();
  } catch (e) { ui.fail(e); } finally { sending.value = false; }
}
function sendAnswers() {
  const answers: Record<string, string | string[]> = {};
  for (const q of props.pending.questions || []) {
    const d = draft.value[q.question]; const other = d.other.trim();
    answers[q.question] = Array.isArray(d.sel) ? [...d.sel, ...(other ? [other] : [])] : (other || d.sel);
  }
  send({ answers });
}
</script>

<template>
  <div v-if="pending.kind === 'question'" class="flex flex-col gap-5">
    <fieldset v-for="q in pending.questions" :key="q.question" class="m-0 flex flex-col gap-2.5 border-0 p-0">
      <legend class="mb-1 flex items-center gap-2 p-0 text-sm font-semibold">
        <Tag v-if="q.header" severity="secondary" :value="q.header" />{{ q.question }}
      </legend>
      <div v-for="(o, i) in q.options" :key="o.label" class="flex items-start gap-2.5">
        <Checkbox v-if="q.multiSelect" v-model="draft[q.question].sel" :input-id="fid(q, i)" :value="o.label" :disabled="locked" />
        <RadioButton v-else v-model="draft[q.question].sel" :input-id="fid(q, i)" :name="`${pending.id}-${q.question}`" :value="o.label" :disabled="locked" />
        <label :for="fid(q, i)" class="cursor-pointer text-sm leading-5">{{ optLabel(o) }}</label>
      </div>
      <label class="sr-only" :for="fid(q, -1)">Or type your own answer</label>
      <InputText :id="fid(q, -1)" v-model="draft[q.question].other" placeholder="Or type your own answer" :disabled="locked" />
    </fieldset>
    <div class="flex justify-end">
      <Button :disabled="locked || !answered" :loading="sending" label="Send answer" @click="sendAnswers" />
    </div>
  </div>

  <div v-else class="flex flex-col gap-3">
    <pre v-if="pending.kind === 'plan' && pending.text" class="box m-0">{{ pending.text }}</pre>
    <pre v-else-if="pending.detail" class="box m-0">{{ pending.detail }}</pre>
    <div class="flex flex-wrap justify-end gap-2">
      <Button severity="secondary" outlined :disabled="locked" :loading="sending" label="Deny" @click="send({ allow: false })" />
      <Button v-if="pending.always" severity="secondary" :disabled="locked" :title="`Allows it in every later slipway-ui run: ${(pending.rules || []).join(', ') || pending.detail || pending.summary}`" label="Always allow" @click="send({ allow: true, always: true })" />
      <Button :disabled="locked" :loading="sending" :label="pending.kind === 'plan' ? 'Approve plan' : 'Allow once'" @click="send({ allow: true })" />
    </div>
  </div>
</template>
