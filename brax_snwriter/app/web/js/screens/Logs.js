// Logs & Support (Logs.dc.html): this session's app activity. The support bundle (device logs)
// is not part of this build.
import { useState } from '../../vendor/hooks.mjs';
import { html } from '../html.js';
import { bridge } from '../bridge.js';
import { useStore } from '../store.js';
import { clock, errorText } from '../format.js';
import { LEVEL_CLASS } from '../components/ActivityDrawer.js';
import { Note } from '../components/Note.js';

const TITLES = { activity: 'What the toolkit did.', device: 'Logs from the phone.' };

function Activity({ activity }) {
  const [error, setError] = useState(null);
  const open = () => bridge.call('open_folder', 'activity').catch((e) => setError(errorText(e)));
  return html`
    <div class="card">
      <div class="row"><span class="cap grow">This session · ${activity.length} ${activity.length === 1 ? 'entry' : 'entries'}</span>
        <button type="button" class="btn ghost s" onClick=${open}>Open folder</button></div>
      ${error ? html`<${Note} tone="risk">${error}<//>` : null}
      ${activity.length ? html`
        <pre class="log">${activity.map((ln) => html`<span class="ts">${clock(ln.ts)}</span>  <span class=${LEVEL_CLASS[ln.level] || ''}>${ln.msg}</span>${'\n'}`)}</pre>`
        : html`<span class="sm t4">Nothing yet.</span>`}
    </div>
    <p class="sm t4">Each session's activity is also saved under <span class="v">activity/</span> in the toolkit's data folder.</p>`;
}

export function Logs() {
  const s = useStore();
  const [view, setView] = useState('activity');
  const tab = (id, label) => html`
    <button type="button" class=${view === id ? 'on' : ''} onClick=${() => setView(id)}>${label}</button>`;
  return html`
    <div class="row top wrap">
      <div class="col tight grow">
        <span class="eyebrow">— Logs & Support</span>
        <h1 class="h1">${TITLES[view]}</h1>
      </div>
      <div class="seg" role="group" aria-label="View">${tab('activity', 'App activity')}${tab('device', 'Device logs')}</div>
    </div>
    ${view === 'activity' ? html`<${Activity} activity=${s.activity} />` : html`
      <${Note} tone="info" title="Coming in a later 0.1.0-beta build.">
        Collecting the phone's logs into a support bundle you review before saving is not available in this version yet.<//>`}`;
}
