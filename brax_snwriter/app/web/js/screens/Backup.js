// Backup & Restore (Backup.dc.html): identity backups and reviewed restores.
// Device image and My data are not part of this build.
import { useEffect, useState } from '../../vendor/hooks.mjs';
import { html } from '../html.js';
import { bridge } from '../bridge.js';
import { useStore } from '../store.js';
import { Note } from '../components/Note.js';
import { Pill } from '../components/Pill.js';
import { Stepper } from '../components/Stepper.js';
import { ConfirmDialog } from '../components/ConfirmDialog.js';

// Must match the step names in app/services/records.py.
const STEPS = {
  'records.backup': ['Enter service mode', 'Read identity', 'Save backup', 'Back to normal'],
  'records.restore': ['Enter service mode', 'Write & read back', 'Restart & verify', 'Back to normal'],
};
const LATER = 'Coming in a later 0.1.0-beta build.';

function when(iso) {
  if (!iso) return '—';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleString(undefined, { day: '2-digit', month: 'short', year: 'numeric', hour: '2-digit', minute: '2-digit' });
}

// The title of a refused job already says nothing was written; the message need not repeat it.
function failure(job) {
  return job.nothing_written ? String(job.error || '').replace(/\s*Nothing was written to the phone\.$/, '') : job.error;
}

function errorText(err) {
  return (err && err.message) || String(err);
}

