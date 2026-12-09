// Restore points (Backup & Restore → Restore): the selected phone's backups grouped by the OS they were
// made on, and the guided way back to each: 1 install that OS (Install OS) or write back its device image,
// 2 copy the files of its My data backup back. The identity is restored on its own, from a factory
// partitions backup (job restore.identity). Rules: app/services/rollback.py, userdata.py and install.py.
import { useEffect, useState } from '../../vendor/hooks.mjs';
import { html } from '../html.js';
import { bridge } from '../bridge.js';
import { setRoute, setState } from '../store.js';
import { errorText, failure, when } from '../format.js';
import { Note } from '../components/Note.js';
import { Pill } from '../components/Pill.js';
import { Stepper } from '../components/Stepper.js';
import { ConfirmDialog } from '../components/ConfirmDialog.js';
import { RouteLink } from '../components/RouteLink.js';

const RESTORE = 'records.data_restore';
// Must match RESTORE_STEPS in app/services/userdata.py.
const RESTORE_STEPS = ['Check the backup', 'Check the phone', 'Copy files', 'Verify'];
const FULL = 'records.full_restore';
// Must match RESTORE_STEPS in app/services/fulldata.py.
const FULL_STEPS = ['Check the backup', 'Check the phone', 'Write everything back', 'Restart the phone'];
const IDENTITY = 'restore.identity';
// Must match IDENTITY_STEPS in app/services/install.py.
const IDENTITY_STEPS = ['Check everything again', 'Restart to download mode', 'Write the identity', 'First start'];
const CHECK_TONE = { pass: 'ok', warn: 'warn', block: 'risk' };

// The identity (IMEIs, MAC addresses, calibration) does not belong to an OS. Writing a factory partitions
// backup back with SP Flash Tool is refused by the phone (nvdata), so the card points to Write Identity
// (META mode) while services/install.py IDENTITY_RESTORE_WORKS is off; the restore below stays behind it.
function IdentityCard({ dumps, busy, works, onRestore }) {
  if (!works) {
    return html`
      <div class="card flat">
        <div class="row"><h2 class="h2 grow">Identity</h2><${Pill} tone="info" dot=${false}>IMEIs · MAC addresses · calibration<//></div>
        <span class="sm">An OS install and a device image restore never touch the identity. To write the IMEIs, MAC
          addresses and serial, use Write Identity: it writes them in service mode on Ubuntu Touch. A factory partitions
          backup cannot be written back with SP Flash Tool, because the phone refuses a plain write of nvdata.${dumps.length
          ? ` Your newest factory partitions backup: ${when(dumps[0].created)}.` : ''}</span>
        <div class="row"><${RouteLink} to="identity" className="btn s">Open Write Identity<//></div>
      </div>`;
  }
  return html`
    <div class="card flat">
      <div class="row"><h2 class="h2 grow">Identity</h2><${Pill} tone="info" dot=${false}>IMEIs · MAC addresses · calibration<//></div>
      <span class="sm">Writes the factory partitions of a factory partitions backup back to this phone (proinfo, nvram,
        nvdata, nvcfg, protect1, protect2, persist) with SP Flash Tool. Nothing else is written: the OS and your files
        stay. Only to the phone the backup was read from. To type new values instead, use Write Identity.</span>
      ${dumps.length ? dumps.slice(0, 3).map((d) => html`
        <div class="row wrap">
          <span class="sm grow">Factory partitions backup of ${when(d.created)}<span class="xs t4"> · ${d.id}</span></span>
          <button type="button" class=${`btn s ${busy ? 'off' : ''}`} disabled=${busy} onClick=${() => onRestore(d.id)}>Restore the identity…</button>
        </div>`) : html`<span class="sm t4">There is no verified factory partitions backup of this phone on this PC.</span>`}
    </div>`;
}

