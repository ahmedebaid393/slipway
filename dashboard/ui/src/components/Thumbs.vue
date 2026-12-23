<script setup lang="ts">
import { ref } from 'vue';
import Dialog from 'primevue/dialog';
import { PhXCircle } from '@phosphor-icons/vue';

const props = withDefaults(defineProps<{ ticketKey: string; ids?: string[]; removable?: boolean }>(), { ids: () => [], removable: false });
defineEmits<{ remove: [id: string] }>();
const shown = ref<string | null>(null);
const url = (id: string) => `/api/attachment?${new URLSearchParams({ key: props.ticketKey, id })}`;
</script>

<template>
  <div v-if="ids.length" class="flex flex-wrap gap-2">
    <span v-for="id in ids" :key="id" class="relative">
      <img :src="url(id)" alt="Attached image" loading="lazy" class="hairline h-16 w-16 cursor-zoom-in rounded-md border object-cover" @click.stop="shown = id" />
      <button v-if="removable" type="button" class="absolute -right-1.5 -top-1.5 rounded-full bg-surface-0 text-danger dark:bg-surface-900" aria-label="Remove image" @click.stop="$emit('remove', id)"><PhXCircle :size="18" weight="fill" /></button>
    </span>
    <Dialog :visible="!!shown" modal header="Attached image" class="max-w-[90vw]" @update:visible="(v: boolean) => { if (!v) shown = null; }">
      <img v-if="shown" :src="url(shown)" alt="Attached image" class="max-h-[75vh] max-w-full" />
    </Dialog>
  </div>
</template>
