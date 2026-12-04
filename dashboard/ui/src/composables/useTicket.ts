import { computed } from 'vue';
import { useRoute } from 'vue-router';
import { useSessionStore } from '@/stores/session';

// The ticket of the current route (#/PROJ-1/…), or null while the overview is loading / when it isn't in ~/.slipway.
export function useTicket() {
  const route = useRoute();
  const s = useSessionStore();
  const ticket = computed(() => s.ticketByKey(route.params.key));
  const loading = computed(() => !s.data);
  return { ticket, loading, route };
}
