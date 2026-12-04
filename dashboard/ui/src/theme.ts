// The PrimeVue theme: Aura with a teal primary and slate surfaces.
import Aura from '@primeuix/themes/aura';
import { definePreset } from '@primeuix/themes';

const scale = (name: string) => Object.fromEntries([50, 100, 200, 300, 400, 500, 600, 700, 800, 900, 950].map((n) => [n, `{${name}.${n}}`]));

export const SlipwayPreset = definePreset(Aura, {
  semantic: {
    primary: scale('teal'),
    colorScheme: {
      light: { surface: { 0: '#ffffff', ...scale('slate') } },
      dark: { surface: { 0: '#ffffff', ...scale('slate') } },
    },
  },
});
