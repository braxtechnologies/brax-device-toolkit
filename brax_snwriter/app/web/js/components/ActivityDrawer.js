// Activity log drawer (ActivityDrawer.dc.html): collapsed by default, expands in place.
// Entries are {ts, msg, level} with level 'info', 'ok', 'warn' or 'error'.
import { useEffect, useRef, useState } from '../../vendor/hooks.mjs';
import { html } from '../html.js';
import { clock } from '../format.js';

export const LEVEL_CLASS = { ok: 'okc', warn: 'wc', error: 'rc' };

function dotClass(job) {
  if (job && job.state === 'running') return 'acc';
  if (job && job.state === 'failed') return 'risk';
  return 'ok';
}

export function ActivityDrawer({ activity = [], job = null }) {
  const [open, setOpen] = useState(false);
  const last = activity[activity.length - 1];
  const list = useRef(null);
  const follow = useRef(true);   // the list is at its end: new lines keep it there
  // Opening shows the newest lines; while the list is at its end it follows new lines. Scrolling up
  // to read stops the following until the list is scrolled back to the end.
  useEffect(() => { if (open) follow.current = true; }, [open]);
  useEffect(() => {
    const el = list.current;
    if (open && el && follow.current) el.scrollTop = el.scrollHeight;
  }, [open, activity.length]);
  const onScroll = (e) => {
    const el = e.currentTarget;
    follow.current = el.scrollHeight - el.scrollTop - el.clientHeight < 24;
  };
  return html`
    <div class="ad">
      <button type="button" class="ad-b" aria-expanded=${open ? 'true' : 'false'} onClick=${() => setOpen(!open)}>
        <span class=${`dot ${dotClass(job)}`}></span>
        <span class="cap" style="color: var(--t2)">Activity</span>
        <span class="grow ad-last">${last ? html`<span class="t4">${clock(last.ts)}</span> ${last.msg}` : html`<span class="t4">Nothing yet</span>`}</span>
        <svg class="ic" viewBox="0 0 24 24" aria-hidden="true"><path d=${open ? 'M6 9l6 6 6-6' : 'M6 15l6-6 6 6'}/></svg>
      </button>
      ${open ? html`
        <div class="ad-l" ref=${list} onScroll=${onScroll} tabindex="0" aria-label="Activity log">
          <pre class="log">${activity.map((ln) => html`<span class="ts">${clock(ln.ts)}</span>  <span class=${LEVEL_CLASS[ln.level] || ''}>${ln.msg}</span>${'\n'}`)}</pre>
        </div>` : null}
    </div>`;
}
