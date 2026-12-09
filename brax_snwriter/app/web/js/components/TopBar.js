// Header and device panel (TopBar.dc.html). The Expert toggle is left out; the theme toggle takes its place.
import { html } from '../html.js';
import { DevicePanel } from './DevicePanel.js';

const MOON = 'M20 14.5A8 8 0 1 1 9.5 4a6.5 6.5 0 0 0 10.5 10.5z';
const SUN = 'M12 8a4 4 0 1 0 0 8 4 4 0 0 0 0-8zM12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4';

export function TopBar({ app, device, devices, onToggleTheme, onSelectDevice, deviceLock = null }) {
  const dark = app.theme === 'dark';
  const meta = [app.version && `v${app.version}`, app.platform].filter(Boolean).join(' · ');
  return html`
    <header class="tb">
      <div class="tb-h">
        <span class="tb-brand">brax</span>
        <span class="cap" style="color: var(--t3)">Device Toolkit</span>
        ${meta ? html`<span class="xs t4">${meta}</span>` : null}
        <span class="sp"></span>
        <button type="button" class="tb-x" aria-pressed=${dark ? 'true' : 'false'} onClick=${onToggleTheme}>
          <svg class="ic" viewBox="0 0 24 24" aria-hidden="true" style="width: 14px; height: 14px"><path d=${dark ? SUN : MOON}/></svg>
          ${dark ? 'Light theme' : 'Dark theme'}
        </button>
      </div>
      <${DevicePanel} device=${device} devices=${devices} onSelectDevice=${onSelectDevice} lock=${deviceLock} />
    </header>`;
}
