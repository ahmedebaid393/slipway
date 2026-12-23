// Light or dark. Until you pick one it follows the system setting. Dark mode is the .app-dark class on <html>, which
// both PrimeVue (darkModeSelector) and Tailwind (the dark: variant) follow.
import { defineStore } from 'pinia';
import { ref } from 'vue';

type Mode = 'light' | 'dark';
const KEY = 'slipway:theme';
const saved = (): Mode | null => { try { const v = JSON.parse(localStorage.getItem(KEY) || 'null'); return v === 'light' || v === 'dark' ? v : null; } catch { return null; } };
const system = (): Mode => (window.matchMedia?.('(prefers-color-scheme: dark)').matches ? 'dark' : 'light');

export function applyTheme(mode: Mode = saved() || system()) {
  document.documentElement.classList.toggle('app-dark', mode === 'dark');
  document.documentElement.style.colorScheme = mode;
}

export const useThemeStore = defineStore('theme', () => {
  const mode = ref<Mode>(saved() || system());
  function toggle() {
    mode.value = mode.value === 'dark' ? 'light' : 'dark';
    try { localStorage.setItem(KEY, JSON.stringify(mode.value)); } catch { /* storage blocked */ }
    applyTheme(mode.value);
  }
  return { mode, toggle };
});
