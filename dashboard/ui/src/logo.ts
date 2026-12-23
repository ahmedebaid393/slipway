// The Slipway mark: a precision forward-gliding geometric vessel launching along dual cyan-teal rails
// inside a deep maritime slate-navy squircle. Shared by the live favicon and TopBar mark.
export const LOGO_BG_START = '#0B1324';
export const LOGO_BG_END = '#16233E';
export const LOGO_RIM = '#1E3A5F';
export const LOGO_RAIL_START = '#06B6D4';
export const LOGO_RAIL_END = '#2DD4BF';
export const LOGO_ALERT = '#F43F5E';

export function logoSvg(alertDot = false): string {
  return '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32" fill="none">'
    + `<defs><linearGradient id="sw-bg" x1="3" y1="1.5" x2="29" y2="30.5" gradientUnits="userSpaceOnUse"><stop offset="0%" stop-color="${LOGO_BG_START}"/><stop offset="100%" stop-color="${LOGO_BG_END}"/></linearGradient>`
    + `<linearGradient id="sw-rail" x1="5.5" y1="22.5" x2="26.5" y2="13.25" gradientUnits="userSpaceOnUse"><stop offset="0%" stop-color="${LOGO_RAIL_START}"/><stop offset="100%" stop-color="${LOGO_RAIL_END}"/></linearGradient></defs>`
    + `<rect x="0.5" y="0.5" width="31" height="31" rx="7.5" fill="url(#sw-bg)" stroke="${LOGO_RIM}" stroke-width="1"/>`
    + '<path d="M5.75 22.25 26 13.45" stroke="url(#sw-rail)" stroke-width="1.7" stroke-linecap="round"/>'
    + `<path d="M8.4 25 24.9 17.8" stroke="${LOGO_RAIL_START}" stroke-opacity="0.82" stroke-width="1.25" stroke-linecap="round"/>`
    + '<polygon points="7.6,19.1 21,13.3 25.25,8.5 12,14.25" fill="#E2E8F0"/>'
    + '<polygon points="12,14.25 15.1,6.75 25.25,8.5" fill="#F8FAFC"/>'
    + `${alertDot ? `<circle cx="26.5" cy="5.5" r="4.6" fill="${LOGO_BG_START}"/><circle cx="26.5" cy="5.5" r="3.4" fill="${LOGO_ALERT}"/>` : ''}</svg>`;
}
