// Install OS (Install.dc.html): choose a package (the Brax catalog or a local zip), check it, review
// what the install does (checks, backup gate, keep or erase data), confirm, install, first start.
// The rules live in app/services/install.py; this screen shows what the service answers.
import { useEffect, useState } from '../../vendor/hooks.mjs';
import { html } from '../html.js';
import { bridge } from '../bridge.js';
import { useStore, holdDevice, setState } from '../store.js';
import { errorText, failure, when } from '../format.js';
import { Note } from '../components/Note.js';
import { Pill } from '../components/Pill.js';
import { Stepper } from '../components/Stepper.js';
import { ConfirmDialog } from '../components/ConfirmDialog.js';
import { RestartHint } from '../components/RestartHint.js';
import { RouteLink } from '../components/RouteLink.js';

const DOWNLOAD = 'install.download';
const PREPARE = 'install.prepare';
const RUN = 'install.run';
// Must match PREPARE_STEPS and INSTALL_STEPS in app/services/install.py.
const PREPARE_STEPS = ['Check the package', 'Unpack', 'Read what it installs'];
const INSTALL_STEPS = ['Check everything again', 'Restart to download mode', 'Write the OS', 'First start'];
const WRITING = INSTALL_STEPS[2];
const CHECK_TONE = { pass: 'ok', warn: 'warn', block: 'risk' };
const TITLES = { choose: 'Choose what to install.', review: 'Review before installing.', running: 'Installing — do not unplug.',
  done: 'Installed.', failed: 'The install did not finish.' };

function gib(bytes) {
  return `${(bytes / 2 ** 30).toFixed(2)} GB`;
}

function percent(job) {
  return job.total ? Math.round((100 * (job.done || 0)) / job.total) : 0;
}

