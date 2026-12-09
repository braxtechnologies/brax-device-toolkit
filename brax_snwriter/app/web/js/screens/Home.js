// Home (Home.dc.html): the connected phone, its backups and what to do next. Without a usable
// phone it shows the matching device state screen. The update card is not part of this build.
import { useEffect, useState } from '../../vendor/hooks.mjs';
import { html } from '../html.js';
import { bridge } from '../bridge.js';
import { useStore } from '../store.js';
import { when } from '../format.js';
import { deviceState } from '../deviceState.js';
import { Note } from '../components/Note.js';
import { Pill } from '../components/Pill.js';
import { RouteLink } from '../components/RouteLink.js';
import { PendingVerify } from '../components/PendingVerify.js';
import { NoDevice } from './states/NoDevice.js';
import { ChipOnly } from './states/ChipOnly.js';
import { WrongMode } from './states/WrongMode.js';
import { operationName } from './states/Recovery.js';

const STATE_VIEWS = { none: NoDevice, chip: ChipOnly, wrongmode: WrongMode };
const BACKUP_ICON = 'M4 7h16v13H4zM4 7l2-3h12l2 3M12 11v5M9.5 14l2.5 2.5 2.5-2.5';
const WARN_ICON = 'M12 4l9 16H3zM12 10v4M12 17v.5';

function icon(path) {
  return html`<svg class="ic" viewBox="0 0 24 24" aria-hidden="true"><path d=${path}/></svg>`;
}

function RecoveryChoice({ recovery }) {
  return html`
    <${RouteLink} to="recovery" className="choice">
      <span class="chip">${icon(WARN_ICON)}</span>
      <span class="col tight grow"><span class="h3">Recovery required</span>
        <span class="sm">${operationName(recovery)} did not finish. Tasks that write to a phone are locked until you check it.</span></span>
      <${Pill} tone="risk">Locked<//>
      <span class="btn primary s">Open recovery</span>
    <//>`;
}

function ProtectChoice() {
  return html`
    <${RouteLink} to="backup" className="choice">
      <span class="chip q">${icon(BACKUP_ICON)}</span>
      <span class="col tight grow"><span class="h3">Protect this device — no identity backup yet</span>
        <span class="sm">Its IMEIs are only on the phone. Backing them up changes nothing on the phone.</span></span>
      <${Pill} tone="warn">Not backed up<//>
      <span class="btn s">Back up</span>
    <//>`;
}

function headline(device, recovery, support, latest) {
  if (device.supported === false) return "This phone isn't supported in this beta.";
  const name = device.model || 'BraX3';
  if (recovery) return `${name} needs a check first.`;
  if (latest) return `${name} is connected and protected.`;
  if (support && support.supported && latest === null) return `${name} is connected, not yet protected.`;
  return `${name} is connected.`;
}

function Connected({ device, recovery, pending, busy }) {
  const [support, setSupport] = useState(null);
  const [latest, setLatest] = useState(undefined); // undefined until known
  const [records, setRecords] = useState([]);
  const serial = device.serial;

  useEffect(() => {
    let live = true;
    setLatest(undefined);
    bridge.call('records_support').then((v) => { if (live) setSupport(v); }).catch(() => { if (live) setSupport(null); });
    bridge.call('latest_identity', serial).then((v) => { if (live) setLatest(v || null); }).catch(() => {});
    bridge.call('records_list').then((v) => { if (live) setRecords(v || []); }).catch(() => {});
    return () => { live = false; };
  }, [serial, device.supported, busy]);

  const protect = !recovery && support && support.supported && latest === null;
  return html`
    <div class="col tight">
      <span class="eyebrow">— Home</span>
      <h1 class="h1">${headline(device, recovery, support, latest)}</h1>
    </div>
    ${device.supported === false ? html`<${Note} tone="warn" title="Not supported.">${device.unsupported_reason || 'This OS build is not recognised.'}<//>` : null}
    <span class="cap">Recommended next</span>
    ${recovery || protect || pending ? html`
      <div class="col" style="gap: 10px">
        ${recovery ? html`<${RecoveryChoice} recovery=${recovery} />` : null}
        <${PendingVerify} pending=${pending} busy=${busy} />
        ${protect ? html`<${ProtectChoice} />` : null}
      </div>` : html`<span class="sm t4">Nothing needs doing right now.</span>`}
    <div class="grid2">
      <div class="card">
        <span class="cap">This device</span>
        <dl class="kv" style="margin: 0">
          <span class="k">Model</span><span class="t1">${device.model || 'Not reported'}</span>
          <span class="k">Serial</span><span>${serial ? html`<span class="v">${serial}</span>` : '—'}</span>
          <span class="k">OS</span><span class="t1">${device.os_label || 'Unknown OS'}</span>
          <span class="k">Firmware profile</span><span class="row" style="gap: 8px"><span class="t1">${device.profile || '—'}</span>
            ${device.supported ? html`<${Pill} tone="ok">Supported<//>` : null}</span>
          <span class="k">USB</span><span class="t1">${device.usb_location ? `Port ${device.usb_location}` : '—'}</span>
        </dl>
      </div>
      <div class="card">
        <span class="cap">Backups for this serial</span>
        <div class="row"><span class=${`dot ${latest ? (latest.verified ? 'ok' : 'risk') : 'warn'}`}></span><span class="grow t1">Identity</span>
          <span class="sm">${latest ? `${when(latest.created)} · ${latest.verified ? 'verified' : 'checksum mismatch'}` : 'None yet'}</span></div>
        ${[['image', 'Device image'], ['full', 'Full backup']].map(([kind, label]) => {
          const last = records.find((r) => r.kind === kind && r.serial === serial) || null;
          return html`
            <div class="row"><span class=${`dot ${last ? (last.verified ? 'ok' : 'risk') : 'warn'}`}></span><span class="grow t1">${label}</span>
              <span class="sm">${last ? `${when(last.created)} · ${last.verified ? 'verified' : 'checksum mismatch'}` : 'None yet'}</span></div>`;
        })}
        <hr class="hr" />
        <div class="row wrap">
          <${RouteLink} to="backup" className="btn s">Open backups<//>
          <${RouteLink} to="logs" className="btn ghost s">Open logs<//>
        </div>
      </div>
    </div>`;
}

export function Home() {
  const s = useStore();
  const View = STATE_VIEWS[deviceState(s.device)];
  const busy = !!(s.job && s.job.state === 'running');
  if (View) {
    return html`
      <${View} device=${s.device} />
      ${s.recovery || s.pending_verify ? html`<span class="cap">Recommended next</span>` : null}
      ${s.recovery ? html`<${RecoveryChoice} recovery=${s.recovery} />` : null}
      <${PendingVerify} pending=${s.pending_verify} busy=${busy} />`;
  }
  return html`<${Connected} device=${s.device} recovery=${s.recovery} pending=${s.pending_verify} busy=${busy} />`;
}
