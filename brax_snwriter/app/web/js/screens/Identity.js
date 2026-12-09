// Identity (Identity.dc.html, without the Expert parts): prepare in service mode, edit the values
// (prefilled from this phone's backup), review, type WRITE, write & read back, restart & verify.
// The prepared phone, port and profile stay in Python; this screen only sends values.
// On iodéOS (records_support().method === 'adb') there is no service mode: the screen shows the
// identity read over USB debugging instead, read-only, and never calls identity_status/identity_review.
import { useEffect, useState } from '../../vendor/hooks.mjs';
import { html } from '../html.js';
import { bridge } from '../bridge.js';
import { useStore } from '../store.js';
import { errorText, failure, when } from '../format.js';
import { Note } from '../components/Note.js';
import { RouteLink } from '../components/RouteLink.js';
import { Pill } from '../components/Pill.js';
import { Stepper } from '../components/Stepper.js';
import { ConfirmDialog } from '../components/ConfirmDialog.js';
import { RestartHint } from '../components/RestartHint.js';
import { PendingVerify } from '../components/PendingVerify.js';

const STEPS = ['Prepare', 'Values', 'Review', 'Confirm', 'Write & read back', 'Restart & verify'];
// Must match the step names in app/services/identity.py.
const JOB_STEPS = {
  'identity.prepare': ['Enter service mode', 'Read identity'],
  'identity.write': ['Check phone', 'Write & read back'],
  'identity.verify': ['Leave service mode', 'Enter service mode', 'Read back', 'Back to normal'],
  'identity.leave': ['Back to normal'],
};
const JOB_TITLES = {
  'identity.prepare': 'Preparing the phone',
  'identity.write': 'Writing and reading back',
  'identity.verify': 'Restarting and verifying',
  'identity.leave': 'Leaving service mode',
};
const LABELS = {
  imei1: 'IMEI · SIM 1', imei2: 'IMEI · SIM 2', serial: 'Serial number', bluetooth: 'Bluetooth MAC', wifi: 'Wi-Fi MAC',
};
const LEGAL = 'Changing an IMEI to a value not assigned to this phone is illegal in many countries. Use your own IMEIs from your backups.';
const CONFIRM_WORD = 'WRITE';

function baseName(path) {
  return String(path || '').split(/[\\/]/).filter(Boolean).pop() || '';
}

function families(fields) {
  const names = [];
  if (fields.some((f) => f.startsWith('imei'))) names.push('IMEI');
  if (fields.includes('serial')) names.push('serial number');
  if (fields.includes('bluetooth')) names.push('MAC addresses');
  return names.join(', ');
}

function prefill(prepared, written) {
  if (written) return { ...written.values };
  const backup = (prepared.backup && prepared.backup.values) || {};
  const values = {};
  for (const f of prepared.fields) values[f] = backup[f] || prepared.current[f] || '';
  return values;
}

