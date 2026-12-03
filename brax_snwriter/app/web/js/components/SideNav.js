// Task sidebar (SideNav.dc.html). Items come from ROUTES; there is no Bootloader entry and no Expert tag.
import { html } from '../html.js';
import { ROUTES } from '../routes.js';

const ICONS = {
  home: 'M4 11l8-7 8 7v9h-5v-6H9v6H4z',
  pcsetup: 'M3 5h18v11H3zM8 20h8M12 16v4',
  backup: 'M4 7h16v13H4zM4 7l2-3h12l2 3M12 11v5M9.5 14l2.5 2.5 2.5-2.5',
  install: 'M12 3v11M7.5 10l4.5 4.5 4.5-4.5M5 20h14',
  rescue: 'M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18zM12 8a4 4 0 1 0 0 8 4 4 0 0 0 0-8zM5.6 5.6l3.5 3.5M14.9 14.9l3.5 3.5M18.4 5.6l-3.5 3.5M9.1 14.9l-3.5 3.5',
  identity: 'M3 6h18v12H3zM7 10h4v4H7zM14 10h4M14 14h3',
  logs: 'M6 3h9l4 4v14H6zM14 3v5h5M9 13h7M9 17h5',
  settings: 'M4 7h10M18 7h2M4 17h4M12 17h8M16 5v4M10 15v4',
};
const NOTES = { identity: 'IMEI, serial, MAC' };
// While a recovery is pending, only these stay reachable.
const OPEN_DURING_RECOVERY = new Set(['home', 'install', 'logs', 'settings']);

export function SideNav({ route, locked = false, onNavigate }) {
  return html`
    <nav class="sn" aria-label="Tasks">
      ${ROUTES.map((item) => {
        const on = item.id === route;
        const disabled = locked && !OPEN_DURING_RECOVERY.has(item.id);
        const note = disabled ? 'Locked until recovery is finished' : NOTES[item.id];
        const go = (e) => {
          e.preventDefault();
          if (!disabled) onNavigate(item.id);
        };
        return html`
          <a class=${`sn-i ${on ? 'on' : ''} ${disabled ? 'dis' : ''}`} href=${`#${item.id}`}
            aria-current=${on ? 'page' : null} aria-disabled=${disabled ? 'true' : null} onClick=${go}>
            <svg class="ic" viewBox="0 0 24 24" aria-hidden="true"><path d=${ICONS[item.id]}/></svg>
            <span class="grow">${item.label}${note ? html`<span class="sn-n">${note}</span>` : null}</span>
          </a>`;
      })}
    </nav>`;
}
