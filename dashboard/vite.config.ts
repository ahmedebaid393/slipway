// slipway-ui's page: Vue 3 + TypeScript + PrimeVue + Tailwind, built into dashboard/dist/ (server.mjs serves it; it never
// runs a dev server, so the strict CSP and the launch-token cookie behave exactly as in production).
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import vue from '@vitejs/plugin-vue';
import tailwindcss from '@tailwindcss/vite';
import { defineConfig } from 'vite';

const HERE = path.dirname(fileURLToPath(import.meta.url));

export default defineConfig({
  root: path.join(HERE, 'ui'),
  publicDir: path.join(HERE, 'ui/public'),
  plugins: [vue(), tailwindcss()],
  // PrimeVue's components are written with the Options API, so it stays on
  define: { __VUE_OPTIONS_API__: true, __VUE_PROD_DEVTOOLS__: false, __VUE_PROD_HYDRATION_MISMATCH_DETAILS__: false },
  resolve: { alias: { '@': path.join(HERE, 'ui/src') } },
  build: { outDir: path.join(HERE, 'dist'), emptyOutDir: true, sourcemap: false, chunkSizeWarningLimit: 2500 },
});
