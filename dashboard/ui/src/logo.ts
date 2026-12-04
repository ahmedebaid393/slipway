// The Slipway mark: a boat on its launching ramp. One source for the top bar and the live favicon
// (ui/public/favicon.svg is the same drawing, for the macOS app icon).
export const LOGO_FILL = '#0F766E';

export function logoSvg(alertDot = false): string {
  return `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32"><rect width="32" height="32" rx="8" fill="${LOGO_FILL}"/>`
    + '<path d="M5 27.5 27 22.5" stroke="#99F6E4" stroke-width="2" stroke-linecap="round"/>'
    + '<path d="M8 17.5h16l-2.6 4.6H10.6z" fill="#fff"/>'
    + '<path d="M15 6.5v9.5M15 7.5l6.5 7.5H15" fill="none" stroke="#fff" stroke-width="2" stroke-linejoin="round" stroke-linecap="round"/>'
    + `${alertDot ? '<circle cx="26" cy="6" r="5.5" fill="#E11D48" stroke="#fff" stroke-width="1.5"/>' : ''}</svg>`;
}
