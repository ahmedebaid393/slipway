<script setup lang="ts">
import { PhTray } from '@phosphor-icons/vue';

defineProps<{ title: string; subtitle?: string }>();
</script>

<template>
  <div class="sheet flex flex-col items-center gap-2 px-6 py-10 text-center">
    <span class="flex h-10 w-10 items-center justify-center rounded-full bg-surface-100 text-muted-color dark:bg-surface-800"><PhTray :size="20" /></span>
    <h3 class="m-0 text-sm font-semibold">{{ title }}</h3>
    <p v-if="subtitle" class="m-0 max-w-md text-sm muted">{{ subtitle }}</p>
    <slot />
  </div>
</template>
