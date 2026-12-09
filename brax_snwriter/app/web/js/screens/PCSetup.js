// Setup (PCSetup.dc.html): what this PC needs for a BraX3, checked row by row, with a fix per row.
// The list, the download addresses and the checksums are built into the app (app/services/pcsetup.py).
import { useEffect, useState } from '../../vendor/hooks.mjs';
import { html } from '../html.js';
import { bridge } from '../bridge.js';
import { useStore, refreshState } from '../store.js';
import { clock, errorText } from '../format.js';
import { Note } from '../components/Note.js';
import { Pill } from '../components/Pill.js';

const FIX = 'pcsetup.fix';
const HOSTS = { linux: 'Linux', windows: 'Windows' };
// Status of a row (status in app/services/pcsetup.py).
const TONE = { ok: 'ok', missing: 'risk', wrong: 'warn', broken: 'risk', optional: '', relogin: 'warn' };
const NEEDS_FIX = ['missing', 'wrong', 'broken'];

function mb(bytes) {
  return `${(bytes / 2 ** 20).toFixed(0)} MB`;
}

function Row({ row, job, busy, error, onFix }) {
  const fixing = job && job.state === 'running' && job.step === row.name;
  const from = row.size ? `${mb(row.size)} from ${row.source}` : row.source;
  return html`
    <div class="li">
      <span class=${`dot ${TONE[row.status] || ''}`}></span>
      <span class="col tight grow">
        <span class="h3">${row.name}</span>
        <span class="xs t4" style="overflow-wrap: anywhere">${row.detail}</span>
        ${row.fixable ? html`<span class="xs t4">Fix: ${from}${row.admin ? ' · asks for administrator rights' : ''}</span>` : null}
        ${error ? html`<span class="xs" style="color: var(--risk); overflow-wrap: anywhere">${error}</span>` : null}
        ${fixing && job.total ? html`<div class="bar" style="max-width: 320px"><i style=${`width: ${Math.round((100 * (job.done || 0)) / job.total)}%`}></i></div>` : null}
      </span>
      <span class="w2"><${Pill} tone=${TONE[row.status] || ''}>${row.status_label}<//></span>
      <span class="w3">${row.trust ? html`<${Pill} tone="ver" dot=${false}>${row.trust}<//>` : null}</span>
      <span class="w1">${fixing ? html`<span class="spin"></span>` : row.fixable ? html`
        <button type="button" class=${`btn s ${busy ? 'off' : ''}`} disabled=${busy} onClick=${() => onFix([row.id])}>Fix</button>` : null}</span>
    </div>`;
}

export function PCSetup() {
  const s = useStore();
  const [state, setState] = useState(null);
  const [checking, setChecking] = useState(false);
  const [error, setError] = useState(null);

  const job = s.job && s.job.kind === FIX ? s.job : null;
  const busy = !!s.job && s.job.state === 'running';

  const check = () => {
    setChecking(true);
    setError(null);
    return bridge.call('pcsetup_check')
      .then((result) => { setState(result); refreshState(); })
      .catch((e) => setError(errorText(e)))
      .finally(() => setChecking(false));
  };
  // On opening, and again when a fix has finished (it changes what is installed).
  useEffect(() => { if (!job || job.state !== 'running') check(); }, [job && job.id, job && job.state]);

  const fix = (ids) => {
    setError(null);
    bridge.call('start_job', FIX, { ids }).catch((e) => setError(errorText(e)));
  };

  const rows = state ? state.rows : [];
  const toFix = rows.filter((r) => r.fixable && NEEDS_FIX.includes(r.status));
  const failed = (job && job.state === 'done' && job.result && job.result.failed) || {};
  const host = state ? HOSTS[state.host] || state.host : '';
  const headline = !state ? 'Checking this PC…' : state.all_ok ? 'This PC is ready.'
    : toFix.length ? `${toFix.length} ${toFix.length === 1 ? 'thing needs' : 'things need'} fixing.` : 'Almost ready.';
  return html`
    <div class="row top wrap">
      <div class="col tight grow">
        <span class="eyebrow">— Setup</span>
        <h1 class="h1">${headline}</h1>
        <p class="lede">What this ${host} PC needs to work with a BraX3. Fix downloads a fixed version, checks its
          checksum${' '}and, for files from Brax, its signature, then installs it. Administrator rights are asked for
          one action at a time.</p>
      </div>
      <div class="row">
        <button type="button" class=${`btn ${checking || busy ? 'off' : ''}`} disabled=${checking || busy} onClick=${check}>
          ${checking ? 'Checking…' : 'Check everything'}</button>
        <button type="button" class=${`btn primary ${toFix.length && !busy ? '' : 'off'}`} disabled=${!toFix.length || busy}
          onClick=${() => fix(toFix.map((r) => r.id))}>${toFix.length ? `Fix all (${toFix.length})` : 'Fix all'}</button>
      </div>
    </div>
    ${error ? html`<${Note} tone="risk">${error}<//>` : null}
    ${job && job.state === 'failed' ? html`<${Note} tone="risk" title="The fix stopped.">${job.error}<//>` : null}
    ${job && job.state === 'cancelled' ? html`<${Note} tone="info">The fix was cancelled. Unfinished downloads were deleted.<//>` : null}
    ${state ? html`
      <div class="card pad0">
        <div class="li head">
          <span class="col tight grow"><span class="h3">BraX3 · MediaTek</span>
            <span class="xs t4">${host} · checked ${clock(state.checked)}</span></span>
          <span class="cap w2">Status</span>
          <span class="cap w3">Trust</span>
          <span class="w1"></span>
        </div>
        <div class="list">
          ${rows.map((row) => html`<${Row} key=${row.id} row=${row} job=${job} busy=${busy} error=${failed[row.id]} onFix=${fix} />`)}
        </div>
      </div>
      ${job && job.state === 'running' ? html`
        <div class="row"><span class="spin"></span><span class="grow">Fixing ${job.step || '…'}</span>
          <button type="button" class="btn s" onClick=${() => bridge.call('cancel_job', job.id).catch(() => {})}>Cancel</button></div>` : null}
      ${state.all_ok ? html`
        <${Note} tone="ok" title="Everything this PC needs is in place.">Tools the toolkit installs live in
          <span class="v"> ${state.tools_dir}</span> and never replace your system packages.<//>` : html`
        <p class="sm t4">Downloads come only from <span class="v">download.os-source.co</span> (SP Flash Tool${state.host === 'windows'
          ? ', MediaTek driver' : ''}; signed by Brax) and <span class="v">dl.google.com</span> (ADB & fastboot). Tools go to
          <span class="v"> ${state.tools_dir}</span> and never replace your system packages.</p>`}` : null}`;
}