function IdentityJob({ job, onDone }) {
  const at = Math.max(0, IDENTITY_STEPS.indexOf(job.step));
  const running = job.state === 'running';
  const r = job.result || {};
  const first = r.first_start || {};
  return html`
    <div class="card sel">
      <div class="row"><span class="h3 grow">Identity restore</span>${running ? html`<span class="spin"></span>` : null}</div>
      <${Stepper} steps=${IDENTITY_STEPS} current=${job.state === 'done' ? IDENTITY_STEPS.length : at}
        failedAt=${job.state === 'failed' || job.state === 'cancelled' ? at : null} />
      ${job.state === 'done' ? html`
        <${Note} tone="ok" title="The identity was written back.">${(r.partitions || []).join(' · ')}. ${r.check}<//>
        <${Note} tone=${first.confirmed === true ? 'ok' : 'info'}>${first.message}<//>` : null}
      ${job.state === 'failed' ? html`<${Note} tone=${job.nothing_written ? 'info' : 'risk'}
        title=${job.nothing_written ? 'Nothing was written to the phone.' : 'The identity restore stopped while writing.'}>${failure(job)}<//>` : null}
      ${job.state === 'cancelled' ? html`<${Note} tone="info" title="Cancelled.">Nothing was written to the phone.<//>` : null}
      <div class="row">${running
        ? html`<button type="button" class="btn ghost s" onClick=${() => bridge.call('cancel_job', job.id).catch(() => {})}>Cancel</button>`
        : html`<button type="button" class="btn s" onClick=${onDone}>Done</button>`}</div>
    </div>`;
}

function mib(bytes) {
  return bytes >= 2 ** 30 ? `${(bytes / 2 ** 30).toFixed(1)} GiB` : `${(bytes / 2 ** 20).toFixed(1)} MiB`;
}

function Step({ n, done, title, children }) {
  return html`
    <div class="row top"><span class=${`chip ${done ? 'ok' : 'q'}`}>${done ? '✓' : n}</span>
      <span class="col tight grow"><span class="h3">${title}</span>${children}</span></div>`;
}

function FullJob({ job, onDone }) {
  const at = Math.max(0, FULL_STEPS.indexOf(job.step));
  const running = job.state === 'running';
  const r = job.result || {};
  const pct = job.total ? Math.round((100 * (job.done || 0)) / job.total) : 0;
  return html`
    <div class="card sel">
      <div class="row"><span class="h3 grow">Full restore</span>${running ? html`<span class="spin"></span>` : null}</div>
      <${Stepper} steps=${FULL_STEPS} current=${job.state === 'done' ? FULL_STEPS.length : at}
        failedAt=${job.state === 'failed' || job.state === 'cancelled' ? at : null} />
      ${running && (job.step === FULL_STEPS[0] || job.step === FULL_STEPS[2]) ? html`<div class="bar"><i style=${`width: ${pct}%`}></i></div>` : null}
      ${running && job.step === FULL_STEPS[3] ? html`<span class="sm">The phone is restarting. Leave the cable in.</span>` : null}
      ${job.state === 'done' ? html`
        <${Note} tone="ok" title="Everything was written back.">${r.note}${r.back ? '' : ' The phone has not come back over USB yet: if its screen stays dark, hold Power for 10–15 s.'}<//>` : null}
      ${job.state === 'failed' ? html`<${Note} tone="risk" title=${job.nothing_written ? 'Stopped. Nothing was written to the phone.' : 'The restore stopped.'}>${failure(job)}<//>` : null}
      ${job.state === 'cancelled' ? html`<${Note} tone="warn" title="Cancelled.">${job.recovery_required
        ? 'Part of the backup may be written. Run the restore again, or reinstall the OS and then restore.' : 'Nothing was written to the phone.'}<//>` : null}
      <div class="row">${running
        ? html`<button type="button" class="btn ghost s" onClick=${() => bridge.call('cancel_job', job.id).catch(() => {})}>Cancel</button>`
        : html`<button type="button" class="btn s" onClick=${onDone}>Done</button>`}</div>
    </div>`;
}

function Point({ point, running, busy, onInstall, onFiles, onImage, onFull }) {
  const pkg = point.package;
  const data = point.data;
  return html`
    <div class=${`card ${point.current ? '' : 'flat'}`}>
      <div class="row"><h2 class="h2 grow">${point.os_label}</h2>
        ${point.current ? html`<${Pill} tone="ok">The phone runs it now<//>` : html`<${Pill} tone="info" dot=${false}>Backed up ${when(point.newest)}<//>`}</div>
      <${Step} n="1" done=${point.current} title=${point.current ? `The phone runs ${point.os_label}` : `Install ${point.os_label}`}>
        ${point.current ? html`<span class="sm t4">Nothing to install.</span>` : html`
          <span class="sm">${pkg ? `The official package ${point.os_label} ${pkg.version} (${pkg.date}).` : 'No official package was found; choose a package file on the Install OS screen.'}
            ${running ? ` The phone runs another OS now, so this is a firmware upgrade that erases everything on it. Back up the files you have now first.` : ''}</span>
          <div class="row"><button type="button" class=${`btn s ${busy ? 'off' : ''}`} disabled=${busy} onClick=${() => onInstall(point.os)}>
            Open Install OS${pkg ? ` · ${point.os_label} ${pkg.version}` : ''}</button></div>`}
      <//>
      <${Step} n="2" title="Restore your files">
        ${data ? html`
          <span class="sm">My data backup of ${when(data.created)}${data.values.Files ? ` · ${data.values.Files} files` : ''}${data.values.Size
            ? ` · ${data.values.Size}` : ''}. Files already on the phone are left as they are.</span>
          <div class="row"><button type="button" class=${`btn s ${point.current ? 'primary' : ''} ${point.current && !busy ? '' : 'off'}`}
            disabled=${!point.current || busy} onClick=${() => onFiles(data.id)}>Restore my files</button>
            ${point.current ? null : html`<span class="xs t4">Available once the phone runs ${point.os_label}.</span>`}</div>`
          : html`<span class="sm t4">There is no My data backup made on ${point.os_label} for this phone.</span>`}
      <//>
      ${point.full ? html`
        <${Step} n="2b" title="Or: restore everything (apps, settings and files)">
          <span class="sm">Full backup of ${when(point.full.created)}${point.full.values.Size ? ` · ${point.full.values.Size}` : ''}. It
            replaces what is on the phone with the apps, app data, settings and files of the backup, then the phone
            restarts. Same phone and same ${point.os_label} version only.</span>
          <div class="row"><button type="button" class=${`btn s ${point.current && !busy ? '' : 'off'}`}
            disabled=${!point.current || busy} onClick=${() => onFull(point.full.id)}>Restore everything…</button>
            ${point.current ? null : html`<span class="xs t4">Available once the phone runs ${point.os_label}.</span>`}</div>
        <//>` : null}
      <${Step} n="3" done=${true} title="IMEIs and calibration stay as they are">
        <span class="sm t4">An OS install keeps the factory partitions.${point.dump ? ` Factory partitions backup: ${when(point.dump.created)}.` : ''}</span>
      <//>
      ${point.image ? html`
        <hr class="hr" />
        <div class="col tight">
          <span class="h3">Or: restore the whole system from your device image</span>
          <span class="sm">The device image of ${when(point.image.created)} holds the system exactly as it was: every system
            partition is written back, instead of the official package. It erases the phone; your files come back
            from the My data backup afterwards. IMEIs and calibration are not touched.</span>
          <div class="row"><button type="button" class=${`btn s ${busy ? 'off' : ''}`} disabled=${busy} onClick=${() => onImage(point)}>
            Restore the device image…</button></div>
        </div>` : null}
    </div>`;
}

function RestoreJob({ job, onDone }) {
  const at = Math.max(0, RESTORE_STEPS.indexOf(job.step));
  const running = job.state === 'running';
  const r = job.result || {};
  const pct = job.total ? Math.round((100 * (job.done || 0)) / job.total) : 0;
  return html`
    <div class="card sel">
      <div class="row"><span class="h3 grow">My data restore</span>${running ? html`<span class="spin"></span>` : null}</div>
      <${Stepper} steps=${RESTORE_STEPS} current=${job.state === 'done' ? RESTORE_STEPS.length : at}
        failedAt=${job.state === 'failed' || job.state === 'cancelled' ? at : null} />
      ${running && job.step === RESTORE_STEPS[2] ? html`<div class="bar"><i style=${`width: ${pct}%`}></i></div>` : null}
      ${job.state === 'done' ? html`
        <${Note} tone="ok" title=${`${r.copied} files copied to the phone.`}>${r.already_there
          ? `${r.already_there} were already there. ` : ''}${(r.kept_different || []).length
          ? `${r.kept_different.length} files on the phone differ from the backup and were left as they are. ` : ''}Copied into
          <span class="v"> ${r.root}</span>.<//>` : null}
      ${job.state === 'failed' ? html`<${Note} tone="risk" title="The restore stopped.">${failure(job)}<//>` : null}
      ${job.state === 'cancelled' ? html`<${Note} tone="warn" title="Cancelled.">Files copied so far stay on the phone; run the
        restore again to copy the rest.<//>` : null}
      <div class="row">${running
        ? html`<button type="button" class="btn ghost s" onClick=${() => bridge.call('cancel_job', job.id).catch(() => {})}>Cancel</button>`
        : html`<button type="button" class="btn s" onClick=${onDone}>Done</button>`}</div>
    </div>`;
}

export function RestorePoints({ device, job, busy }) {
  const [answer, setAnswer] = useState(null);
  const [error, setError] = useState(null);
  const [plan, setPlan] = useState(null);
  const [dismissed, setDismissed] = useState(null);
  const mine = job && job.kind === RESTORE && job.id !== dismissed ? job : null;
  const identityJob = job && job.kind === IDENTITY && job.id !== dismissed ? job : null;
  const fullJob = job && job.kind === FULL && job.id !== dismissed ? job : null;
  const [fullPlan, setFullPlan] = useState(null);      // the plan of a full restore
  const [dumps, setDumps] = useState([]);
  const [identity, setIdentity] = useState(null);     // the review of an identity restore

  useEffect(() => {
    let live = true;
    bridge.call('restore_points').then((a) => { if (live) setAnswer(a); }).catch((e) => { if (live) setError(errorText(e)); });
    return () => { live = false; };
  }, [device && device.serial, device && device.os_family, job && job.state]);
  useEffect(() => {
    let live = true;
    bridge.call('records_list').then((rows) => {
      if (!live) return;
      const serial = device && device.serial;
      setDumps((rows || []).filter((r) => r.kind === 'dump' && r.verified && serial && r.serial === serial)
        .sort((a, b) => (a.created < b.created ? 1 : -1)));
    }).catch(() => {});
    return () => { live = false; };
  }, [device && device.serial, job && job.state]);

  const askIdentity = (backup) => {
    setError(null);
    bridge.call('identity_restore_review', backup).then(setIdentity).catch((e) => setError(errorText(e)));
  };

  const askFiles = (record) => {
    setError(null);
    bridge.call('data_restore_plan', record).then(setPlan).catch((e) => setError(errorText(e)));
  };
  const askFull = (record) => {
    setError(null);
    bridge.call('full_restore_plan', record).then(setFullPlan).catch((e) => setError(errorText(e)));
  };
  const install = (family) => {
    setState({ install_intent: family, install_restore: null });   // the Install OS screen marks this OS in its list
    setRoute('install');
  };
  const restoreImage = (point) => {
    // The Install OS screen restores this backup: it needs the package of the same OS for the partition table.
    setState({ install_intent: point.os, install_rescue: null,
      install_restore: { record: point.image.id, os: point.os, os_label: point.os_label, created: point.image.created } });
    setRoute('install');
  };
  const points = answer ? answer.points : [];

  return html`
    <div class="col tight">
      <h2 class="h2">Go back to a backup</h2>
      <p class="sm t4">The system and your files are restored here, each on its own: the system by installing an OS or
        writing back your device image of it, your files from a My data backup. The identity is written with Write Identity.</p>
    </div>
    ${error ? html`<${Note} tone="risk">${error}<//>` : null}
    ${mine ? html`<${RestoreJob} job=${mine} onDone=${() => setDismissed(mine.id)} />` : null}
    ${identityJob ? html`<${IdentityJob} job=${identityJob} onDone=${() => setDismissed(identityJob.id)} />` : null}
    ${fullJob ? html`<${FullJob} job=${fullJob} onDone=${() => setDismissed(fullJob.id)} />` : null}
    ${answer && !answer.serial ? html`<${Note} tone="info">Connect the BraX3 to see what can be restored on it.<//>` : null}
    ${answer && answer.serial && !points.length ? html`
      <${Note} tone="info">There is no verified backup of this phone (<span class="v">${answer.serial}</span>) on this PC yet.<//>` : null}
    ${answer && answer.catalog_error && points.some((p) => !p.current) ? html`<${Note} tone="warn">${answer.catalog_error}<//>` : null}
    ${points.map((p) => html`<${Point} key=${p.os} point=${p} running=${answer.current} busy=${busy} onInstall=${install} onFiles=${askFiles} onImage=${restoreImage} onFull=${askFull} />`)}
    ${answer && answer.serial ? html`<${IdentityCard} dumps=${dumps} busy=${busy} works=${false} onRestore=${askIdentity} />` : null}
    ${identity ? html`
      <${ConfirmDialog} eyebrow="— Confirm identity restore" title=${`Write the identity of ${when(identity.backup.created)} back to ${identity.serial || 'the phone'}?`}
        word=${identity.blocked ? undefined : identity.confirm_word} actionLabel=${identity.blocked ? 'Close' : 'Restore the identity'} danger=${!identity.blocked}
        rows=${[
          ...identity.checks.filter((c) => c.level !== 'pass').map((c) => ({ tone: CHECK_TONE[c.level], label: c.level === 'block' ? 'Blocked' : 'Note', text: c.text })),
          ...(identity.blocked ? [] : [
            { tone: 'risk', label: 'Writes', text: `${identity.writes.join(' · ')} (${mib(identity.bytes)}), from the backup` },
            { tone: 'ok', label: 'Kept', text: 'The OS and your files: no other partition is written' },
          ]),
        ]}
        onCancel=${() => setIdentity(null)}
        onConfirm=${() => {
          const review = identity;
          setIdentity(null);
          if (review.blocked) return;
          setDismissed(null);
          bridge.call('start_job', IDENTITY, { backup: review.backup.id, typed: review.confirm_word }).catch((e) => setError(errorText(e)));
        }}>
        <div class="col tight">
          ${identity.checks.filter((c) => c.level === 'pass').map((c) => html`<span class="xs t4">✓ ${c.text}</span>`)}
          <span class="sm">The phone restarts into download mode${identity.family === 'ubuntu-touch' ? ' (you may be asked to unlock it)' : ''}, the
            factory partitions are written, and it restarts. Keep it connected until it has started again.</span>
        </div>
      <//>` : null}
    ${fullPlan ? html`
      <${ConfirmDialog} eyebrow="— Confirm full restore" title="Write everything of this backup back to the phone?"
        word=${fullPlan.blocked ? undefined : fullPlan.confirm_word} actionLabel=${fullPlan.blocked ? 'Close' : 'Restore everything'} danger=${!fullPlan.blocked}
        secret=${fullPlan.blocked ? null : { label: 'Passcode the phone has now', hint: 'Used once, to write as root. It is not saved.' }}
        rows=${fullPlan.blocked ? [{ tone: 'risk', label: 'Blocked', text: fullPlan.reason }] : [
          { tone: 'risk', label: 'Replaces', text: `Apps, app data, settings and files on the phone, with the backup (${fullPlan.files} files, ${mib(fullPlan.bytes)})` },
          { tone: 'warn', label: 'Passcode', text: 'After the restart the phone unlocks with the passcode it had when the backup was made.' },
          { tone: 'ok', label: 'Kept', text: 'The OS itself, the IMEIs and the calibration.' },
        ]}
        onCancel=${() => setFullPlan(null)}
        onConfirm=${(passcode) => {
          const chosen = fullPlan;
          setFullPlan(null);
          if (chosen.blocked) return;
          setDismissed(null);
          const main = document.querySelector('main');
          if (main) main.scrollTo({ top: 0, behavior: 'smooth' });
          bridge.call('start_job', FULL, { record: chosen.record_id, passcode, typed: chosen.confirm_word }).catch((e) => setError(errorText(e)));
        }}>
        <span class="sm">Meant for a phone that was just reinstalled. Keep it unlocked and connected; it restarts by itself at the end.</span>
      <//>` : null}
    ${plan ? html`
      <${ConfirmDialog} eyebrow="— Confirm restore" title="Copy your files back to the phone?" actionLabel="Restore my files"
        rows=${plan.blocked ? [{ tone: 'risk', label: 'Blocked', text: plan.reason }] : [
          { tone: 'ok', label: 'Copies', text: `${plan.files} files, ${mib(plan.bytes)}, into ${plan.root}` },
          { tone: 'ok', label: 'Kept', text: plan.rules },
          ...(plan.same_phone ? [] : [{ tone: 'warn', label: 'Note', text: `This backup was made on another phone (${plan.from_serial}).` }]),
        ]}
        onCancel=${() => setPlan(null)}
        onConfirm=${() => {
          const record = plan.record_id;
          setPlan(null);
          if (plan.blocked) return;
          setDismissed(null);
          bridge.call('start_job', RESTORE, { record }).catch((e) => setError(errorText(e)));
        }}>
        <span class="sm">The phone does not restart. Keep it unlocked and connected until the copy has finished.</span>
      <//>` : null}`;
}
