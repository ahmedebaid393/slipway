<script setup lang="ts">
import { computed, ref } from 'vue';
import { useRouter, useRoute } from 'vue-router';
import Button from 'primevue/button';
import Menu from 'primevue/menu';
import Tag from 'primevue/tag';
import Message from 'primevue/message';
import Skeleton from 'primevue/skeleton';
import { PhArrowSquareOut, PhDotsThreeVertical } from '@phosphor-icons/vue';
import PipelineBar from '@/components/PipelineBar.vue';
import EmptyState from '@/components/EmptyState.vue';
import { useTicket } from '@/composables/useTicket';
import { useTicketActions } from '@/composables/useTicketActions';
import { useSessionStore } from '@/stores/session';
import { kindTag, ticketUrl, allPrs, tagSev } from '@/lib/format';

const s = useSessionStore();
const router = useRouter();
const route = useRoute();
const { ticket: t, loading } = useTicket();
const a = useTicketActions(t);

const openComments = computed(() => Object.values(t.value?.review?.open || {}).reduce((n, x) => n + x, 0));
const tabs = computed(() => {
  const x = t.value!;
  const k = x.key;
  const review = x.review?.docs?.length
    ? [{ to: `/${k}/review`, name: 'review', label: 'Review', badge: a.waitingGate.value ? 'waiting' : openComments.value ? `${openComments.value} open` : '' }] : [];
  return [
    { to: `/${k}`, name: 'now', label: 'Now', badge: '' }, ...review,
    { to: `/${k}/agents`, name: 'agents', label: 'Agents', badge: String(x.agents.length) },
    { to: `/${k}/prs`, name: 'prs', label: 'PRs', badge: String(allPrs(x).length) },
    { to: `/${k}/activity`, name: 'activity', label: 'Activity', badge: String(x.log.length + x.guard.length) },
  ];
});
const activeTab = computed(() => (route.name === 'agent' ? 'agents' : String(route.name || 'now')));

const menuRef = ref<InstanceType<typeof Menu> | null>(null);
const menuItems = computed(() => a.menu.value.map((m) => ({ label: m.label, disabled: m.disabled, command: () => a.onMenu(m.name) })));
function onPrimary() {
  const p = a.primary.value;
  if (p?.to) router.push(p.to); else p?.run?.();
}
</script>

<template>
  <div v-if="t" class="mx-auto flex max-w-6xl flex-col gap-5 px-8 py-7">
    <header class="flex flex-wrap items-start justify-between gap-4">
      <div class="flex min-w-0 flex-col gap-1.5">
        <div class="flex flex-wrap items-center gap-2 text-sm">
          <a v-if="ticketUrl(t.key)" :href="ticketUrl(t.key)!" target="_blank" rel="noopener noreferrer" class="inline-flex items-center gap-1 font-semibold text-primary no-underline hover:underline">
            {{ t.key }}<PhArrowSquareOut :size="14" />
          </a>
          <b v-else>{{ t.key }}</b>
          <Tag v-if="kindTag(t)" :severity="tagSev(kindTag(t)?.severity)" :value="kindTag(t)?.label" />
          <Tag v-if="t.info?.issueType" severity="secondary" :value="t.info.issueType" />
          <Tag v-for="r in t.repos || []" :key="r" severity="secondary" :value="r" />
        </div>
        <h1 class="m-0 truncate text-2xl font-semibold leading-tight tracking-tight" :title="t.info?.summary || undefined">{{ t.info?.summary || t.key }}</h1>
      </div>
      <div class="flex shrink-0 items-center gap-2">
        <Button v-if="a.primary.value" :disabled="!s.canWrite" :label="a.primary.value.label" @click="onPrimary" />
        <Button severity="secondary" outlined aria-haspopup="true" aria-controls="ticket-menu" aria-label="More actions" @click="(e: MouseEvent) => menuRef?.toggle(e)">
          <PhDotsThreeVertical :size="18" weight="bold" /> <span>More</span>
        </Button>
        <Menu id="ticket-menu" ref="menuRef" :model="menuItems" popup />
      </div>
    </header>

    <PipelineBar :ticket="t" :running="a.running.value" :stopped="a.stopped.value" :waiting-gate="a.waitingGate.value" />

    <Message v-if="a.stopped.value" severity="error" :closable="false">
      <div class="flex flex-wrap items-center gap-3">
        <span class="flex-1">Stopped. Agents for this ticket are denied every action until you resume.</span>
        <Button v-if="s.canWrite" size="small" severity="danger" label="Resume" @click="a.primary.value?.run?.()" />
      </div>
    </Message>
    <Message v-if="a.lockedElsewhere.value" severity="warn" :closable="false">
      <div class="flex flex-wrap items-center gap-3">
        <span class="flex-1">A terminal session ({{ a.lockedElsewhere.value.owner }}) is working on this ticket since {{ a.lockedElsewhere.value.startedAt }}. slipway-ui can't start a run here until it finishes.</span>
        <Button v-if="s.canWrite" size="small" severity="warn" label="Take over" @click="a.takeOver()" />
      </div>
    </Message>

    <nav class="hairline flex gap-1 overflow-x-auto overflow-y-hidden border-b [scrollbar-width:none]" role="tablist" aria-label="Ticket sections">
      <router-link
        v-for="x in tabs"
        :key="x.to"
        :to="x.to"
        role="tab"
        :aria-selected="activeTab === x.name"
        class="-mb-px flex items-center gap-1.5 whitespace-nowrap border-b-2 px-3 py-2.5 text-sm font-medium no-underline transition-colors"
        :class="activeTab === x.name ? 'border-primary text-primary' : 'border-transparent text-muted-color hover:text-color'"
      >
        {{ x.label }}
        <span v-if="x.badge" class="rounded-full px-1.5 text-[11px] leading-4" :class="activeTab === x.name ? 'bg-primary text-primary-contrast' : 'bg-surface-200 text-color dark:bg-surface-700'">{{ x.badge }}</span>
      </router-link>
    </nav>
    <router-view />
  </div>
  <div v-else class="mx-auto max-w-xl px-8 py-24">
    <Skeleton v-if="loading" height="6rem" />
    <EmptyState v-else title="Not in slipway-ui" subtitle="This ticket isn't in ~/.slipway. It may have been removed." />
  </div>
</template>
