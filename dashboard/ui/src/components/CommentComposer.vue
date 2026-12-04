<script setup lang="ts">
import { ref, onMounted } from 'vue';
import Button from 'primevue/button';
import Textarea from 'primevue/textarea';
import { PhImage } from '@phosphor-icons/vue';
import Thumbs from './Thumbs.vue';
import { act, uploadImage } from '@/lib/api';
import { useUiStore } from '@/stores/ui';

const props = withDefaults(defineProps<{ ticketKey: string; doc: string; blockId?: string | null }>(), { blockId: null });
const emit = defineEmits<{ saved: []; cancel: [] }>();
const ui = useUiStore();

const KINDS: [string, string][] = [['change', 'Change'], ['question', 'Question'], ['suggestion', 'Suggestion']];
const IMAGE_TYPES = ['image/png', 'image/jpeg', 'image/webp', 'image/gif'];
const IMAGE_MAX = 5 * 1024 * 1024; const PER_COMMENT = 6;
const kind = ref('change');
const text = ref('');
const images = ref<string[]>([]);
const uploading = ref(0);
const saving = ref(false);
const picker = ref<HTMLInputElement | null>(null);
const root = ref<HTMLDivElement | null>(null);
const fieldId = `composer-${Math.random().toString(36).slice(2)}`;

onMounted(() => root.value?.querySelector('textarea')?.focus());

async function addFiles(files: FileList | File[]) {
  for (const f of [...files].filter((x) => x.type.startsWith('image/'))) {
    if (images.value.length + uploading.value >= PER_COMMENT) { ui.notify(`At most ${PER_COMMENT} images per comment`, 'info'); break; }
    if (!IMAGE_TYPES.includes(f.type)) { ui.notify('Only PNG, JPEG, WebP or GIF images', 'info'); continue; }
    if (f.size > IMAGE_MAX) { ui.notify('An image must be at most 5 MB', 'info'); continue; }
    uploading.value += 1;
    try { const id = await uploadImage(props.ticketKey, f); if (!images.value.includes(id)) images.value.push(id); } catch (e) { ui.fail(e); }
    uploading.value -= 1;
  }
}
const onPaste = (e: ClipboardEvent) => { const files = [...(e.clipboardData?.files || [])]; if (files.some((f) => f.type.startsWith('image/'))) { e.preventDefault(); addFiles(files); } };
const onDrop = (e: DragEvent) => { if (e.dataTransfer?.files?.length) { e.preventDefault(); addFiles(e.dataTransfer.files); } };
const onPick = (e: Event) => { const input = e.target as HTMLInputElement; if (input.files) addFiles(input.files); input.value = ''; };

async function save() {
  const body = text.value.trim();
  if ((!body && !images.value.length) || uploading.value) return;
  saving.value = true;
  try {
    await act('/api/comment', 'comment', { op: 'add', key: props.ticketKey, doc: props.doc, blockId: props.blockId, kind: kind.value, text: body, attachments: images.value });
    ui.notify('Comment added', 'ok'); emit('saved');
  } catch (e) { ui.fail(e); } finally { saving.value = false; }
}
</script>

<template>
  <div ref="root" class="hairline my-2 flex flex-col gap-3 rounded-xl border bg-surface-0 p-3 shadow-sm dark:bg-surface-900" @paste="onPaste" @dragover.prevent @drop="onDrop" @keydown.esc="emit('cancel')" @keydown.meta.enter="save" @keydown.ctrl.enter="save">
    <div class="flex items-center gap-1" role="group" aria-label="Kind of comment">
      <button v-for="[k, label] in KINDS" :key="k" type="button" class="rounded-full px-3 py-1 text-sm transition-colors" :class="kind === k ? 'bg-primary text-primary-contrast' : 'text-muted-color hover:bg-surface-100 dark:hover:bg-surface-800'" :aria-pressed="kind === k" @click="kind = k">{{ label }}</button>
      <span class="ml-auto text-xs muted">⌘↵ to save · Esc to cancel</span>
    </div>
    <label class="text-sm font-medium" :for="fieldId">{{ blockId ? 'What should change, or what do you want to ask?' : 'A comment about the whole document' }}</label>
    <Textarea :id="fieldId" v-model="text" rows="4" :maxlength="4000" placeholder="Paste a screenshot if it helps" auto-resize />
    <Thumbs :ticket-key="ticketKey" :ids="images" removable @remove="(id: string) => { images = images.filter((x) => x !== id); }" />
    <div class="flex items-center gap-2">
      <input ref="picker" type="file" :accept="IMAGE_TYPES.join(',')" multiple hidden @change="onPick" />
      <Button text severity="secondary" size="small" title="Or paste a screenshot (⌘V) or drop an image into the box" @click="picker?.click()"><PhImage :size="16" /> <span>Add image</span></Button>
      <span class="flex-1" />
      <Button severity="secondary" outlined size="small" label="Cancel" @click="emit('cancel')" />
      <Button size="small" :loading="saving" :disabled="uploading > 0 || (!text.trim() && !images.length)" label="Comment" @click="save" />
    </div>
  </div>
</template>
