<script setup lang="ts">
import { useId } from 'vue';
import { LOGO_ALERT, LOGO_BG_END, LOGO_BG_START, LOGO_RAIL_END, LOGO_RAIL_START, LOGO_RIM } from '@/logo';

defineProps<{ size?: number; alert?: boolean }>();
const uid = useId();
const bgId = `sw-bg-${uid}`;
const railId = `sw-rail-${uid}`;
</script>

<template>
  <svg viewBox="0 0 32 32" :width="size || 24" :height="size || 24" fill="none" aria-hidden="true">
    <defs>
      <linearGradient :id="bgId" x1="3" y1="1.5" x2="29" y2="30.5" gradientUnits="userSpaceOnUse">
        <stop offset="0%" :stop-color="LOGO_BG_START" />
        <stop offset="100%" :stop-color="LOGO_BG_END" />
      </linearGradient>
      <linearGradient :id="railId" x1="5.5" y1="22.5" x2="26.5" y2="13.25" gradientUnits="userSpaceOnUse">
        <stop offset="0%" :stop-color="LOGO_RAIL_START" />
        <stop offset="100%" :stop-color="LOGO_RAIL_END" />
      </linearGradient>
    </defs>
    <rect x="0.5" y="0.5" width="31" height="31" rx="7.5" :fill="`url(#${bgId})`" :stroke="LOGO_RIM" stroke-width="1" />
    <path d="M5.75 22.25 26 13.45" :stroke="`url(#${railId})`" stroke-width="1.7" stroke-linecap="round" />
    <path d="M8.4 25 24.9 17.8" :stroke="LOGO_RAIL_START" stroke-opacity="0.82" stroke-width="1.25" stroke-linecap="round" />
    <polygon points="7.6,19.1 21,13.3 25.25,8.5 12,14.25" fill="#E2E8F0" />
    <polygon points="12,14.25 15.1,6.75 25.25,8.5" fill="#F8FAFC" />
    <template v-if="alert">
      <circle cx="26.5" cy="5.5" r="4.6" :fill="LOGO_BG_START" />
      <circle cx="26.5" cy="5.5" r="3.4" :fill="LOGO_ALERT" />
    </template>
  </svg>
</template>