function JobPanel({ job, onCancel, onDismiss }) {
  const steps = JOB_STEPS[job.kind];
  const at = Math.max(0, steps.indexOf(job.step));
  const running = job.state === 'running';
  const failedAt = job.state === 'failed' || job.state === 'cancelled' ? at : null;
  return html`
    <div class="card sel">
      <div class="row"><span class="h3 grow">${JOB_TITLES[job.kind]}</span>
        ${running ? html`<span class="spin"></span>` : null}</div>
      <${Stepper} steps=${steps} current=${job.state === 'done' ? steps.length : at} failedAt=${failedAt} />
      ${running && (job.awaiting_restart || job.awaiting_unlock) ? html`<${RestartHint} job=${job} />` : null}
      ${job.state === 'failed' ? html`
        <${Note} tone="risk" title=${job.nothing_written ? 'Stopped. Nothing was written to the phone.' : 'Stopped.'}>
          ${failure(job)}${!job.recovery_required ? '' : job.kind === 'identity.verify'
            ? ' The written values are not verified; keep the backups and resolve it on the Recovery screen.'
            : ' The phone may have been changed; keep the backups and resolve it on the Recovery screen.'}<//>` : null}
      ${job.state === 'done' && job.kind === 'identity.leave' ? html`
        <${Note} tone="ok" title="The phone left service mode.">${job.result.written_unverified
          ? 'The written values are still unverified: run Restart & verify.' : 'Nothing was written.'}${job.result.normal_confirmed === false
          ? ' Check on the phone screen that it starts normally.' : ''}<//>` : null}
      ${job.state === 'cancelled' ? html`<${Note} tone="warn" title="Cancelled.">${job.recovery_required
        ? 'A write may have started; resolve it on the Recovery screen.' : 'Nothing on the phone was changed.'}<//>` : null}
      <div class="row">
        ${running ? html`<button type="button" class="btn ghost s" onClick=${onCancel}>Cancel</button>` : html`
          <button type="button" class="btn s" onClick=${onDismiss}>Close</button>`}
      </div>
    </div>`;
}

function PrepareView({ status, busy, recovery, onPrepare }) {
  if (status && !status.supported) {
    return html`<${Note} tone="info" title="Identity can't be changed on this phone.">${status.reason}<//>`;
  }
  const manual = status && status.restart_needed;
  const ready = status && status.supported && !busy && !recovery;
  return html`
    <${Note} tone="info" title="Identity records are read and written in service mode.">
      The toolkit switches the phone for you. Nothing is written during the switch or while reading.<//>
    <div class="grid2">
      <div class="card">
        <span class="cap">How the switch works</span>
        ${manual ? html`
          <div class="row top"><span class="chip q">1</span><span class="grow">When asked, restart the phone yourself. Ubuntu Touch enters service mode only while it starts; you have 2 minutes.</span></div>` : html`
          <div class="row top"><span class="chip q">1</span><span class="grow">The toolkit restarts the phone. The screen goes dark and stays dark: service mode shows nothing.</span></div>`}
        <div class="row top"><span class="chip q">2</span><span class="grow">Leave the cable in. The phone reappears on a service port and its identity is read.</span></div>
        <div class="row top"><span class="chip q">3</span><span class="grow">You check and review the values. Nothing is written before you type ${CONFIRM_WORD}.</span></div>
      </div>
      <div class="card" style="align-items: center; justify-content: center; text-align: center; gap: 14px">
        <div class="row" style="gap: 10px"><${Pill} tone="ok">Normal<//>
          <svg class="ic" viewBox="0 0 24 24" aria-hidden="true"><path d="M5 12h14M13 6l6 6-6 6"/></svg>
          <${Pill} tone="ver">Service · META<//></div>
        ${recovery ? html`<${Note} tone="risk">A previous write did not finish. Resolve it on the Recovery screen first.<//>` : null}
        <button type="button" class=${`btn primary ${ready ? '' : 'off'}`} disabled=${!ready} onClick=${onPrepare}>
          Switch to service mode</button>
      </div>
    </div>`;
}

function fieldState(field, review, backup) {
  if (!review) return { cls: '', tone: 't4', msg: '' };
  if (review.errors[field]) return { cls: 'bad', tone: 'c-risk', msg: review.errors[field] };
  if (review.differs_from_backup.includes(field)) return { cls: '', tone: 'c-warn', msg: 'Valid · differs from backup' };
  if (backup && backup[field]) return { cls: 'good', tone: 'c-ok', msg: 'Valid · equals backup' };
  return { cls: 'good', tone: 'c-ok', msg: 'Valid' };
}

function ValuesView({ prepared, values, review, busy, onChange, onReview, onReadAgain, onLeave, onDiscard }) {
  const backup = prepared.backup;
  const backupValues = (backup && backup.values) || {};
  const differs = review ? review.differs_from_backup : [];
  const ready = review && !Object.keys(review.errors).length && review.changes.length && !busy;
  return html`
    <div class="grid2">
      <div class="card">
        <div class="row"><span class="cap grow">Values to write</span>
          <${Pill} tone=${!backup ? 'warn' : differs.length ? 'warn' : 'ok'} dot=${false}>
            ${!backup ? 'No backup' : differs.length ? 'Edited' : 'From my backup'}<//></div>
        ${prepared.fields.map((f) => {
          const st = fieldState(f, review, backupValues);
          return html`
            <div class="col tight" key=${f}>
              <div class="row">
                <label class="lbl w2" style="margin: 0" for=${`id-${f}`}>${LABELS[f]}</label>
                <input id=${`id-${f}`} class=${`input grow ${st.cls}`} value=${values[f] || ''} autocomplete="off"
                  spellcheck="false" onInput=${(e) => onChange(f, e.currentTarget.value)} />
              </div>
              <div class="row xs">
                <span class="w2"></span>
                <span class="grow t4">On the phone: <span class="v">${prepared.current[f] || 'empty'}</span>
                  ${backup ? html` · Backup: <span class="v">${backupValues[f] || 'empty'}</span>` : null}</span>
                <span class=${st.tone}>${st.msg}</span>
              </div>
            </div>`;
        })}
        <p class="xs t4">${backup
          ? `Prefilled from this phone's backup of ${when(backup.created)}.`
          : 'There is no backup of this phone on this PC, so the values read from the phone are shown.'}</p>
      </div>
      <div class="col">
        ${backup && !differs.length ? html`
          <${Note} tone="ok" title="These are this phone's own values.">
            Everything equals the backup taken from serial <span class="v">${prepared.device.serial}</span>.<//>` : null}
        ${differs.length ? html`
          <${Note} tone="risk" title=${differs.length === 1 ? `${LABELS[differs[0]]} differs from this phone's backup.`
            : `${differs.length} values differ from this phone's backup.`}>
            A wrong IMEI can get the phone blocked by networks.<//>` : null}
        ${!backup ? html`
          <${Note} tone="warn" title="No backup of this phone.">Back up the identity on the Backup & Restore screen first
            if you can. Changing an IMEI then needs the legal acknowledgment.<//>` : null}
        ${review && !Object.keys(review.errors).length && !review.changes.length ? html`
          <${Note} tone="info" title="Nothing to write.">The phone already has these values.<//>` : null}
        <div class="card flat" style="gap: 8px">
          <span class="cap">Before the write</span>
          <div class="row"><span class="dot ok"></span><span class="grow">Phone <span class="v">${prepared.device.serial}</span> is in service mode on <span class="v">${prepared.port}</span></span></div>
          <div class="row"><span class="dot ok"></span><span class="grow">Its firmware profile allows changes to: ${families(prepared.fields)}</span></div>
          <div class="row"><span class="dot ok"></span><span class="grow">The phone's current records are saved before anything is written</span></div>
        </div>
        <div class="row"><span class="sp"></span>
          <button type="button" class=${`btn primary ${ready ? '' : 'off'}`} disabled=${!ready} onClick=${onReview}>Review →</button>
        </div>
        <div class="row wrap" style="gap: 6px">
          <button type="button" class=${`btn ghost s ${busy ? 'off' : ''}`} disabled=${busy} onClick=${onReadAgain}>Read again</button>
          <button type="button" class=${`btn ghost s ${busy ? 'off' : ''}`} disabled=${busy} onClick=${onLeave}>Leave service mode</button>
          <button type="button" class=${`btn ghost s ${busy ? 'off' : ''}`} disabled=${busy} onClick=${onDiscard}
            title="Forget this session without touching the phone. If it is still in service mode, hold the power button to restart it.">Forget session</button>
        </div>
        <span class="xs t4">Forget session drops this session without touching the phone. If the phone is still in service mode, hold the power button to restart it.</span>
      </div>
    </div>`;
}

function ChangeRows({ review }) {
  return html`
    <div class="col" style="gap: 8px">
      ${review.changes.map((c) => html`
        <div class="row top" key=${c.field}>
          <${Pill} tone=${c.initialize ? 'info' : 'warn'} className="w2">${c.initialize ? 'Initialise' : 'Change'}<//>
          <span class="grow">${c.label}: ${c.initialize ? '' : html`<span class="v">${c.from || 'empty'}</span> → `}<span class="v">${c.to}</span></span>
        </div>`)}
      <div class="row top"><${Pill} className="w2">Kept<//><span class="grow">Every other record and all your data</span></div>
      <div class="row top"><${Pill} tone="info" className="w2">First<//><span class="grow">The phone's current records are saved before anything is written</span></div>
    </div>`;
}

function LegalAck({ legal, onToggle }) {
  return html`
    <${Note} tone="legal" title="Legal notice." extra=${html`
      <label class="chk"><input type="checkbox" checked=${legal} onChange=${onToggle} />
        <span>These identifiers are assigned to this phone, or I am legally allowed to write them.</span></label>`}>
      ${LEGAL}<//>`;
}

