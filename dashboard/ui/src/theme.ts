// The PrimeVue theme: Aura with a maritime slate surface scale and luminous cyan-teal primary accent.
import Aura from '@primeuix/themes/aura';
import { definePreset } from '@primeuix/themes';

const scale = (name: string) => Object.fromEntries([50, 100, 200, 300, 400, 500, 600, 700, 800, 900, 950].map((n) => [n, `{${name}.${n}}`]));

export const SlipwayPreset = definePreset(Aura, {
  semantic: {
    primary: {
      50: '#F0FDFA',
      100: '#CCFBF1',
      200: '#99F6E4',
      300: '#5EEAD4',
      400: '#2DD4BF',
      500: '#06B6D4',
      600: '#0D9488',
      700: '#0F766E',
      800: '#115E59',
      900: '#134E4A',
      950: '#042F2E',
    },
    colorScheme: {
      light: {
        primary: {
          color: '{primary.600}',
          inverseColor: '#ffffff',
          hoverColor: '{primary.700}',
          activeColor: '{primary.800}',
        },
        surface: { 0: '#ffffff', ...scale('slate') },
      },
      dark: {
        primary: {
          color: '{primary.400}',
          inverseColor: '#0B1324',
          hoverColor: '{primary.300}',
          activeColor: '{primary.200}',
        },
        surface: {
          0: '#ffffff',
          ...scale('slate'),
          900: '#0F172A',
          950: '#0B1324',
        },
      },
    },
  },
});
