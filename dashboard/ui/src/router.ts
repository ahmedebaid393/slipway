// Hash routes (#/PROJ-1, #/PROJ-1/review/refined, #/chats/…), so the launch link's ?r= return path and every bookmark
// keep working. A key is any project key (2-10 capitals and digits, e.g. GH, PROJ) or SBX, a dash and a number.
import { createRouter, createWebHashHistory } from 'vue-router';

const KEY = '[A-Z][A-Z0-9]{1,9}-\\d+';
export default createRouter({
  history: createWebHashHistory(),
  routes: [
    { path: '/', redirect: '/welcome' },
    { path: '/welcome', name: 'welcome', component: () => import('./views/WelcomeView.vue') },
    { path: '/chats/:source?/:id?', name: 'chats', component: () => import('./views/ChatsView.vue') },
    {
      path: `/:key(${KEY})`,
      component: () => import('./views/TicketLayout.vue'),
      children: [
        { path: '', name: 'now', component: () => import('./views/NowTab.vue') },
        { path: 'review/:doc?', name: 'review', component: () => import('./views/ReviewView.vue') },
        { path: 'agents', name: 'agents', component: () => import('./views/AgentsTab.vue') },
        { path: 'prs', name: 'prs', component: () => import('./views/PrsTab.vue') },
        { path: 'activity', name: 'activity', component: () => import('./views/ActivityTab.vue') },
        { path: 'guard', redirect: (to) => `/${String(to.params.key)}/activity` },
        { path: ':id([0-9a-f]{16})', name: 'agent', component: () => import('./views/AgentView.vue') },
      ],
    },
    { path: '/:rest(.*)', redirect: '/' },
  ],
});