function ReviewView({ prepared, review, legal, busy, recovery, onToggleLegal, onBack, onWrite }) {
  const ready = review && review.changes.length && !Object.keys(review.errors).length
    && (!review.needs_legal_ack || legal) && !busy && !recovery;
  return html`
    <div class="grid2">
      <div class="card">
        <span class="cap">Review — before anything is written</span>
        <${ChangeRows} review=${review} />
        <hr class="hr" />
        <span class="xs t4">Next: type ${CONFIRM_WORD} to confirm. The values are written to <span class="v">${prepared.device.serial}</span> and
          read back, then the phone restarts and they are checked again (Restart & verify).</span>
      </div>
      <div class="col">
        ${review.needs_legal_ack ? html`<${LegalAck} legal=${legal} onToggle=${onToggleLegal} />` : null}
        ${recovery ? html`<${Note} tone="risk">A previous write did not finish. Resolve it on the Recovery screen first.<//>` : null}
        <div class="row">
          <button type="button" class="btn ghost" onClick=${onBack}>← Edit values</button>
          <span class="sp"></span>
          <button type="button" class=${`btn primary ${ready ? '' : 'off'}`} disabled=${!ready} onClick=${onWrite}>Write…</button>
        </div>
      </div>
    </div>`;
}

function VerifyView({ prepared, written, review, legal, busy, recovery, onToggleLegal, onVerify, onLeave }) {
  const needsAck = review && review.needs_legal_ack;
  const ready = review && (!needsAck || legal) && !busy && !recovery;
  return html`
    <div class="grid2">
      <div class="card">
        <span class="cap">Written and read back</span>
        <dl class="kv" style="margin: 0">
          ${Object.keys(written.values).map((f) => html`
            <span class="k">${LABELS[f]}</span><span><span class="v">${written.values[f]}</span> · matched</span>`)}
        </dl>
        <span class="sm">The values matched when read back in service mode. They are checked once more after a restart, because a phone can drop a write it never saved.</span>
      </div>
      <div class="col">
        ${prepared.restart_needed ? html`
          <${Note} tone="info" title="You restart the phone.">The phone leaves service mode first. When asked, restart the
            phone yourself within 2 minutes so it can be caught in service mode again.<//>` : null}
        ${needsAck ? html`<${LegalAck} legal=${legal} onToggle=${onToggleLegal} />` : null}
        ${recovery ? html`<${Note} tone="risk">A previous write did not finish. Resolve it on the Recovery screen first.<//>` : null}
        <div class="row">
          ${prepared.in_meta ? html`<button type="button" class=${`btn ghost ${busy ? 'off' : ''}`} disabled=${busy}
            onClick=${onLeave}>Leave service mode</button>` : null}
          <span class="sp"></span>
          <button type="button" class=${`btn primary ${ready ? '' : 'off'}`} disabled=${!ready} onClick=${onVerify}>Restart & verify</button>
        </div>
      </div>
    </div>`;
}

function DoneView({ result, onDone }) {
  const record = baseName(result.record);
  return html`
    <${Note} tone="ok" title="Identity written and verified.">The values read back the same after the restart.
      ${result.normal_confirmed === false
        ? " The return to normal mode can't be confirmed automatically on Ubuntu Touch: check that the phone starts normally."
        : ' The phone restarted into normal mode.'}<//>
    <div class="grid2">
      <div class="card"><span class="cap">Evidence</span>
        <dl class="kv" style="margin: 0">
          ${Object.keys(result.values || {}).map((f) => html`
            <span class="k">${LABELS[f]}</span><span><span class="v">${result.values[f]}</span> · matched after restart</span>`)}
        </dl></div>
      <div class="card"><span class="cap">Record</span>
        <span class="v" style="white-space: normal; overflow-wrap: anywhere; align-self: flex-start">guided-sessions/${record}</span>
        <span class="sm">Holds the values before and after, and the backup taken before the write.</span>
        <span class="sp"></span>
        <div class="row">
          <button type="button" class="btn primary" onClick=${onDone}>Done</button>
          <button type="button" class="btn" onClick=${() => bridge.call('open_folder', `guided-sessions/${record}`).catch(() => {})}>Open folder</button>
        </div></div>
    </div>`;
}

// Must match ADB_BACKUP_STEPS in app/services/records.py.
const ADB_STEPS = ['Read identity', 'Save backup'];
const IODEOS_NOTE = 'Writing identity is not available on iodéOS: it has no service mode. Keep this backup safe.';

function IodeosIdentity() {
  const s = useStore();
  const [latest, setLatest] = useState(undefined);
  const [error, setError] = useState(null);
  const [dismissed, setDismissed] = useState(null);
  const job = s.job && s.job.kind === 'records.backup' ? s.job : null;
  const busy = !!(s.job && s.job.state === 'running');
  const serial = s.device ? s.device.serial : null;

  useEffect(() => {
    let live = true;
    bridge.call('latest_identity', serial)
      .then((r) => { if (live) setLatest(r || null); })
      .catch((e) => { if (live) { setLatest(null); setError(errorText(e)); } });
    return () => { live = false; };
  }, [serial, job && job.state]);

  const read = () => {
    setError(null);
    bridge.call('start_job', 'records.backup', {}).catch((e) => setError(errorText(e)));
  };
  const showJob = job && dismissed !== job.id;
  const at = job ? Math.max(0, ADB_STEPS.indexOf(job.step)) : 0;
  const running = job && job.state === 'running';
  const values = latest && latest.values ? latest.values : {};

  return html`
    <div class="col tight">
      <span class="eyebrow">— Write Identity</span>
      <h1 class="h1">Identity on iodéOS (read-only)</h1>
    </div>
    ${error ? html`<${Note} tone="risk">${error}<//>` : null}
    ${showJob ? html`
      <div class="card sel">
        <div class="row"><span class="h3 grow">Reading identity</span>${running ? html`<span class="spin"></span>` : null}</div>
        <${Stepper} steps=${ADB_STEPS} current=${job.state === 'done' ? ADB_STEPS.length : at}
          failedAt=${job.state === 'failed' || job.state === 'cancelled' ? at : null} />
        ${job.state === 'failed' ? html`<${Note} tone="risk" title="Stopped. Nothing was written to the phone.">${failure(job)}<//>` : null}
        ${job.state === 'cancelled' ? html`<${Note} tone="warn" title="Cancelled.">Nothing on the phone was changed.<//>` : null}
        ${job.state === 'done' ? html`<${Note} tone="ok" title="Backup saved.">The identity was read over USB debugging and saved on this PC.<//>` : null}
        <div class="row">
          ${running ? html`<button type="button" class="btn ghost s" onClick=${() => bridge.call('cancel_job', job.id).catch(() => {})}>Cancel</button>`
            : html`<button type="button" class="btn s" onClick=${() => setDismissed(job.id)}>Close</button>`}
        </div>
      </div>` : null}
    <div class="grid2">
      <div class="card">
        <div class="row"><span class="cap grow">Latest backup of this phone</span>
          ${latest ? html`<${Pill} tone=${latest.verified ? 'ok' : 'risk'}>${latest.verified ? 'Verified' : 'Checksum mismatch'}<//>`
            : latest === null ? html`<${Pill} tone="warn">Not backed up<//>` : null}</div>
        ${latest === undefined ? html`<span class="sm t4">Loading…</span>` : null}
        ${latest === null ? html`<span class="sm">There is no identity backup of this phone on this PC yet.</span>` : null}
        ${latest ? html`
          <dl class="kv" style="margin: 0">
            ${Object.keys(values).map((k) => html`<span class="k">${k}</span><span><span class="v">${values[k]}</span></span>`)}
            <span class="k">Saved</span><span class="t1">${when(latest.created)}</span>
          </dl>` : null}
        <span class="sp"></span>
        <div class="row wrap">
          <button type="button" class=${`btn ${latest ? 'ghost' : 'primary'} s ${busy ? 'off' : ''}`} disabled=${busy} onClick=${read}>
            Read identity now</button>
          ${latest ? html`<button type="button" class="btn ghost s"
            onClick=${() => bridge.call('open_folder', `snapshots/${latest.id}`).catch(() => {})}>Open folder</button>` : null}
        </div>
      </div>
      <div class="col">
        <${Note} tone="info" title="Read-only.">${IODEOS_NOTE}<//>
        <span class="xs t4">Reading uses USB debugging; the phone does not restart. Each read is saved as a new backup.</span>
        <div class="card flat">
          <span class="cap">If the identity must be restored or changed</span>
          <span class="sm">Usually it does not: installing iodéOS or Ubuntu Touch keeps the IMEIs, serial and MAC
            addresses. When they are lost or wrong, go through Ubuntu Touch, which has a service mode:</span>
          <div class="row top"><span class="chip q">1</span><span class="grow">Install Ubuntu Touch on this phone. Your files are erased: copy them off the phone first.</span></div>
          <div class="row top"><span class="chip q">2</span><span class="grow">On Ubuntu Touch, restore your identity backup in Backup & Restore, or enter the values in Write Identity.</span></div>
          <div class="row top"><span class="chip q">3</span><span class="grow">Install iodéOS again. The identity written in step 2 is kept.</span></div>
          <div class="row wrap">
            <${RouteLink} to="install" className="btn s">Open Install OS<//>
            <${RouteLink} to="backup" className="btn ghost s">Open Backup & Restore<//>
          </div>
        </div>
      </div>
    </div>`;
}

/** Identity: the read-only iodéOS view, or the service mode write flow. */
export function Identity() {
  const s = useStore();
  const [support, setSupport] = useState(undefined);
  const serial = s.device ? s.device.serial : null;
  useEffect(() => {
    let live = true;
    bridge.call('records_support')
      .then((r) => { if (live) setSupport(r || null); })
      .catch(() => { if (live) setSupport(null); });
    return () => { live = false; };
  }, [serial, s.device && s.device.supported, s.device && s.device.profile]);
  if (support === undefined) return html`<span class="sm t4">Loading…</span>`;
  if (support && support.method === 'adb') return html`<${IodeosIdentity} />`;
  return html`<${MetaIdentity} />`;
}

function MetaIdentity() {
  const s = useStore();
  const [status, setStatus] = useState(null);
  const [values, setValues] = useState({});
  const [review, setReview] = useState(null);
  const [legal, setLegal] = useState(false);
  const [stage, setStage] = useState('values');
  const [confirming, setConfirming] = useState(false);
  const [confirmPrepare, setConfirmPrepare] = useState(false); // ask before the phone is restarted
  const [error, setError] = useState(null);
  const [dismissed, setDismissed] = useState(null);
  const [reloads, setReloads] = useState(0);
  const job = s.job && JOB_STEPS[s.job.kind] ? s.job : null;
  const busy = !!(s.job && s.job.state === 'running');
  const serial = s.device ? s.device.serial : null;
  const prepared = status && status.prepared;
  const written = status && status.written;
  const session = prepared ? `${prepared.device.serial}|${prepared.port}|${JSON.stringify(prepared.current)}|${!!written}` : null;

  useEffect(() => {
    bridge.call('identity_status').then(setStatus).catch((e) => setError(errorText(e)));
  }, [serial, s.device && s.device.supported, job && job.state, reloads]);

  useEffect(() => {
    if (!prepared) return;
    setValues(prefill(prepared, written));
    setStage('values');
    if (!written) setLegal(false); // the acknowledgment given for the write also covers its verify
  }, [session]);

  useEffect(() => {
    setReview(null);
    if (!prepared) return;
    let live = true;
    bridge.call('identity_review', values)
      .then((r) => { if (live) setReview(r); })
      .catch((e) => { if (live) setError(errorText(e)); });
    return () => { live = false; };
  }, [values, session]);

  const start = (kind, params) => {
    setError(null);
    bridge.call('start_job', kind, params).catch((e) => setError(errorText(e)));
  };
  const change = (field, value) => {
    setValues({ ...values, [field]: value });
    setLegal(false);
  };
  const params = () => ({ values, legal_ack: legal, confirm: CONFIRM_WORD });

  const verified = job && job.kind === 'identity.verify' && job.state === 'done' && dismissed !== job.id;
  const writing = job && job.kind === 'identity.write' && job.state === 'running';
  let at;
  let title;
  if (verified) [at, title] = [STEPS.length, 'Done.'];
  else if (!prepared) [at, title] = [0, 'Switch the phone to service mode.'];
  else if (written) [at, title] = [5, 'Restart and check.'];
  else if (writing) [at, title] = [4, 'Writing identity records.'];
  else if (confirming) [at, title] = [3, 'Confirm the write.'];
  else if (stage === 'review') [at, title] = [2, 'Review what will be written.'];
  else [at, title] = [1, 'Check the values to write.'];
  const showJob = job && dismissed !== job.id
    && (job.state !== 'done' || job.kind === 'identity.leave' || (job.result && job.result.cancelled));
  const leave = () => start('identity.leave', {});
  const discard = () => {
    setError(null);
    bridge.call('identity_discard').then(() => setReloads((n) => n + 1)).catch((e) => setError(errorText(e)));
  };

  return html`
    <div class="col tight">
      <span class="eyebrow">— Write Identity</span>
      <h1 class="h1">${title}</h1>
    </div>
    <${Stepper} steps=${STEPS} current=${at} />
    ${error ? html`<${Note} tone="risk">${error}<//>` : null}
    ${s.pending_verify && (s.pending_verify.earlier_run || s.pending_verify.unreadable) && !verified ? html`
      <${PendingVerify} pending=${s.pending_verify} busy=${busy} showLink=${false}
        onForgotten=${() => setReloads((n) => n + 1)} />` : null}
    ${showJob ? html`
      <${JobPanel} job=${job}
        onCancel=${() => bridge.call('cancel_job', job.id).catch(() => {})} onDismiss=${() => setDismissed(job.id)} />` : null}
    ${verified ? html`<${DoneView} result=${job.result} onDone=${() => setDismissed(job.id)} />` : null}
    ${!verified && !prepared ? html`
      <${PrepareView} status=${status} busy=${busy} recovery=${s.recovery} onPrepare=${() => setConfirmPrepare(true)} />` : null}
    ${!verified && prepared && !written && stage === 'values' ? html`
      <${ValuesView} prepared=${prepared} values=${values} review=${review} busy=${busy} onChange=${change}
        onReview=${() => setStage('review')} onReadAgain=${() => start('identity.prepare', {})} onLeave=${leave}
        onDiscard=${discard} />` : null}
    ${!verified && prepared && !written && stage === 'review' && review ? html`
      <${ReviewView} prepared=${prepared} review=${review} legal=${legal} busy=${busy} recovery=${s.recovery}
        onToggleLegal=${() => setLegal(!legal)} onBack=${() => setStage('values')} onWrite=${() => setConfirming(true)} />` : null}
    ${!verified && prepared && written ? html`
      <${VerifyView} prepared=${prepared} written=${written} review=${review} legal=${legal} busy=${busy}
        recovery=${s.recovery} onToggleLegal=${() => setLegal(!legal)} onVerify=${() => start('identity.verify', params())}
        onLeave=${leave} />` : null}
    ${confirmPrepare ? html`
      <${ConfirmDialog} eyebrow="— Confirm restart" title="Restart this phone into service mode?" actionLabel="Restart phone"
        rows=${[
          { tone: 'warn', label: 'Restarts', text: status && status.restart_needed
            ? 'The phone leaves its normal system. If it does not restart by itself, you are asked to restart it within 2 minutes.'
            : 'The phone leaves its normal system right away. Anything open on it is closed.' },
          { tone: '', label: 'Kept', text: 'Nothing is written during the switch or while reading.' },
        ]}
        onCancel=${() => setConfirmPrepare(false)}
        onConfirm=${() => { setConfirmPrepare(false); start('identity.prepare', {}); }}>
        <span class="sm">In service mode the screen stays dark and the phone cannot be used. It returns to normal
          with "Leave service mode" here, or by holding Power for about 10 seconds. Leave the cable in.</span>
      <//>` : null}
    ${confirming && review ? html`
      <${ConfirmDialog} eyebrow="— Confirm write" title="Write identity to this phone?" word=${CONFIRM_WORD}
        actionLabel="Write" danger=${true}
        rows=${[
          { tone: 'warn', label: 'Changes', text: review.changes.map((c) => `${c.label}: ${c.to}`).join(' · ') },
          { tone: '', label: 'Kept', text: 'Every other record and all your data' },
        ]}
        onCancel=${() => setConfirming(false)}
        onConfirm=${() => { setConfirming(false); start('identity.write', params()); }}>
        <span class="sm">The phone's current records are saved first. Then the values are written
          to <span class="v">${prepared.device.serial}</span> and read back. The phone stays in service mode until Restart & verify.</span>
      <//>` : null}`;
}
