// Rescue (Rescue.dc.html): starts from what the user sees, not from a tool. It checks the PC and the
// cable, looks at how the phone shows up, reads its factory partitions in download mode (read-only,
// the job rescue.read of app/services/dump.py), and ends with a fix or with what to send to support.
// The reinstall itself is the Install OS screen, told through store.install_rescue which phone it is for.
import { useEffect, useState } from '../../vendor/hooks.mjs';
import { html } from '../html.js';
import { bridge } from '../bridge.js';
import { useStore, setState, setRoute } from '../store.js';
import { errorText, failure } from '../format.js';
import { Note } from '../components/Note.js';
import { Pill } from '../components/Pill.js';
import { Stepper } from '../components/Stepper.js';
import { RestartHint } from '../components/RestartHint.js';
import { RouteLink } from '../components/RouteLink.js';

const READ = 'rescue.read';
// Must match RESCUE_STEPS in app/services/dump.py.
const READ_STEPS = ['Prepare SP Flash Tool', 'Restart to download mode', 'Read partitions', 'Verify & save'];
const STAGES = ['Symptom', 'PC and cable', 'Find the phone', 'Read the phone', 'Fix'];
const SYMPTOMS = [
  { id: 'dead', name: "The phone doesn't respond", text: 'No screen, no vibration, nothing when you hold Power.',
    starts: false },
  { id: 'loop', name: 'Stuck on the logo, or restarts over and over', text: 'It begins to start and never reaches the lock screen.',
    starts: false },
  { id: 'install', name: 'An install or update failed', text: 'It stopped half-way, or the phone shows a recovery screen with an error.',
    starts: false },
  { id: 'broken', name: 'It starts, but something is broken', text: 'No signal, no Wi-Fi, a wrong or missing IMEI, apps crash.',
    starts: true },
];
const CABLE = [
  ['I am using a data cable.', 'The cable from the box, or one that has moved files before. Many cables only charge.'],
  ['The cable goes straight into the PC.', 'No hub, dock, monitor or keyboard port. On a desktop, use a port at the back.'],
  ['The phone was charged for 20 minutes.', 'A flat battery looks the same as a phone that does not start.'],
];
const MODES = { normal: 'running normally', recovery: 'on its recovery screen', unauthorized: 'running, but USB debugging is not allowed for this PC',
  flash: 'in flash mode', meta: 'in service mode', unresponsive: 'connected, but not answering' };

function percent(job) {
  return job.total ? Math.round((100 * (job.done || 0)) / job.total) : 0;
}

function Symptoms({ flow, update }) {
  return html`
    <p class="lede">Start from what you see, not from a tool. Every path ends with a fix, or with what to send to Brax support.</p>
    <div class="card">
      <span class="cap">What is wrong with the phone?</span>
      ${SYMPTOMS.map((y) => html`
        <label class="chk" key=${y.id}><input type="radio" name="symptom" checked=${flow.symptom === y.id}
          onChange=${() => update({ symptom: y.id })} />
          <span><span class="h3">${y.name}</span><br /><span class="xs t4">${y.text}</span></span></label>`)}
    </div>
    <div class="row"><span class="sp"></span>
      <button type="button" class=${`btn primary ${flow.symptom ? '' : 'off'}`} disabled=${!flow.symptom}
        onClick=${() => update({ stage: 1 })}>Continue</button></div>`;
}

