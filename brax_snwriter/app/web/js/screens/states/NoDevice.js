// No device connected (S-NoDevice: the Home "none" view). Shown on Home and for device tasks.
import { html } from '../../html.js';
import { useStore } from '../../store.js';
import { Note } from '../../components/Note.js';
import { RouteLink } from '../../components/RouteLink.js';

export function NoDevice({ route = null }) {
  const { adb_error: adbError } = useStore();
  return html`
    <div class="col tight">
      <span class="eyebrow">— ${route ? route.label : 'Home'}</span>
      <h1 class="h1">Connect your phone.</h1>
      <p class="lede">${route ? `${route.label} needs a BraX3.` : 'Nothing is connected yet.'} Plug it straight into this PC with a data cable and it appears here by itself.</p>
    </div>
    ${adbError ? html`
      <${Note} tone="warn" title=${/not found/i.test(adbError) ? 'ADB not found.' : 'ADB failed.'}>
        ${adbError} <${RouteLink} to="settings">Open Settings<//><//>` : null}
    <div class="grid2">
      <div class="card" style="align-items: center; text-align: center; gap: 14px; padding: 28px">
        <div class="phone big offp" style="opacity: 0.5"></div>
        <div class="row" style="gap: 8px"><span class="spin"></span><span class="h3">Waiting for a device</span></div>
        <div class="bar ind" style="width: 220px"><i></i></div>
        <p class="xs t4">Watching USB for vendor <span class="v">0e8d</span></p>
      </div>
      <div class="col">
        <div class="card flat">
          <span class="h3">Phone is on, but not showing up?</span>
          <span class="sm">1. Try another cable — many cables only charge.<br />2. Use a port on the PC itself, not a hub or dock.<br />3. On the phone, turn on USB debugging and tap Allow.</span>
        </div>
        <div class="card flat">
          <span class="h3">Phone won't start at all?</span>
          <span class="sm">Rescue leads you from the symptom to a fix: it reads a phone that does not start and reinstalls its OS.</span>
          <div class="row"><${RouteLink} to="rescue" className="btn s">Open Rescue<//></div>
        </div>
      </div>
    </div>
    <p class="sm t4">Without a phone you can still read the <${RouteLink} to="logs">activity log<//> and change <${RouteLink} to="settings">settings<//>.</p>`;
}
