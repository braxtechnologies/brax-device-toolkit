// Activity log drawer (ActivityDrawer.dc.html): collapsed by default, expands in place.
// Entries are {ts, msg, level} with level 'info', 'ok', 'warn' or 'error'.
import { useState } from '../../vendor/hooks.mjs';
import { html } from '../html.js';

const LEVEL_CLASS = { ok: 'okc', warn: 'wc', error: 'rc' };

// Python sends ISO timestamps; show the clock time. Other strings pass through unchanged.
function clock(ts) {
  const m = /^\d{4}-\d\d-\d\dT(\d\d:\d\d:\d\d)/.exec(ts || '');
  return m ? m[1] : ts;
}

function dotClass(job) {
  if (job && job.state === 'running') return 'acc';
  if (job && job.state === 'failed') return 'risk';
  return 'ok';
}

export function ActivityDrawer({ activity = [], job = null }) {
  const [open, setOpen] = useState(false);
  const last = activity[activity.length - 1];
  return html`
    <div class="ad">
      <button type="button" class="ad-b" aria-expanded=${open ? 'true' : 'false'} onClick=${() => setOpen(!open)}>
        <span class=${`dot ${dotClass(job)}`}></span>
        <span class="cap" style="color: var(--t2)">Activity</span>
        <span class="grow ad-last">${last ? html`<span class="t4">${clock(last.ts)}</span> ${last.msg}` : html`<span class="t4">Nothing yet</span>`}</span>
        <svg class="ic" viewBox="0 0 24 24" aria-hidden="true"><path d=${open ? 'M6 9l6 6 6-6' : 'M6 15l6-6 6 6'}/></svg>
      </button>
      ${open ? html`
        <div class="ad-l">
          <pre class="log">${activity.map((ln) => html`<span class="ts">${clock(ln.ts)}</span>  <span class=${LEVEL_CLASS[ln.level] || ''}>${ln.msg}</span>${'\n'}`)}</pre>
        </div>` : null}
    </div>`;
}
