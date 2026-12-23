import './styles.css';
import { createApp } from 'vue';
import { createPinia } from 'pinia';
import PrimeVue from 'primevue/config';
import ToastService from 'primevue/toastservice';
import ConfirmationService from 'primevue/confirmationservice';
import App from './App.vue';
import router from './router';
import { SlipwayPreset } from './theme';
import { applyTheme } from './stores/theme';

// The strict CSP allows only <style> elements carrying this page's nonce (Slipway's FastAPI server sets it per request).
// PrimeVue and xterm both create their own <style> elements: give every one of them the nonce.
const NONCE = document.querySelector<HTMLMetaElement>('meta[name="slipway-nonce"]')?.content || '';
if (NONCE) {
  const create = document.createElement.bind(document);
  document.createElement = ((tag: string, opts?: ElementCreationOptions) => {
    const el = create(tag, opts);
    if (String(tag).toLowerCase() === 'style') (el as HTMLStyleElement).nonce = NONCE;
    return el;
  }) as typeof document.createElement;
}

applyTheme();

createApp(App)
  .use(createPinia())
  .use(PrimeVue, {
    theme: {
      preset: SlipwayPreset,
      options: { darkModeSelector: '.app-dark', cssLayer: { name: 'primevue', order: 'theme, base, primevue, components, utilities' } },
    },
    csp: { nonce: NONCE },
    ripple: false,
  })
  .use(ToastService)
  .use(ConfirmationService)
  .use(router)
  .mount('#app');