function Choose({ catalog, catalogError, loading, busy, job, device, intent, onRefresh, onDownload, onUse, onLocal }) {
  const downloading = job && job.kind === DOWNLOAD && job.state === 'running';
  const current = device && device.supported ? device.os_family : null;
  return html`
    <p class="lede">The latest packages from the Brax downloads page. Each is checked against its published checksum and
      the Brax signature before anything is written to a phone.</p>
    ${intent ? html`<${Note} tone="info" title="You came from Restore.">Install the package marked below to go back to that
      OS, then return to Backup & Restore → Restore to copy your files back.<//>` : null}
    ${catalogError ? html`<${Note} tone="warn" title="The catalog could not be loaded.">${catalogError}<//>` : null}
    <div class="card pad0">
      <div class="li head"><span class="cap grow">Official packages · SP Flash</span>
        <button type="button" class=${`btn ghost s ${loading || busy ? 'off' : ''}`} disabled=${loading || busy} onClick=${onRefresh}>
          ${loading ? 'Loading…' : 'Refresh'}</button></div>
      <div class="list">
        ${catalog && !catalog.length ? html`<div class="li"><span class="sm t4">No iodéOS or Ubuntu Touch package is published.</span></div>` : null}
        ${(catalog || []).map((row) => html`
          <div class="li" key=${row.name}>
            <span class="col tight grow">
              <span class="h3">${row.os_label} ${row.version}${row.family === current ? '' : current ? ' · another OS' : ''}</span>
              <span class="xs t4" style="overflow-wrap: anywhere">${row.date} · ${gib(row.size)} · ${row.name}</span>
            </span>
            <span class="w3">${row.family === intent ? html`<${Pill} tone="acc" dot=${false}>For your restore<//> ` : null}${row.signed ? html`<${Pill} tone="ver" dot=${false}>Signed by Brax<//>` : html`<${Pill} tone="warn" dot=${false}>Checksum only<//>`}</span>
            <span class="w2" style="text-align: right">${row.path
              ? html`<button type="button" class=${`btn s primary ${busy ? 'off' : ''}`} disabled=${busy} onClick=${() => onUse(row.path, true)}>Use</button>`
              : html`<button type="button" class=${`btn s ${busy ? 'off' : ''}`} disabled=${busy} onClick=${() => onDownload(row.name)}>Download</button>`}</span>
          </div>`)}
      </div>
    </div>
    ${downloading ? html`
      <div class="card">
        <div class="row"><span class="h3 grow">Downloading · ${percent(job)}%</span>
          <button type="button" class="btn s" onClick=${() => bridge.call('cancel_job', job.id).catch(() => {})}>Cancel</button></div>
        <div class="bar"><i style=${`width: ${percent(job)}%`}></i></div>
      </div>` : null}
    <div class="card flat">
      <span class="cap">Custom ROM</span>
      <p class="sm">A <span class="v">…-brax3-spflash.zip</span> file you have. Its <span class="v">.sha256</span> file
        must be next to it, or its name must match a published package; the checksum has to match. A custom ROM is
        installed with a firmware upgrade and erases the phone's data.</p>
      <div class="row"><button type="button" class=${`btn s ${busy ? 'off' : ''}`} disabled=${busy} onClick=${onLocal}>Choose a file…</button></div>
    </div>`;
}

function Preparing({ job }) {
  const at = Math.max(0, PREPARE_STEPS.indexOf(job.step));
  return html`
    <div class="card">
      <div class="row"><span class="h3 grow">Checking the package</span><span class="spin"></span></div>
      <${Stepper} steps=${PREPARE_STEPS} current=${at} />
      <span class="xs t4">Checksum, Brax signature and unpacking take up to a minute. Nothing touches a phone. The review that follows is for the phone selected at the top then.</span>
      <div class="row"><button type="button" class="btn s" onClick=${() => bridge.call('cancel_job', job.id).catch(() => {})}>Cancel</button></div>
    </div>`;
}

// What happens to which phone, in one place: the review follows the selected phone, so it names it.
function Target({ review, device, chosenFor }) {
  const pkg = review.package;
  if (review.rescue) {
    return html`
      <div class="card">
        <span class="cap">This install · Rescue</span>
        <div class="row wrap" style="gap: 8px 14px">
          <div class="col tight"><span class="xs t4">Phone</span><span class="h3">BraX3 · <span class="v">${review.serial}</span></span></div>
          <div class="col tight"><span class="xs t4">Now</span><span class="h3">Does not start</span></div>
          <span class="h3 t4" aria-hidden="true">→</span>
          <div class="col tight"><span class="xs t4">Will run</span><span class="h3">${pkg.os_label} ${pkg.version}</span></div>
          <span class="sp"></span>
          <${Pill} tone="warn" dot=${false}>${review.method_label}<//>
          <${Pill} tone="risk" dot=${false}>Data erased<//>
        </div>
      </div>`;
  }
  if (!review.serial || !device) {
    return html`<${Note} tone="warn" title="No phone is selected.">Connect the BraX3 and start it normally; the
      review then shows what happens to it.<//>`;
  }
  const moved = chosenFor && chosenFor !== review.serial;
  return html`
    ${moved ? html`<${Note} tone="warn" title="You selected another phone.">The package was chosen while
      <span class="v"> ${chosenFor}</span> was selected. This review is now for <span class="v">${review.serial}</span>:
      check the method and what happens to your data again.<//>` : null}
    <div class="card">
      <span class="cap">This install</span>
      <div class="row wrap" style="gap: 8px 14px">
        <div class="col tight"><span class="xs t4">Phone</span>
          <span class="h3">${device.model || 'BraX3'} · <span class="v">${review.serial}</span></span></div>
        <div class="col tight"><span class="xs t4">Now runs</span><span class="h3">${device.os_label || 'Unknown OS'}</span></div>
        <span class="h3 t4" aria-hidden="true">→</span>
        <div class="col tight"><span class="xs t4">Will run</span><span class="h3">${review.restore
          ? `${review.restore.os_label} as backed up ${when(review.restore.created)}` : `${pkg.os_label} ${pkg.version}`}</span></div>
        <span class="sp"></span>
        <${Pill} tone=${review.method === 'upgrade' ? 'warn' : 'info'} dot=${false}>${review.method_label}<//>
        <${Pill} tone=${review.data.wipe ? 'risk' : 'ok'} dot=${false}>${review.data.wipe ? 'Data erased' : 'Data kept'}<//>
      </div>
    </div>`;
}

function Review({ review, device, chosenFor, wipe, setWipe, busy, onBack, backLabel = 'Choose another package', onInstall }) {
  const { data } = review;
  const pkg = review.package;
  // Why the Install button is off, said right above it (the same lines are in Checks).
  const blockers = review.checks.filter((c) => c.level === 'block').map((c) => c.text);
  return html`
    <${Target} review=${review} device=${device} chosenFor=${chosenFor} />
    <div class="grid2">
      <div class="card">
        <div class="row"><span class="cap grow">${review.restore && review.restore.without_package ? 'Restore' : 'Package'}</span><${Pill} tone=${pkg.signature ? 'ver' : 'warn'} dot=${false}>${pkg.trust}<//></div>
        <h2 class="h2">${pkg.os_label} ${pkg.version}</h2>
        <dl class="kv sm" style="margin: 0">
          ${review.restore && review.restore.without_package ? html`
            <span class="k">Backup</span><span class="t1" style="overflow-wrap: anywhere">Device image · <span class="v">${review.restore.id}</span></span>
            <span class="k">Made</span><span class="t1">${when(review.restore.created)} · ${gib(pkg.size)}</span>` : html`
            <span class="k">File</span><span class="t1" style="overflow-wrap: anywhere">${pkg.name}</span>
            <span class="k">Released</span><span class="t1">${pkg.date} · ${gib(pkg.size)}</span>`}
          <span class="k">Method</span><span class="t1">${review.method_label}${review.method === 'upgrade'
            ? ' — the partition table is rewritten' : ' — the same OS: partitions are written in place'}</span>
          ${review.restore ? html`
            <span class="k">From your backup</span><span class="t1" style="overflow-wrap: anywhere">${review.restore.from_backup.length} partitions: ${review.restore.from_backup.join(' · ')}</span>
            <span class="k">${review.restore.without_package ? 'Built into the app' : 'From the package'}</span><span class="t1" style="overflow-wrap: anywhere">${review.restore.from_package.join(' · ')}${review.restore.without_package ? ' (first-stage loader, an empty data partition)' : ''}</span>` : html`
            <span class="k">Writes</span><span class="t1" style="overflow-wrap: anywhere">${review.writes.length} partitions: ${review.writes.join(' · ')}</span>`}
          <span class="k">${review.method === 'upgrade' ? 'Kept by the tool' : 'Never written'}</span><span class="t1">${review.never_written.join(' · ')} (IMEIs, MAC addresses, calibration)</span>
        </dl>
      </div>
      <div class="card">
        <span class="cap">Checks</span>
        ${review.checks.map((c) => html`
          <div class="row top"><span class=${`dot ${CHECK_TONE[c.level]}`} style="margin-top: 6px"></span>
            <span class=${`grow sm ${c.level === 'block' ? 't1' : ''}`}>${c.text}</span></div>`)}
        ${review.checks.some((c) => c.level === 'block' && c.text.includes('factory partitions backup'))
          ? html`<div class="row"><${RouteLink} to="backup" className="btn s">Open Backup<//></div>` : null}
        ${review.checks.some((c) => c.level === 'block' && c.text.includes('Setup screen'))
          ? html`<div class="row"><${RouteLink} to="pcsetup" className="btn s">Open Setup<//></div>` : null}
      </div>
    </div>
    <div class="card">
      <span class="cap">Your data</span>
      <${Note} tone=${data.wipe ? 'risk' : 'info'}>${data.must_wipe ? data.reason : data.wipe
        ? 'This install erases everything on the phone: apps, accounts, photos and files.' : data.reason}<//>
      ${data.must_wipe ? null : html`
        <label class="chk"><input type="radio" name="data" checked=${!wipe} disabled=${busy} onChange=${() => setWipe(false)} />
          <span>Keep my data<br /><span class="xs t4">The data partition is not written.</span></span></label>
        <label class="chk"><input type="radio" name="data" checked=${wipe} disabled=${busy} onChange=${() => setWipe(true)} />
          <span>Erase my data<br /><span class="xs t4">A clean install. Back up your files first with the My data backup.</span></span></label>`}
    </div>
    ${blockers.length ? html`
      <${Note} tone="risk" title=${blockers.length === 1 ? 'The install cannot start yet.' : `The install cannot start yet: ${blockers.length} things to fix.`}>
        ${blockers.map((text) => html`<div>${text}</div>`)}<//>` : null}
    <div class="row wrap">
      <button type="button" class="btn ghost" disabled=${busy} onClick=${onBack}>${backLabel}</button>
      <span class="sp"></span>
      <span class="sm t4">${review.rescue ? 'You will be asked to restart the phone by hand. ' : review.restart_needed ? 'You may be asked to unlock or restart the phone. ' : ''}About 5–10 minutes.</span>
      <button type="button" class=${`btn primary ${review.blocked || busy ? 'off' : ''}`} disabled=${review.blocked || busy}
        onClick=${onInstall}>${review.restore ? 'Restore the device image' : `Install ${pkg.os_label} ${pkg.version}`}${review.serial ? ` on ${review.serial}` : ''}…</button>
    </div>`;
}

function Running({ job, rescue }) {
  const at = Math.max(0, INSTALL_STEPS.indexOf(job.step));
  const writing = job.step === WRITING;
  return html`
    ${writing ? html`<${Note} tone="risk" title="Do not unplug the phone or close the app.">The OS is being written. An
      interrupted write can leave the phone unable to start.<//>` : null}
    <div class="card">
      <div class="row"><span class="h3 grow">${job.step || 'Starting…'}</span>
        ${writing ? html`<span class="h3">${percent(job)}%</span>` : html`<span class="spin"></span>`}</div>
      <${Stepper} steps=${INSTALL_STEPS} current=${at} />
      ${writing ? html`<div class="bar" style="height: 10px"><i style=${`width: ${percent(job)}%`}></i></div>` : null}
      ${job.awaiting_restart || job.awaiting_unlock ? html`<${RestartHint} job=${job} mode=${rescue ? 'rescue' : 'download'} />` : null}
      ${at <= 1 ? html`<div class="row"><button type="button" class="btn s"
        onClick=${() => bridge.call('cancel_job', job.id).catch(() => {})}>Cancel — nothing is written yet</button></div>`
        : html`<span class="xs t4">${writing ? 'It cannot be cancelled now.' : 'Waiting for the phone to start.'}</span>`}
    </div>`;
}

function Done({ job, onAgain }) {
  const r = job.result || {};
  const first = r.first_start || {};
  const tone = first.confirmed === true ? 'ok' : first.confirmed === false ? 'warn' : 'info';
  return html`
    <${Note} tone="ok" title=${r.restored_from ? `Your ${r.os_label} device image was written back.` : `${r.os_label} ${r.version} was written.`}>${r.partitions} partitions · ${r.wiped
      ? 'your data was erased' : 'your data was kept'}. The record is in <span class="v">installs/${r.record_id}</span>.<//>
    <${Note} tone=${tone} title=${first.confirmed === true ? 'First start confirmed.' : first.confirmed === false
      ? 'The phone started with another build.' : 'Check the first start on the phone.'}>${first.message}<//>
    <div class="row wrap">
      <button type="button" class="btn" onClick=${() => bridge.call('open_folder', `installs/${r.record_id}`).catch(() => {})}>Open the record</button>
      <button type="button" class="btn ghost" onClick=${onAgain}>Install another</button>
    </div>`;
}

function Failed({ job, recovery, onAgain }) {
  const cancelled = job.state === 'cancelled';
  return html`
    <${Note} tone=${job.nothing_written || cancelled ? 'info' : 'risk'}
      title=${job.nothing_written || cancelled ? 'Nothing was written to the phone.' : 'The install stopped while writing.'}>
      ${cancelled ? 'The install was cancelled.' : failure(job)}<//>
    ${recovery ? html`<${Note} tone="warn">Writes are locked until you have checked the phone.
      <${RouteLink} to="recovery" className="btn s">Open Recovery<//><//>` : null}
    <div class="row"><button type="button" class="btn" onClick=${onAgain}>Back to the packages</button></div>`;
}

export function Install() {
  const s = useStore();
  const [catalog, setCatalog] = useState(null);
  const [catalogError, setCatalogError] = useState(null);
  const [loading, setLoading] = useState(false);
  const [path, setPath] = useState(null);       // the package being prepared or reviewed
  const [review, setReview] = useState(null);
  const [wipe, setWipe] = useState(false);
  const [confirm, setConfirm] = useState(false);
  const [chosenFor, setChosenFor] = useState(null);   // the phone selected when the package was chosen
  const [error, setError] = useState(null);
  const [dismissed, setDismissed] = useState(null);

  const job = s.job && [DOWNLOAD, PREPARE, RUN].includes(s.job.kind) ? s.job : null;
  const running = !!job && job.state === 'running';
  const busy = !!s.job && s.job.state === 'running';
  const device = s.device;
  const rescue = s.install_rescue;              // set by Rescue: the phone that does not start
  const restore = s.install_restore;            // set by Restore: the device image backup to write back
  const fail = (e) => setError(errorText(e));

  const loadCatalog = (refresh = false) => {
    setLoading(true);
    setCatalogError(null);
    return bridge.call('install_catalog', refresh)
      .then(setCatalog)
      .catch((e) => { setCatalogError(errorText(e)); setCatalog((old) => old || []); })
      .finally(() => setLoading(false));
  };
  useEffect(() => { loadCatalog(); }, []);
  // A finished download appears as downloaded; a finished check opens the review.
  useEffect(() => {
    if (!job || job.state !== 'done') return;
    if (job.kind === DOWNLOAD) loadCatalog();
    if (job.kind === PREPARE && job.result && job.result.path === path) loadReview(path, wipe);
  }, [job && job.id, job && job.state]);
  // The checks follow the phone: its mode, the other phones, a new backup. Not once the install has
  // started or ended: the package is then no longer the checked one, and the result stays on screen.
  const inRun = !!job && job.kind === RUN && job.id !== dismissed;
  useEffect(() => {
    if (review && !running && !inRun) loadReview(path, wipe);
  }, [device && device.mode, s.devices.length, wipe]);
  // Another phone: nothing chosen for the first one carries over (an open confirmation, erasing the data).
  useEffect(() => {
    setConfirm(false);
    if (review && !running && !inRun) { setWipe(false); loadReview(path, false); }
  }, [device && device.serial, rescue && rescue.serial, restore && restore.record]);

  function loadReview(target, erase) {
    return bridge.call('install_review', target, erase, rescue ? rescue.serial : null, restore ? restore.record : null)
      .then((result) => { setReview(result); if (result.data.must_wipe) setWipe(true); })
      .catch((e) => { setReview(null); fail(e); });
  }
  const start = (kind, params) => {
    setError(null);
    return bridge.call('start_job', kind, params).catch(fail);
  };
  const use = (target, official = false) => {
    setPath(target);
    setChosenFor(device ? device.serial : null);
    setReview(null);
    setWipe(false);
    setDismissed(job && job.id);
    start(PREPARE, { path: target, official });
  };
  const local = () => {
    setError(null);
    bridge.call('pick_package').then((picked) => { if (picked) use(picked); }).catch(fail);
  };
  const again = () => {
    setDismissed(job && job.id);
    setReview(null);
    setPath(null);
    loadCatalog();
  };

  // A restore from a device image needs no package: its review opens at once (path 'backup:<id>').
  const leaveRestore = () => { setState({ install_restore: null }); again(); };
  useEffect(() => {
    if (!restore || running || inRun) return;
    const key = `backup:${restore.record}`;
    setPath(key);
    setChosenFor(device ? device.serial : null);
    setWipe(true);
    setDismissed(job && job.id);
    loadReview(key, true);
  }, [restore && restore.record]);

  // From choosing a package until the result is left, the install belongs to one phone.
  useEffect(() => {
    holdDevice(path ? 'This phone is held for the install you are preparing. Choose another package to release it.' : null);
    return () => holdDevice(null);
  }, [path]);

  const run = job && job.kind === RUN && job.id !== dismissed ? job : null;
  const preparing = running && job.kind === PREPARE;
  const prepareFailed = job && job.kind === PREPARE && job.state === 'failed' && job.id !== dismissed;
  const downloadFailed = job && job.kind === DOWNLOAD && job.state === 'failed' && job.id !== dismissed;
  const stage = run ? (run.state === 'running' ? 'running' : run.state === 'done' ? 'done' : 'failed') : review ? 'review' : 'choose';

  return html`
    <div class="col tight">
      <span class="eyebrow">— Install OS</span>
      <h1 class="h1">${TITLES[stage]}</h1>
    </div>
    ${rescue ? html`<${Note} tone="warn" title=${`Rescue: this install is for ${rescue.serial}, a phone that does not start.`}>
      It is installed with a firmware upgrade and its data is erased. The phone selected at the top is not used.
      <button type="button" class=${`btn s ${busy ? 'off' : ''}`} disabled=${busy} onClick=${() => { setState({ install_rescue: null }); again(); }}>Leave Rescue</button><//>` : null}
    ${restore ? html`<${Note} tone="info" title=${`Restore: the system comes from your device image of ${when(restore.created)} (${restore.os_label}).`}>
      Nothing is downloaded: every system partition is written from your backup, and the ${restore.os_label} partition
      table and the first-stage loader are built into the app. The phone is erased; IMEIs and calibration are not touched.
      Your files come back afterwards from a My data backup.
      <button type="button" class=${`btn s ${busy ? 'off' : ''}`} disabled=${busy} onClick=${leaveRestore}>Leave restore</button><//>` : null}
    ${error ? html`<${Note} tone="risk">${error}<//>` : null}
    ${prepareFailed ? html`<${Note} tone="risk" title="This package is not installed.">${job.error}<//>` : null}
    ${downloadFailed ? html`<${Note} tone="risk" title="The download failed.">${job.error}<//>` : null}
    ${stage === 'choose' && preparing ? html`<${Preparing} job=${job} />` : null}
    ${stage === 'choose' && !preparing ? html`
      <${Choose} catalog=${catalog} catalogError=${catalogError} loading=${loading} busy=${busy} job=${job} device=${device} intent=${s.install_intent}
        onRefresh=${() => loadCatalog(true)} onDownload=${(name) => start(DOWNLOAD, { name })} onUse=${use} onLocal=${local} />` : null}
    ${stage === 'review' ? html`
      <${Review} review=${review} device=${device} chosenFor=${chosenFor} wipe=${wipe} setWipe=${setWipe} busy=${busy}
        onBack=${restore ? leaveRestore : again} backLabel=${restore ? 'Leave restore' : undefined} onInstall=${() => setConfirm(true)} />` : null}
    ${stage === 'running' ? html`<${Running} job=${run} rescue=${!!rescue} />` : null}
    ${stage === 'done' ? html`<${Done} job=${run} onAgain=${() => { setState({ install_restore: null }); again(); }} />` : null}
    ${stage === 'failed' ? html`<${Failed} job=${run} recovery=${s.recovery} onAgain=${again} />` : null}
    ${confirm && review ? html`
      <${ConfirmDialog} eyebrow=${review.restore ? '— Confirm restore' : '— Confirm install'}
        title=${review.restore ? `Restore the device image of ${when(review.restore.created)}?` : `Install ${review.package.os_label} ${review.package.version}?`}
        word=${review.confirm_word} actionLabel=${review.restore ? 'Restore' : 'Install'} danger=${true}
        rows=${[
          { tone: 'risk', label: 'Changes', text: `The OS of the phone ${review.serial || ''}: ${review.writes.length} partitions are overwritten${review.restore ? ` (${review.restore.from_backup.length} from your backup, ${review.restore.from_package.length} ${review.restore.without_package ? 'built into the app' : 'from the package'})` : ''}${review.method === 'upgrade' ? ' and the partition table is rewritten (firmware upgrade)' : ''}` },
          { tone: review.data.wipe ? 'risk' : 'ok', label: review.data.wipe ? 'Erased' : 'Kept', text: review.data.wipe
            ? 'Everything on the phone: apps, accounts, photos and files' : 'Your data: the data partition is not written' },
          { tone: 'ok', label: 'Kept', text: review.method === 'upgrade'
            ? 'IMEIs, MAC addresses and calibration (SP Flash Tool keeps the factory partitions in a firmware upgrade)'
            : 'IMEIs, MAC addresses and calibration (the factory partitions are never written)' },
        ]}
        onCancel=${() => setConfirm(false)}
        onConfirm=${() => { setConfirm(false); setDismissed(null); start(RUN, { path, wipe: review.data.wipe, typed: review.confirm_word, rescue: review.rescue ? review.serial : null, backup: review.restore ? review.restore.id : null }); }}>
        <span class="sm">${review.rescue ? 'You restart the phone by hand when asked; it' : 'The phone restarts into download mode and'} must stay connected until the install has finished.
          It cannot be cancelled once writing has started.</span>
      <//>` : null}`;
}
