<script setup lang="ts">
import InlineMd from './InlineMd';
import type { Block } from '@/types';

defineProps<{ block: Block }>();
</script>

<template>
  <component :is="`h${Math.min(6, (block.level || 1) + 1)}`" v-if="block.type === 'heading'"><InlineMd :text="block.text" /></component>
  <div v-else-if="block.type === 'item'" class="md-li" :class="{ ol: block.ordered }" :style="{ '--depth': block.depth || 0 }">
    <span class="md-marker">{{ block.ordered ? block.marker : '•' }}</span>
    <div><InlineMd :text="block.text" /></div>
  </div>
  <pre v-else-if="block.type === 'code'" class="box m-0 my-2"><code>{{ block.text }}</code></pre>
  <div v-else-if="block.type === 'table'" class="my-2 overflow-x-auto">
    <table>
      <thead><tr><th v-for="(c, i) in block.rows?.[0] || []" :key="i"><InlineMd :text="c" /></th></tr></thead>
      <tbody><tr v-for="(r, ri) in (block.rows || []).slice(1)" :key="ri"><td v-for="(c, ci) in r" :key="ci"><InlineMd :text="c" /></td></tr></tbody>
    </table>
  </div>
  <blockquote v-else-if="block.type === 'quote'"><InlineMd :text="block.text" /></blockquote>
  <hr v-else-if="block.type === 'rule'" />
  <p v-else :class="{ 'pl-4': block.indent }"><InlineMd :text="block.text" /></p>
</template>