function JobPanel({ job, onCancel, onDismiss }) {
  const steps = STEPS[job.kind];
  const at = Math.max(0, steps.indexOf(job.step));
  const running = job.state === 'running';
  const current = job.state === 'done' ? steps.length : at;
  const failedAt = job.state === 'failed' || job.state === 'cancelled' ? at : null;
  const result = job.result || {};
  const title = job.kind === 'records.backup' ? 'Identity backup' : 'Identity restore';
  return html`
    <div class="card sel">
      <div class="row"><span class="h3 grow">${title}</span>
        ${running ? html`<span class="spin"></span>` : null}</div>
      <${Stepper} steps=${steps} current=${current} failedAt=${failedAt} />
      ${running && job.step === 'Enter service mode' ? html`
        <span class="sm t4">If the activity log asks you to restart the phone, do it now. The phone is caught as it starts.</span>` : null}
      ${job.state === 'failed' ? html`
        <${Note} tone="risk" title=${job.nothing_written ? 'Stopped. Nothing was written to the phone.' : 'Stopped.'}>${failure(job)}${job.recovery_required
          ? ' The phone may have been changed; keep the backups and resolve it on the Recovery screen.' : ''}<//>` : null}
      ${job.state === 'cancelled' ? html`<${Note} tone="warn" title="Cancelled.">${job.recovery_required
        ? 'A write may have started; resolve it on the Recovery screen.' : 'Nothing on the phone was changed.'}<//>` : null}
      ${job.state === 'done' && result.cancelled ? html`<${Note} tone="info" title="Cancelled before writing.">Nothing on the phone was changed.<//>` : null}
      ${job.state === 'done' && !result.cancelled ? html`
        <${Note} tone="ok" title=${job.kind === 'records.backup' ? 'Backup saved.' : 'Restore finished.'}>
          ${result.message || 'No phone records were changed.'}
          ${(result.initialized_blank || []).length
            ? ` Initialised the empty IMEI record for SIM ${result.initialized_blank.join(' and SIM ')}.` : ''}
          ${result.normal_confirmed === false ? ' Check that the phone has started normally.' : ''}<//>` : null}
      <div class="row">
        ${running ? html`<button type="button" class="btn ghost s" onClick=${onCancel}>Cancel</button>` : html`
          <button type="button" class="btn s" onClick=${onDismiss}>Done</button>`}
      </div>
    </div>`;
}

function LaterCard({ level, title, text }) {
  return html`
    <div class="card flat">
      <div class="row"><span class="cap grow">${level}</span><${Pill}>Not available<//></div>
      <h2 class="h2">${title}</h2>
      <p class="sm">${text}</p>
      <span class="sp"></span>
      <span class="sm t4">${LATER}</span>
    </div>`;
}

function IdentityCard({ support, latest, busy, onBackup, onRestore }) {
  return html`
    <div class="card">
      <div class="row"><span class="cap grow">Level 1</span>
        ${latest ? html`<${Pill} tone=${latest.verified ? 'ok' : 'risk'}>${latest.verified ? 'Verified' : 'Checksum mismatch'}<//>`
          : html`<${Pill} tone="warn">Not backed up<//>`}</div>
      <h2 class="h2">Identity</h2>
      <p class="sm">The phone's IMEIs, read in service mode and saved on this PC. Reading changes nothing on the phone.</p>
      <dl class="kv sm" style="margin: 0">
        <span class="k">Last</span><span class="t1">${latest ? when(latest.created) : 'Never for this phone'}</span>
      </dl>
      <span class="sp"></span>
      ${support && !support.supported ? html`<${Note} tone="info">${support.reason}<//>` : null}
      ${support && support.supported ? html`
        ${support.restart_needed ? html`<span class="xs t4">You will be asked to restart the phone: it enters service mode only while starting.</span>` : null}
        <div class="row">
          <button type="button" class=${`btn s ${busy ? 'off' : ''}`} disabled=${busy} onClick=${onBackup}>Back up now</button>
          <button type="button" class="btn ghost s" onClick=${onRestore}>Restore →</button>
        </div>` : null}
    </div>`;
}

function History({ records, onRestore }) {
  if (!records.length) return html`<${Note} tone="info">No identity backups on this PC yet.<//>`;
  return html`
    <div class="card pad0">
      <div class="li head"><span class="cap w3">Date</span><span class="cap grow">Type · device</span><span class="cap w2">Verification</span><span class="w3"></span></div>
      <div class="list">
        ${records.map((r) => html`
          <div class="li" key=${r.id}>
            <span class="w3 t1">${when(r.created)}</span>
            <span class="col tight grow"><span class="h3">Identity</span><span class="xs t4">BraX3 · <span class="v">${r.serial || 'unknown'}</span></span></span>
            <span class="w2"><${Pill} tone=${r.verified ? 'ok' : 'risk'}>${r.verified ? 'Checksum OK' : 'Checksum mismatch'}<//></span>
            <span class="w3 row" style="gap: 6px">
              <button type="button" class="btn ghost s" onClick=${() => bridge.call('open_folder', `snapshots/${r.id}`).catch(() => {})}>Open folder</button>
              ${r.verified ? html`<button type="button" class="btn ghost s" onClick=${() => onRestore(r.id)}>Restore</button>` : null}
            </span>
          </div>`)}
      </div>
    </div>`;
}