function Checks({ flow, update, info, error }) {
  const ticks = flow.cable || [false, false, false];
  const tick = (index) => update({ cable: ticks.map((on, n) => (n === index ? !on : on)) });
  const setup = info && info.setup;
  const ready = !!setup && setup.ready;
  return html`
    ${error ? html`<${Note} tone="risk">${error}<//>` : null}
    <div class="card">
      <div class="row"><span class=${`dot ${ready ? 'ok' : 'warn'}`}></span>
        <span class="col tight grow"><span class="h3">${!setup ? 'Checking this PC…' : ready ? 'This PC is set up' : 'This PC is not set up yet'}</span>
          <span class="xs t4">${setup ? `Setup: ${setup.ok} of ${setup.total} OK` : ''}</span></span>
        ${setup && !ready ? html`<${RouteLink} to="pcsetup" className="btn s">Open Setup<//>` : null}</div>
      ${setup && !ready ? html`<span class="sm">Rescue reads the phone with SP Flash Tool. Fix the missing rows on the Setup
        screen, then come back.</span>` : null}
    </div>
    <div class="card">
      <span class="cap">Cable and power</span>
      ${CABLE.map(([title, text], index) => html`
        <label class="chk" key=${title}><input type="checkbox" checked=${ticks[index]} onChange=${() => tick(index)} />
          <span>${title}<br /><span class="xs t4">${text}</span></span></label>`)}
    </div>
    <div class="row"><button type="button" class="btn ghost" onClick=${() => update({ stage: 0 })}>← Symptoms</button>
      <span class="sp"></span>
      <button type="button" class=${`btn primary ${ticks.every(Boolean) && ready ? '' : 'off'}`} disabled=${!(ticks.every(Boolean) && ready)}
        onClick=${() => update({ stage: 2 })}>Continue</button></div>`;
}

function Find({ flow, update, devices }) {
  const symptom = SYMPTOMS.find((y) => y.id === flow.symptom) || SYMPTOMS[0];
  const phone = devices.length === 1 ? devices[0] : null;
  const running = phone && phone.mode === 'normal';
  return html`
    <div class="card">
      <span class="cap">How the phone shows up on this PC</span>
      ${!devices.length ? html`<div class="row"><span class="dot warn"></span><span class="grow sm">No phone is seen. That is
        expected for a phone that does not start: it only appears for a moment while it restarts.</span></div>` : null}
      ${devices.map((d) => html`
        <div class="row" key=${d.serial || d.port || d.usb_location}><span class=${`dot ${d.mode === 'normal' ? 'ok' : 'warn'}`}></span>
          <span class="grow sm">${d.model || 'BraX3'} <span class="v">${d.serial || d.port || ''}</span> is ${MODES[d.mode] || d.mode}${d.os_label ? ` (${d.os_label})` : ''}.</span></div>`)}
    </div>
    ${devices.length > 1 ? html`<${Note} tone="risk" title="Unplug every other phone.">Rescue reads the first phone that enters
      download mode, and a phone that does not start cannot be told apart from another one.<//>` : null}
    ${phone && phone.mode === 'recovery' ? html`<${Note} tone="info" title="The phone is on its recovery screen.">If this began
      after an install or update, choose Factory reset → Format data / factory reset on that screen and restart the
      phone. That erases your data and is often all it needs. If it still does not start, continue here.<//>` : null}
    ${phone && phone.mode === 'unauthorized' ? html`<${Note} tone="info" title="The phone is running.">Unlock it and allow USB
      debugging for this PC; the toolkit then sees its OS and the normal screens work.<//>` : null}
    ${running ? html`
      <div class="card">
        <span class="cap">The phone starts — fix it from a running phone</span>
        <div class="row top"><span class="col tight grow"><span class="h3">Wrong or missing IMEI</span>
          <span class="xs t4">Compare the phone with its identity backup and restore your own values.</span></span>
          <${RouteLink} to="identity" className="btn s">Open Write Identity<//></div>
        <div class="row top"><span class="col tight grow"><span class="h3">No signal, no Wi-Fi, apps crash</span>
          <span class="xs t4">Install the same OS again. Your data can be kept; the IMEIs and calibration are not written.</span></span>
          <${RouteLink} to="install" className="btn s">Open Install OS<//></div>
        <div class="row top"><span class="col tight grow"><span class="h3">Go back to an earlier backup</span>
          <span class="xs t4">Install the OS of a backup and copy your files back.</span></span>
          <${RouteLink} to="backup" className="btn s">Open Backup & Restore<//></div>
        <div class="row top"><span class="col tight grow"><span class="h3">None of this helps</span>
          <span class="xs t4">Collect the phone's logs for Brax support. Nothing on the phone changes.</span></span>
          <${RouteLink} to="logs" className="btn s">Open Logs & Support<//></div>
      </div>` : null}
    ${symptom.starts && !running ? html`<${Note} tone="info">You said the phone starts. Start it, unlock it and turn on USB
      debugging (iodéOS) or Developer mode (Ubuntu Touch); it then shows up above as running.<//>` : null}
    <div class="row wrap"><button type="button" class="btn ghost" onClick=${() => update({ stage: 1 })}>← Back</button>
      <span class="sp"></span>
      <span class="sm t4">${running ? 'It does not really start, or keeps restarting?' : 'Reading changes nothing on the phone.'}</span>
      <button type="button" class=${`btn ${running ? '' : 'primary'} ${devices.length > 1 ? 'off' : ''}`} disabled=${devices.length > 1}
        onClick=${() => update({ stage: 3 })}>Read the phone</button></div>`;
}

function Read({ flow, update, job, busy, error, onStart }) {
  const mine = job && job.kind === READ && job.id !== flow.dismissed ? job : null;
  const running = mine && mine.state === 'running';
  const at = mine ? Math.max(0, READ_STEPS.indexOf(mine.step)) : 0;
  const result = mine && mine.state === 'done' ? mine.result : null;
  return html`
    ${error ? html`<${Note} tone="risk">${error}<//>` : null}
    ${!mine ? html`
      <div class="card">
        <span class="cap">Read-only</span>
        <h2 class="h2">Read the phone's factory partitions</h2>
        <span class="sm">The toolkit catches the phone in download mode, below the operating system, and copies the seven
          factory partitions (IMEIs, MAC addresses, calibration) to this PC. Nothing is written to the phone. The copy
          says which phone this is and is the backup an install needs.</span>
        <ol class="sm" style="margin: 0; padding-left: 18px">
          <li>Leave the cable in and press Start.</li>
          <li>When asked, hold <b>Power</b> for 10–15 seconds until the phone restarts.</li>
          <li>If the screen stays dark and nothing happens, unplug the cable, wait a few seconds and plug it in again.</li>
        </ol>
        <div class="row"><button type="button" class="btn ghost" onClick=${() => update({ stage: 2 })}>← Back</button><span class="sp"></span>
          <button type="button" class=${`btn primary ${busy ? 'off' : ''}`} disabled=${busy} onClick=${onStart}>Start</button></div>
      </div>` : null}
    ${running ? html`
      <div class="card">
        <div class="row"><span class="h3 grow">${mine.step || 'Starting…'}</span>
          ${mine.step === READ_STEPS[2] ? html`<span class="h3">${percent(mine)}%</span>` : html`<span class="spin"></span>`}</div>
        <${Stepper} steps=${READ_STEPS} current=${at} />
        ${mine.step === READ_STEPS[2] ? html`<div class="bar"><i style=${`width: ${percent(mine)}%`}></i></div>` : null}
        ${mine.awaiting_restart ? html`<${RestartHint} job=${mine} mode="rescue" />` : null}
        <div class="row"><button type="button" class="btn s" onClick=${() => bridge.call('cancel_job', mine.id).catch(() => {})}>Cancel</button></div>
      </div>` : null}
    ${mine && !running && !result ? html`
      <${Note} tone="warn" title="The phone was not read.">${mine.state === 'cancelled' ? 'The reading was cancelled.' : failure(mine)}<//>
      <${Note} tone="info" title="If the phone was never caught">Try another cable and another USB port, charge the phone for
        20 minutes, then try again. If it is never seen in any mode, collect what the toolkit has for Brax support.<//>
      <div class="row"><button type="button" class="btn ghost" onClick=${() => update({ stage: 2 })}>← Back</button><span class="sp"></span>
        <button type="button" class="btn" onClick=${() => update({ stage: 4, read: null })}>What to send to support</button>
        <button type="button" class=${`btn primary ${busy ? 'off' : ''}`} disabled=${busy} onClick=${onStart}>Try again</button></div>` : null}
    ${result ? html`
      <div class="card">
        <div class="row"><span class="cap grow">Read-only probe</span><${Pill} tone="ok" dot=${false}>Nothing was written<//></div>
        <dl class="kv sm" style="margin: 0">
          <span class="k">Phone</span><span class="t1"><span class="v">${result.serial}</span> — ${result.known_phone
            ? 'the phone of an earlier backup on this PC (same Bluetooth MAC)' : 'no earlier backup of this phone is on this PC'}</span>
          <span class="k">Factory partitions</span><span class="t1">${Object.keys(result.partitions || {}).length} read and checked</span>
          <span class="k">Wi-Fi MAC</span><span class="t1 v">${(result.macs && result.macs.wifi_mac) || 'not readable'}</span>
          <span class="k">Bluetooth MAC</span><span class="t1 v">${(result.macs && result.macs.bt_mac) || 'not readable'}</span>
          <span class="k">Saved in</span><span class="t1 v" style="overflow-wrap: anywhere">dumps/${result.record_id}</span>
        </dl>
        <span class="sm">${result.macs ? 'The phone answers below its operating system and its factory records are readable, so the hardware works: what does not start is the system, which an install replaces.'
          : 'The phone answers below its operating system, but its factory MAC addresses could not be read. An install can still be tried; tell Brax support about this.'}</span>
      </div>
      <div class="row"><span class="sp"></span>
        <button type="button" class="btn primary" onClick=${() => update({ stage: 4, read: { serial: result.serial, record_id: result.record_id, known: result.known_phone } })}>See how to fix it</button></div>` : null}`;
}

function Fix({ flow, update, recovery }) {
  const read = flow.read;
  const symptom = SYMPTOMS.find((y) => y.id === flow.symptom) || SYMPTOMS[0];
  const reinstall = () => {
    setState({ install_rescue: { serial: read.serial, record_id: read.record_id }, install_intent: null });
    setRoute('install');
  };
  return html`
    ${recovery ? html`<${Note} tone="warn" title="Writes are locked.">An earlier write did not finish. Confirm on the Recovery
      screen that you want to go on before installing. <${RouteLink} to="recovery" className="btn s">Open Recovery<//><//>` : null}
    ${read ? html`
      <div class="card">
        <div class="row"><span class="h3 grow">Reinstall an OS</span><${Pill} tone="acc" dot=${false}>Recommended<//></div>
        <span class="sm">Installs iodéOS or Ubuntu Touch on <span class="v">${read.serial}</span> with a firmware upgrade.
          Everything on the phone is erased; the IMEIs, MAC addresses and calibration are kept. You choose the
          package and confirm on the Install OS screen.</span>
        <div class="row"><span class="sp"></span><button type="button" class="btn primary" onClick=${reinstall}>Choose the OS to install</button></div>
      </div>` : html`
      <${Note} tone="info" title="The phone was not read, so nothing can be installed from here.">An install needs the factory
        partitions of the phone first. <button type="button" class="btn s" onClick=${() => update({ stage: 3 })}>Read the phone</button><//>`}
    <div class="card flat">
      <span class="h3">Restore the device image</span>
      <span class="sm t4">Writing a device image backup back to the phone is not in this build.</span>
    </div>
    <div class="card">
      <span class="h3">If none of this works — what to send to Brax support</span>
      <div class="row top"><span class="dot ok" style="margin-top: 6px"></span><span class="grow sm">The symptom: ${symptom.name.toLowerCase()}.</span></div>
      ${read ? html`<div class="row top"><span class="dot ok" style="margin-top: 6px"></span><span class="grow sm">The phone:
        <span class="v"> ${read.serial}</span>, and the logs of the reading in <span class="v">dumps/${read.record_id}/spflash-logs</span>.
        Do not send the <span class="v">.img</span> files: they hold your IMEIs.</span></div>` : null}
      <div class="row top"><span class="dot ok" style="margin-top: 6px"></span><span class="grow sm">The toolkit's activity log, saved from
        Logs & Support.</span></div>
      <div class="row wrap">
        ${read ? html`<button type="button" class="btn s" onClick=${() => bridge.call('open_folder', `dumps/${read.record_id}`).catch(() => {})}>Open the record</button>` : null}
        <${RouteLink} to="logs" className="btn s">Open Logs & Support<//></div>
    </div>
    <div class="row"><button type="button" class="btn ghost" onClick=${() => update({ stage: read ? 3 : 2 })}>← Back</button><span class="sp"></span>
      <button type="button" class="btn ghost" onClick=${() => update({ stage: 0, symptom: null, cable: null, read: null })}>Start over</button></div>`;
}

export function Rescue() {
  const s = useStore();
  const flow = s.rescue_flow || { stage: 0 };
  const [info, setInfo] = useState(null);
  const [error, setError] = useState(null);
  const update = (patch) => setState({ rescue_flow: { ...flow, ...patch } });
  const busy = !!s.job && s.job.state === 'running';

  useEffect(() => {
    if (flow.stage !== 1) return;
    setError(null);
    bridge.call('rescue_state').then(setInfo).catch((e) => setError(errorText(e)));
  }, [flow.stage]);

  const start = () => {
    setError(null);
    update({ dismissed: null });
    bridge.call('start_job', READ, {}).catch((e) => setError(errorText(e)));
  };

  return html`
    <div class="col tight">
      <span class="eyebrow">— Rescue</span>
      <h1 class="h1">${['What do you see?', 'Check the PC and the cable.', 'Find the phone.', 'Read the phone.', 'Fix it.'][flow.stage]}</h1>
    </div>
    <${Stepper} steps=${STAGES} current=${flow.stage} />
    ${flow.stage === 0 ? html`<${Symptoms} flow=${flow} update=${update} />` : null}
    ${flow.stage === 1 ? html`<${Checks} flow=${flow} update=${update} info=${info} error=${error} />` : null}
    ${flow.stage === 2 ? html`<${Find} flow=${flow} update=${update} devices=${s.devices || []} />` : null}
    ${flow.stage === 3 ? html`<${Read} flow=${flow} update=${update} job=${s.job} busy=${busy} error=${error} onStart=${start} />` : null}
    ${flow.stage === 4 ? html`<${Fix} flow=${flow} update=${update} recovery=${s.recovery} />` : null}`;
}
