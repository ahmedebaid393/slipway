<script setup lang="ts">
import { LOGO_FILL } from '@/logo';

defineProps<{ size?: number }>();
</script>

<template>
  <svg viewBox="0 0 32 32" :width="size || 24" :height="size || 24" aria-hidden="true">
    <rect width="32" height="32" rx="8" :fill="LOGO_FILL" />
    <path d="M5 27.5 27 22.5" stroke="#99F6E4" stroke-width="2" stroke-linecap="round" />
    <path d="M8 17.5h16l-2.6 4.6H10.6z" fill="#fff" />
    <path d="M15 6.5v9.5M15 7.5l6.5 7.5H15" fill="none" stroke="#fff" stroke-width="2" stroke-linejoin="round" stroke-linecap="round" />
  </svg>
</template>
