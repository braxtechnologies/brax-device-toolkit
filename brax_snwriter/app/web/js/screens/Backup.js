// Backup & Restore (Backup.dc.html): identity backups, the factory partitions backup (an SP Flash
// Tool read of the 7 factory partitions) and reviewed identity restores.
// Device image and My data are not part of this build.
import { useEffect, useState } from '../../vendor/hooks.mjs';
import { html } from '../html.js';
import { bridge } from '../bridge.js';
import { useStore } from '../store.js';
import { errorText, failure, when } from '../format.js';
import { Note } from '../components/Note.js';
import { Pill } from '../components/Pill.js';
import { Stepper } from '../components/Stepper.js';
import { ConfirmDialog } from '../components/ConfirmDialog.js';
import { RestartHint } from '../components/RestartHint.js';
import { RouteLink } from '../components/RouteLink.js';

// Must match the step names in app/services/records.py and app/services/dump.py.
const STEPS = {
  'records.backup': ['Enter service mode', 'Read identity', 'Save backup', 'Back to normal'],
  'records.restore': ['Enter service mode', 'Write & read back', 'Restart & verify', 'Back to normal'],
  'records.dump': ['Prepare SP Flash Tool', 'Restart to download mode', 'Read partitions', 'Verify & save', 'Back to normal'],
};
// records.backup on iodéOS reads over ADB: no service mode, no restart.
const ADB_BACKUP_STEPS = ['Read identity', 'Save backup'];
const TITLES = { 'records.backup': 'Identity backup', 'records.restore': 'Identity restore', 'records.dump': 'Factory partitions backup' };
const LATER = 'Coming in a later 0.1.0-beta build.';
// Must match IODEOS_RESTORE_REFUSAL in app/services/records.py.
const IODEOS_RESTORE = 'Restore is not available on iodéOS: it has no service mode.';
const TOOL_MISSING = 'SP Flash Tool not found — set its folder in Settings';
// Must match POWER_HINT in app/services/dump.py.
const POWER_HINT = 'If the phone does not restart by itself, hold Power for 10–15 s.';
// How the dump was tied to the selected phone (identity_check in app/services/dump.py).
const IDENTITY_CHECK = {
  'bt_mac_matched': 'Bluetooth MAC matches the phone',
  'single_phone': 'Only phone connected',
  'unavailable': 'Not checked',
};

/** An identity backup read over ADB (iodéOS): only those carry a Bluetooth MAC. It can't be restored. */
function isAdbSnapshot(r) {
  return r.kind === 'identity' && Object.prototype.hasOwnProperty.call(r.values || {}, 'Bluetooth MAC');
}

/** Identity backups that a restore can start from. */
function restorable(records) {
  return records.filter((r) => r.kind === 'identity' && r.verified && !isAdbSnapshot(r));
}

function baseName(path) {
  return String(path || '').split(/[\\/]/).filter(Boolean).pop() || '';
}

/** Bytes as MB, e.g. 3 or 50.9. */
function mb(bytes) {
  const n = Number(bytes) / 1048576;
  return `${Number.isInteger(n) ? n : n.toFixed(1)} MB`;
}

function openFolder(rel) {
  bridge.call('open_folder', rel).catch(() => {});
}

function stepsFor(job, support) {
  if (job.kind === 'records.backup'
    && ((job.result && job.result.method === 'adb') || (support && support.method === 'adb'))) return ADB_BACKUP_STEPS;
  return STEPS[job.kind];
}

// The dump folder of a failed or cancelled factory partitions backup, if the job event names one
// (job.record_dir; the folder holds FAILED.txt and is never listed as a backup).
function failedDumpFolder(job) {
  const path = job.record_dir || (job.result && job.result.path);
  return path ? `dumps/${baseName(path)}` : null;
}

function ValueRows({ values }) {
  return html`
    <dl class="kv sm" style="margin: 0">
      ${Object.keys(values).map((k) => html`<span class="k">${k}</span><span class="v" style="justify-self: start">${values[k]}</span>`)}
    </dl>`;
}