function PlanRows({ plan }) {
  return html`
    <div class="col" style="gap: 8px">
      ${plan.restore.map((i) => html`
        <div class="row top"><${Pill} tone="ok" className="w2">Restored<//><span class="grow">${i.label}: <span class="v">${i.value}</span></span></div>`)}
      ${plan.skip.map((i) => html`
        <div class="row top"><${Pill} className="w2">Skipped<//><span class="grow">${i.label} — ${i.reason}</span></div>`)}
      ${plan.restore.some((i) => i.field === 'imei1' || i.field === 'imei2') ? html`
        <div class="row top"><${Pill} tone="info" className="w2">Initialise<//><span class="grow">If an IMEI record on the phone is empty, it is initialised with the value from the backup. The activity log and the result name each record initialised.</span></div>` : null}
      <div class="row top"><${Pill} className="w2">Kept<//><span class="grow">Everything else on the phone, including your data, is not touched</span></div>
      ${plan.restore.length ? html`
        <div class="row top"><${Pill} tone="info" className="w2">First<//><span class="grow">The phone's current IMEI records are saved before anything is written</span></div>` : null}
    </div>`;
}

function Restore({ records, device, support, recovery, busy, recordId, setRecordId, onStart }) {
  const [includeIdentity, setIncludeIdentity] = useState(false);
  const [legal, setLegal] = useState(false);
  const [plan, setPlan] = useState(null);
  const [error, setError] = useState(null);
  const [confirming, setConfirming] = useState(false);
  const usable = records.filter((r) => r.verified);

  useEffect(() => {
    setPlan(null);
    setError(null);
    if (!recordId || !support || !support.supported) return;
    let live = true;
    bridge.call('records_restore_plan', recordId, includeIdentity)
      .then((p) => { if (live) setPlan(p); })
      .catch((e) => { if (live) setError(errorText(e)); });
    return () => { live = false; };
  }, [recordId, includeIdentity, device && device.serial, support && support.supported]);

  if (!usable.length) return html`<${Note} tone="info">There is no verified identity backup to restore from yet.<//>`;
  if (support && !support.supported) return html`<${Note} tone="info" title="Restore is not available for this phone.">${support.reason}<//>`;

  const pickRecord = (id) => { setRecordId(id); setIncludeIdentity(false); setLegal(false); };
  const ready = plan && plan.restore.length && (!plan.needs_legal_ack || legal) && !busy && !recovery;

  return html`
    <div class="grid2">
      <div class="col">
        <div class="card">
          <span class="cap">Restore from</span>
          <div class="col" style="gap: 8px">
            ${usable.map((r) => html`
              <label class="chk" key=${r.id}>
                <input type="radio" name="backup" checked=${r.id === recordId} onChange=${() => pickRecord(r.id)} />
                <span>Identity · ${when(r.created)} · from <span class="v">${r.serial || 'unknown'}</span></span>
              </label>`)}
          </div>
          <span class="cap">Restore to</span>
          <div class="row"><span class="col tight grow"><span class="h3">BraX3 · connected</span>
            <span class="xs">Serial <span class="v">${device ? device.serial : '—'}</span></span></span>
            ${plan ? html`<${Pill} tone=${plan.same_serial ? 'ok' : 'warn'}>${plan.same_serial ? 'Serial matches' : 'Serial differs'}<//>` : null}
          </div>
        </div>
        ${plan && !plan.same_serial ? html`
          <${Note} tone="warn" title="This backup came from a different phone.">
            A backup can be restored to any BraX3. Identity is left out by default, so this phone keeps its own IMEIs.<//>
          <label class="chk"><input type="checkbox" checked=${includeIdentity}
            onChange=${() => { setIncludeIdentity(!includeIdentity); setLegal(false); }} />
            <span>Also copy identity from the backup</span></label>` : null}
        ${plan && plan.needs_legal_ack ? html`
          <${Note} tone="legal" title="Legal notice." extra=${html`
            <label class="chk"><input type="checkbox" checked=${legal} onChange=${() => setLegal(!legal)} />
              <span>I own both phones and I am allowed to do this where I live.</span></label>`}>
            Changing an IMEI to a value not assigned to this phone is illegal in many countries. Use your own IMEIs from your backups.<//>` : null}
      </div>
      <div class="card">
        <span class="cap">Review — before anything is written</span>
        ${error ? html`<${Note} tone="risk">${error}<//>` : null}
        ${!plan && !error ? html`<span class="sm t4">${recordId ? 'Checking the backup…' : 'Choose a backup.'}</span>` : null}
        ${plan ? html`<${PlanRows} plan=${plan} />` : null}
        ${plan && !plan.restore.length ? html`
          <${Note} tone="info" title="Nothing to restore.">Every value in this backup is left out for this phone, so nothing would be written.<//>` : null}
        ${recovery ? html`<${Note} tone="risk">A previous write did not finish. Resolve it on the Recovery screen first.<//>` : null}
        <hr class="hr" />
        <span class="xs t4">Next: a typed confirmation, then write and read back, then the phone restarts and the values are checked again (Restart & verify).</span>
        <div class="row">
          <button type="button" class=${`btn primary ${ready ? '' : 'off'}`} disabled=${!ready} onClick=${() => setConfirming(true)}>Restore…</button>
        </div>
      </div>
      ${confirming ? html`
        <${ConfirmDialog} eyebrow="— Confirm restore" title="Restore identity to this phone?" word="RESTORE"
          actionLabel="Restore" danger=${true}
          rows=${[
            { tone: 'ok', label: 'Changes', text: plan.restore.map((i) => `${i.label}: ${i.value}`).join(' · ') },
            { tone: '', label: 'Kept', text: 'Everything else on the phone, including your data' },
          ]}
          onCancel=${() => setConfirming(false)}
          onConfirm=${() => {
            setConfirming(false);
            onStart({ record_id: recordId, include_identity: includeIdentity, legal_ack: legal, serial: device && device.serial });
          }}>
          <span class="sm">The phone restarts into service mode${support.restart_needed ? ' (you restart it when asked)' : ''}, the IMEIs are written and read back, then the phone restarts again and they are checked once more.</span>
        <//>` : null}
    </div>`;
}

export function Backup() {
  const s = useStore();
  const [view, setView] = useState('overview');
  const [records, setRecords] = useState([]);
  const [support, setSupport] = useState(null);
  const [recordId, setRecordId] = useState(null);
  const [error, setError] = useState(null);
  const [dismissed, setDismissed] = useState(null);
  const job = s.job && STEPS[s.job.kind] ? s.job : null;
  const busy = !!(s.job && s.job.state === 'running');
  const serial = s.device ? s.device.serial : null;

  const refresh = () => {
    bridge.call('records_list').then(setRecords).catch((e) => setError(errorText(e)));
    bridge.call('records_support').then(setSupport).catch((e) => setError(errorText(e)));
  };
  useEffect(refresh, [serial, s.device && s.device.supported, job && job.state]);

  const latest = records.find((r) => r.serial === serial) || null;
  const start = (kind, params) => {
    setError(null);
    bridge.call('start_job', kind, params).catch((e) => setError(errorText(e)));
  };
  const toRestore = (id) => {
    setRecordId(id || (latest && latest.verified ? latest.id : (records.find((r) => r.verified) || {}).id) || null);
    setView('restore');
  };
  const tab = (id, label) => html`
    <button type="button" class=${view === id ? 'on' : ''} onClick=${() => (id === 'restore' ? toRestore(recordId) : setView(id))}>${label}</button>`;

  return html`
    <div class="row top wrap">
      <div class="col tight grow">
        <span class="eyebrow">— Backup & Restore</span>
        <h1 class="h1">Three levels. Each one restores on its own.</h1>
      </div>
      <div class="seg" role="group" aria-label="View">
        ${tab('overview', 'Backups')}${tab('history', 'History')}${tab('restore', 'Restore')}
      </div>
    </div>
    ${error ? html`<${Note} tone="risk">${error}<//>` : null}
    ${job && dismissed !== job.id ? html`
      <${JobPanel} job=${job} onCancel=${() => bridge.call('cancel_job', job.id).catch(() => {})}
        onDismiss=${() => setDismissed(job.id)} />` : null}
    ${view === 'overview' ? html`
      <div class="grid3">
        <${IdentityCard} support=${support} latest=${latest} busy=${busy}
          onBackup=${() => start('records.backup', {})} onRestore=${() => toRestore(null)} />
        <${LaterCard} level="Level 2" title="Device image"
          text="Every partition except your data, read through the Flash connection. Restores a phone that no longer starts." />
        <${LaterCard} level="Level 3" title="My data"
          text="Photos, downloads, documents and shared storage, copied file by file, plus a list of installed apps." />
      </div>
      <p class="sm t4">Backups are write-once: each run gets its own timestamped folder under <span class="v">snapshots/</span> in the toolkit's data folder and is never overwritten.</p>` : null}
    ${view === 'history' ? html`<${History} records=${records} onRestore=${toRestore} />` : null}
    ${view === 'restore' ? html`
      <${Restore} records=${records} device=${s.device} support=${support} recovery=${s.recovery} busy=${busy}
        recordId=${recordId} setRecordId=${setRecordId} onStart=${(p) => start('records.restore', p)} />` : null}`;
}
