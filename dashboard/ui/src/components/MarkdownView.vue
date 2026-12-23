<script setup lang="ts">
import { computed } from 'vue';
import { parseBlocks } from '@/lib/md';
import MdBlock from './MdBlock.vue';

const props = withDefaults(defineProps<{ text?: string }>(), { text: '' });
const blocks = computed(() => parseBlocks(props.text));
</script>

<template>
  <div class="md-doc">
    <MdBlock v-for="b in blocks" :key="b.id" :block="b" />
  </div>
</template>