function DumpResult({ result }) {
  const parts = result.partitions || {};
  const macs = result.macs;
  const folder = `dumps/${result.record_id}`;
  return html`
    <div class="grid2">
      <div class="col" style="gap: 8px">
        <span class="cap">Factory MAC addresses</span>
        <dl class="kv sm" style="margin: 0">
          <span class="k">Wi-Fi MAC</span><span>${macs ? html`<span class="v">${macs.wifi_mac}</span>` : 'Not decoded'}</span>
          <span class="k">Bluetooth MAC</span><span>${macs ? html`<span class="v">${macs.bt_mac}</span>` : 'Not decoded'}</span>
          <span class="k">Phone check</span><span>${IDENTITY_CHECK[result.identity_check] || 'Not checked'}</span>
          <span class="k">Folder</span><span><span class="v" style="white-space: normal">${folder}</span></span>
        </dl>
        <div class="row"><button type="button" class="btn ghost s" onClick=${() => openFolder(folder)}>Open folder</button></div>
      </div>
      <div class="col" style="gap: 8px">
        <span class="cap">Partitions · sha256</span>
        <dl class="kv xs" style="margin: 0">
          ${Object.keys(parts).map((name) => html`
            <span class="k">${name}</span>
            <span>${mb(parts[name].size)} · <span class="v">${String(parts[name].sha256 || '').slice(0, 12)}</span></span>`)}
        </dl>
      </div>
    </div>`;
}

function DumpProgress({ job }) {
  const pct = job.total ? Math.max(0, Math.min(100, Math.round((100 * (job.done || 0)) / job.total))) : null;
  return html`
    <div class="col" style="gap: 6px">
      <div class="row"><span class="sm grow">${job.step || 'Starting'}</span>${pct !== null ? html`<span class="t1">${pct}%</span>` : null}</div>
      <div class=${`bar ${pct === null ? 'ind' : ''}`}><i style=${pct === null ? '' : `width: ${pct}%`}></i></div>
    </div>`;
}

// The Power hint follows job.restart_requested: only a phone that was restarted (or asked to be)
// can be left in download mode.
function powerHint(job) {
  return job.restart_requested && !String(job.error || '').includes(POWER_HINT) ? ` ${POWER_HINT}` : '';
}

function OpenFailedFolder({ job }) {
  const folder = failedDumpFolder(job);
  return folder ? html`<div class="row"><button type="button" class="btn ghost s" onClick=${() => openFolder(folder)}>Open folder</button></div>` : null;
}

function DumpEnd({ job }) {
  const result = job.result || {};
  if (job.state === 'failed') {
    return html`
      <${Note} tone="risk" title="Stopped.">${failure(job)} ${job.record_dir
        ? 'Nothing was saved as a verified backup. Partial files are in the dump folder.'
        : 'Nothing was saved as a verified backup.'} Nothing was written to the phone.${powerHint(job)}<//>
      <${OpenFailedFolder} job=${job} />`;
  }
  if (job.state === 'cancelled') {
    return html`<${Note} tone="warn" title="Cancelled.">Nothing on the phone was changed and nothing was saved as a verified
      backup.${powerHint(job)}<//>
      <${OpenFailedFolder} job=${job} />`;
  }
  if (job.state !== 'done') return null;
  return html`
    <${Note} tone="ok" title="Factory partitions saved.">The 7 partitions were read and their checksums saved. Nothing was
      written to the phone.${result.package_verified === false ? ' The SP Flash package was not verified against a checksum.' : ''}${
      result.identity_check === 'unavailable' ? ' The dump could not be matched to this phone by its Bluetooth MAC; check the MACs below.' : ''}${
      result.normal_confirmed === true ? ' The phone started normally again.'
        : result.normal_confirmed === false ? ' Check that the phone has started normally.'
          : ' Check on the phone screen that it starts normally.'}<//>
    <${DumpResult} result=${result} />`;
}

