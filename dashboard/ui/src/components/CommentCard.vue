<script setup lang="ts">
import { ref, computed } from 'vue';
import Tag from 'primevue/tag';
import Button from 'primevue/button';
import Textarea from 'primevue/textarea';
import { PhRobot } from '@phosphor-icons/vue';
import Thumbs from './Thumbs.vue';
import { act } from '@/lib/api';
import { useSessionStore } from '@/stores/session';
import { useUiStore } from '@/stores/ui';
import { when, tagSev, type Sev } from '@/lib/format';
import type { Comment } from '@/types';

const props = defineProps<{ c: Comment; ticketKey: string; doc: string }>();
const emit = defineEmits<{ select: [c: Comment]; changed: [] }>();
const s = useSessionStore();
const ui = useUiStore();

const KIND: Record<string, string> = { change: 'Change', question: 'Question', suggestion: 'Suggestion' };
const STATUS = computed((): [string, Sev] => ({
  open: ['Open', 'primary'] as [string, Sev],
  addressed: [`Addressed${props.c.reply?.v ? ` in v${props.c.reply.v}` : ''}`, 'success'] as [string, Sev],
  declined: ['Declined', 'warn'] as [string, Sev],
}[props.c.status] || [props.c.status, 'secondary']));
const mine = computed(() => !!s.session.login && props.c.by === s.session.login && props.c.status === 'open' && s.canWrite);
const editing = ref(false);
const draft = ref('');

function edit() { draft.value = props.c.text; editing.value = true; }
async function saveEdit() {
  try { await act('/api/comment', 'comment', { op: 'edit', key: props.ticketKey, doc: props.doc, id: props.c.id, text: draft.value }); editing.value = false; emit('changed'); } catch (e) { ui.fail(e); }
}
async function remove() {
  try { await act('/api/comment', 'comment', { op: 'delete', key: props.ticketKey, doc: props.doc, id: props.c.id }); emit('changed'); } catch (e) { ui.fail(e); }
}
</script>

<template>
  <li :id="`c-${c.id}`" class="hairline flex cursor-pointer flex-col gap-2 border-b px-4 py-3 outline-offset-[-2px] last:border-0" tabindex="0" @click="emit('select', c)" @keydown.enter="emit('select', c)">
    <div class="flex flex-wrap items-center gap-2">
      <Tag severity="secondary" :value="KIND[c.kind] || c.kind" />
      <Tag v-if="c.anchor === 'outdated'" severity="warn" value="outdated" title="The paragraph it was about is gone in this version" />
      <Tag v-else-if="c.anchor === 'general'" severity="secondary" value="whole document" />
      <span class="flex-1" />
      <Tag :severity="tagSev(STATUS[1])" :value="STATUS[0]" />
    </div>
    <blockquote v-if="c.quote" class="m-0 border-l-2 border-surface-300 pl-2 text-xs muted dark:border-surface-600">{{ c.quote.length > 160 ? `${c.quote.slice(0, 160)}…` : c.quote }}</blockquote>
    <div v-if="editing" class="flex flex-col gap-2" @click.stop>
      <label class="sr-only" :for="`edit-${c.id}`">Edit comment</label>
      <Textarea :id="`edit-${c.id}`" v-model="draft" rows="3" :maxlength="4000" auto-resize />
      <div class="flex justify-end gap-2"><Button size="small" severity="secondary" outlined label="Cancel" @click="editing = false" /><Button size="small" label="Save" @click="saveEdit" /></div>
    </div>
    <p v-else-if="c.text" class="m-0 whitespace-pre-wrap text-sm">{{ c.text }}</p>
    <Thumbs :ticket-key="ticketKey" :ids="c.attachments || []" />
    <div class="text-xs muted">{{ c.by }} · {{ when(c.at) }}{{ c.editedAt ? ' · edited' : '' }} · on v{{ c.v }}</div>
    <div v-if="c.reply" class="rounded-lg bg-surface-50 p-2.5 text-sm dark:bg-surface-950">
      <div class="mb-1 flex items-center gap-1.5 text-xs font-semibold"><PhRobot :size="14" /> Agent<span v-if="c.reply.at" class="font-normal muted"> · {{ when(c.reply.at) }}</span></div>
      <div class="whitespace-pre-wrap">{{ c.reply.text || '—' }}</div>
    </div>
    <div v-if="mine && !editing" class="flex gap-3 text-xs">
      <button type="button" class="text-primary underline" @click.stop="edit">Edit</button>
      <button type="button" class="text-danger underline" @click.stop="remove">Delete</button>
    </div>
  </li>
</template>
