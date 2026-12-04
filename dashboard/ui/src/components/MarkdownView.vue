<script setup lang="ts">
import { computed } from 'vue';
import { parseBlocks } from '../../../md.mjs';
import MdBlock from './MdBlock.vue';
import type { Block } from '@/types';

const props = withDefaults(defineProps<{ text?: string }>(), { text: '' });
const blocks = computed(() => parseBlocks(props.text) as unknown as Block[]);
</script>

<template>
  <div class="md-doc">
    <MdBlock v-for="b in blocks" :key="b.id" :block="b" />
  </div>
</template>