function JobPanel({ job, support, onCancel, onDismiss }) {
  const steps = stepsFor(job, support);
  const at = Math.max(0, steps.indexOf(job.step));
  const running = job.state === 'running';
  const current = job.state === 'done' ? steps.length : at;
  const failedAt = job.state === 'failed' || job.state === 'cancelled' ? at : null;
  const result = job.result || {};
  const dump = job.kind === 'records.dump';
  return html`
    <div class="card sel">
      <div class="row"><span class="h3 grow">${TITLES[job.kind]}</span>
        ${running ? html`<span class="spin"></span>` : null}</div>
      <${Stepper} steps=${steps} current=${current} failedAt=${failedAt} />
      ${dump && running ? html`<${DumpProgress} job=${job} />` : null}
      ${running && (job.awaiting_restart || job.awaiting_unlock)
        ? html`<${RestartHint} job=${job} mode=${dump ? 'download' : 'service'} />` : null}
      ${dump ? html`<${DumpEnd} job=${job} />` : null}
      ${!dump && job.state === 'failed' ? html`
        <${Note} tone="risk" title=${job.nothing_written ? 'Stopped. Nothing was written to the phone.' : 'Stopped.'}>${failure(job)}${job.recovery_required
          ? ' The phone may have been changed; keep the backups and resolve it on the Recovery screen.' : ''}<//>` : null}
      ${!dump && job.state === 'cancelled' ? html`<${Note} tone="warn" title="Cancelled.">${job.recovery_required
        ? 'A write may have started; resolve it on the Recovery screen.' : 'Nothing on the phone was changed.'}<//>` : null}
      ${!dump && job.state === 'done' && result.cancelled ? html`<${Note} tone="info" title="Cancelled before writing.">Nothing on the phone was changed.<//>` : null}
      ${!dump && job.state === 'done' && !result.cancelled ? html`
        <${Note} tone="ok" title=${job.kind === 'records.backup' ? 'Backup saved.' : 'Restore finished.'}>
          ${result.message || 'No phone records were changed.'}
          ${(result.initialized_blank || []).length
            ? ` Initialised the empty IMEI record for SIM ${result.initialized_blank.join(' and SIM ')}.` : ''}
          ${result.normal_confirmed === false ? ' Check that the phone has started normally.' : ''}<//>` : null}
      ${!dump && job.state === 'done' && result.values ? html`<${ValueRows} values=${result.values} />` : null}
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
  const adb = support && support.method === 'adb';
  const canRestore = !support || support.restore_supported !== false;
  return html`
    <div class="card">
      <div class="row"><span class="cap grow">Level 1</span>
        ${latest ? html`<${Pill} tone=${latest.verified ? 'ok' : 'risk'}>${latest.verified ? 'Verified' : 'Checksum mismatch'}<//>`
          : html`<${Pill} tone="warn">Not backed up<//>`}</div>
      <h2 class="h2">Identity</h2>
      <p class="sm">${adb
        ? 'The phone\'s IMEIs, serial number and Bluetooth MAC, saved on this PC. Reads the identity over USB debugging; the phone does not restart.'
        : 'The phone\'s IMEIs, read in service mode and saved on this PC. Reading changes nothing on the phone.'}</p>
      <dl class="kv sm" style="margin: 0">
        <span class="k">Last</span><span class="t1">${latest ? when(latest.created) : 'Never for this phone'}</span>
      </dl>
      <span class="sp"></span>
      ${support && !support.supported ? html`<${Note} tone="info">${support.reason}<//>` : null}
      ${support && support.supported ? html`
        ${support.restart_needed ? html`<span class="xs t4">You will be asked to restart the phone: it enters service mode only while starting.</span>` : null}
        <div class="row">
          <button type="button" class=${`btn s ${busy ? 'off' : ''}`} disabled=${busy} onClick=${onBackup}>Back up now</button>
          <button type="button" class=${`btn ghost s ${canRestore ? '' : 'off'}`} disabled=${!canRestore}
            title=${canRestore ? null : IODEOS_RESTORE} onClick=${onRestore}>Restore →</button>
        </div>
        ${canRestore ? null : html`<span class="xs t4">${IODEOS_RESTORE}</span>`}` : null}
    </div>`;
}

function PackageInfo({ pkg }) {
  return html`
    <div class="inset col" style="gap: 8px">
      <div class="row"><span class="h3 grow" style="overflow-wrap: anywhere">${pkg.package_name}</span>
        <${Pill} tone=${pkg.package_verified ? 'ok' : 'warn'} dot=${false}>${pkg.package_verified ? '✓ checksum matched' : '⚠ not verified'}<//></div>
      ${pkg.warning ? html`<span class="xs t4">${pkg.warning}</span>` : null}
      <dl class="kv xs" style="margin: 0">
        ${Object.keys(pkg.partitions || {}).map((name) => html`<span class="k">${name}</span><span class="t1">${mb(pkg.partitions[name])}</span>`)}
      </dl>
    </div>`;
}

function DumpCard({ support, tool, latest, pkg, busy, onPackage, onBackup }) {
  const [checking, setChecking] = useState(false);
  const [manual, setManual] = useState(false);
  const [typed, setTyped] = useState('');
  const [error, setError] = useState(null);
  const found = (support && support.tool) || tool;
  const toolMissing = !found;
  const inspect = (path) => {
    setChecking(true);
    setError(null);
    onPackage(null);
    return bridge.call('dump_inspect_package', path)
      .then((info) => onPackage(info))
      .catch((e) => setError(errorText(e)))
      .finally(() => setChecking(false));
  };
  const choose = () => {
    setError(null);
    bridge.call('pick_package')
      .then((path) => (path ? inspect(path) : null))
      .catch((e) => {
        if (e && e.code === 'not_available') setManual(true);
        else setError(errorText(e));
      });
  };
  const ready = support && support.supported && pkg && !busy && !checking;
  return html`
    <div class="card">
      <div class="row"><span class="cap grow">Level 1 · Factory data</span>
        ${latest ? html`<${Pill} tone=${latest.verified ? 'ok' : 'risk'}>${latest.verified ? 'Verified' : 'Checksum mismatch'}<//>`
          : html`<${Pill} tone="warn">Not backed up<//>`}</div>
      <h2 class="h2">Factory partitions backup</h2>
      <p class="sm">The 7 factory partitions (IMEI, radio calibration, MAC addresses), read through SP Flash Tool and saved on
        this PC with their checksums. Nothing is written to the phone.</p>
      <dl class="kv sm" style="margin: 0">
        <span class="k">Last</span><span class="t1">${latest ? when(latest.created) : 'Never for this phone'}</span>
        <span class="k">Tool</span>
        <span>${toolMissing ? html`<span class="c-warn">${TOOL_MISSING}</span> · <${RouteLink} to="settings">Open Settings<//>`
          : html`<span class="v" style="white-space: normal">${found}</span>`}</span>
      </dl>
      ${support && !support.supported && !toolMissing ? html`<${Note} tone="info">${support.reason}<//>` : null}
      <div class="row wrap">
        <button type="button" class=${`btn ghost s ${busy || checking ? 'off' : ''}`} disabled=${busy || checking}
          onClick=${choose}>Choose SP Flash package…</button>
        ${checking ? html`<span class="spin"></span>` : null}
      </div>
      ${manual ? html`
        <div class="col tight">
          <span class="xs t4">Choosing a file is not available here. Paste the path of the SP Flash package (.zip or folder).</span>
          <div class="row">
            <input class="input grow" type="text" aria-label="SP Flash package path" value=${typed} autocomplete="off"
              spellcheck="false" placeholder="/path/to/package.zip" onInput=${(e) => setTyped(e.currentTarget.value)} />
            <button type="button" class=${`btn s ${typed.trim() && !checking ? '' : 'off'}`} disabled=${!typed.trim() || checking}
              onClick=${() => inspect(typed.trim())}>Check</button>
          </div>
        </div>` : null}
      ${error ? html`<${Note} tone="risk">${error}<//>` : null}
      ${pkg ? html`<${PackageInfo} pkg=${pkg} />` : null}
      <span class="sp"></span>
      ${support && support.restart_needed ? html`<span class="xs t4">You will be asked to restart the phone: it enters download mode only while starting. Only this phone may be connected.</span>` : null}
      <div class="row">
        <button type="button" class=${`btn s ${ready ? '' : 'off'}`} disabled=${!ready} onClick=${onBackup}>Back up now · about 2 min</button>
      </div>
    </div>`;
}

function History({ records, onRestore }) {
  if (!records.length) return html`<${Note} tone="info">No backups on this PC yet.<//>`;
  return html`
    <div class="card pad0">
      <div class="li head"><span class="cap w3">Date</span><span class="cap grow">Type · device</span><span class="cap w2">Verification</span><span class="w3"></span></div>
      <div class="list">
        ${records.map((r) => {
          const dump = r.kind === 'dump';
          const adb = isAdbSnapshot(r);
          return html`
          <div class="li" key=${r.id}>
            <span class="w3 t1">${when(r.created)}</span>
            <span class="col tight grow"><span class="h3">${dump ? 'Factory partitions' : 'Identity'}</span>
              <span class="xs t4">BraX3 · <span class="v">${r.serial || 'unknown'}</span>${dump && r.values && r.values.Partitions
                ? ` · ${r.values.Partitions} partitions` : adb ? ' · iodéOS' : ''}</span></span>
            <span class="w2"><${Pill} tone=${r.verified ? 'ok' : 'risk'}>${r.verified ? 'Checksum OK' : 'Checksum mismatch'}<//></span>
            <span class="w3 row" style="gap: 6px">
              <button type="button" class="btn ghost s" onClick=${() => openFolder(`${dump ? 'dumps' : 'snapshots'}/${r.id}`)}>Open folder</button>
              ${!dump && r.verified ? html`<button type="button" class=${`btn ghost s ${adb ? 'off' : ''}`} disabled=${adb}
                title=${adb ? IODEOS_RESTORE : null} onClick=${() => onRestore(r.id)}>Restore</button>` : null}
            </span>
          </div>`;
        })}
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
  const usable = restorable(records);

  useEffect(() => {
    setPlan(null);
    setError(null);
    if (!recordId || !support || !support.supported || support.restore_supported === false) return;
    let live = true;
    bridge.call('records_restore_plan', recordId, includeIdentity)
      .then((p) => { if (live) setPlan(p); })
      .catch((e) => { if (live) setError(errorText(e)); });
    return () => { live = false; };
  }, [recordId, includeIdentity, device && device.serial, support && support.supported]);

  if (support && support.supported && support.restore_supported === false) {
    return html`<${Note} tone="info" title="Restore is not available for this phone.">${IODEOS_RESTORE}<//>`;
  }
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
            onStart({ record_id: recordId, include_identity: includeIdentity, legal_ack: legal, serial: device && device.serial,
              confirm: 'RESTORE' });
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
  const [dumpSupport, setDumpSupport] = useState(null);
  const [pkg, setPkg] = useState(null);
  const [confirmDump, setConfirmDump] = useState(false);
  const [recordId, setRecordId] = useState(null);
  const [error, setError] = useState(null);
  const [dismissed, setDismissed] = useState(null);
  const job = s.job && STEPS[s.job.kind] ? s.job : null;
  const busy = !!(s.job && s.job.state === 'running');
  const serial = s.device ? s.device.serial : null;

  const refresh = () => {
    bridge.call('records_list').then(setRecords).catch((e) => setError(errorText(e)));
    bridge.call('records_support').then(setSupport).catch((e) => setError(errorText(e)));
    bridge.call('dump_support').then(setDumpSupport).catch((e) => setError(errorText(e)));
  };
  useEffect(refresh, [serial, s.device && s.device.supported, job && job.state, s.spflash_tool]);

  const latest = records.find((r) => r.kind === 'identity' && r.serial === serial) || null;
  const latestDump = records.find((r) => r.kind === 'dump' && r.serial === serial) || null;
  const usable = restorable(records);
  const start = (kind, params) => {
    setError(null);
    bridge.call('start_job', kind, params).catch((e) => setError(errorText(e)));
  };
  const toRestore = (id) => {
    const own = usable.find((r) => r.serial === serial);
    setRecordId(id || (own || usable[0] || {}).id || null);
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
      <${JobPanel} job=${job} support=${support} onCancel=${() => bridge.call('cancel_job', job.id).catch(() => {})}
        onDismiss=${() => setDismissed(job.id)} />` : null}
    ${view === 'overview' ? html`
      <div class="grid2">
        <${IdentityCard} support=${support} latest=${latest} busy=${busy}
          onBackup=${() => start('records.backup', {})} onRestore=${() => toRestore(null)} />
        <${DumpCard} support=${dumpSupport} tool=${s.spflash_tool} latest=${latestDump} pkg=${pkg} busy=${busy}
          onPackage=${setPkg} onBackup=${() => setConfirmDump(true)} />
      </div>
      <div class="grid2">
        <${LaterCard} level="Level 2" title="Device image"
          text="Every partition except your data, read through the Flash connection. Restores a phone that no longer starts." />
        <${LaterCard} level="Level 3" title="My data"
          text="Photos, downloads, documents and shared storage, copied file by file, plus a list of installed apps." />
      </div>
      <p class="sm t4">Backups are write-once: each run gets its own timestamped folder under <span class="v">snapshots/</span>
        or <span class="v">dumps/</span> in the toolkit's data folder and is never overwritten.</p>` : null}
    ${confirmDump && pkg ? html`
      <${ConfirmDialog} eyebrow="— Confirm backup" title="Back up the factory partitions?" actionLabel="Back up"
        rows=${[
          { tone: 'ok', label: 'Reads', text: Object.keys(pkg.partitions || {}).join(' · ') },
          { tone: '', label: 'Kept', text: 'Everything on the phone: nothing is written or erased' },
        ]}
        onCancel=${() => setConfirmDump(false)}
        onConfirm=${() => { setConfirmDump(false); start('records.dump', { package: pkg.path }); }}>
        <span class="sm">The phone restarts into download mode${dumpSupport && dumpSupport.restart_needed
          ? ' (you restart it when asked)' : ''}, the partitions are read, which takes about 1–2 minutes, then the phone
          restarts normally. Leave the cable in until it has finished.${dumpSupport && dumpSupport.restart_needed
          ? ' Only this phone may be connected.' : ''}</span>
      <//>` : null}
    ${view === 'history' ? html`<${History} records=${records} onRestore=${toRestore} />` : null}
    ${view === 'restore' ? html`
      <${Restore} records=${records} device=${s.device} support=${support} recovery=${s.recovery} busy=${busy}
        recordId=${recordId} setRecordId=${setRecordId} onStart=${(p) => start('records.restore', p)} />` : null}`;
}
