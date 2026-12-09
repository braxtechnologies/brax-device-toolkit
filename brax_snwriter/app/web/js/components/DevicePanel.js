// Device panel under the header (TopBar.dc.html). Reads a DeviceSnapshot-shaped object.
import { useState } from '../../vendor/hooks.mjs';
import { html } from '../html.js';
import { Pill } from './Pill.js';

// mode -> [label, pill tone, chip-specific name, hint]
const MODES = {
  normal: ['Normal', 'ok', 'ADB · Android', 'Ready for backup and updates'],
  recovery: ['Recovery', 'info', 'recovery', 'The phone shows its recovery menu'],
  fastboot: ['Bootloader', 'info', 'fastboot', 'Hold Volume down + Power to get here'],
  meta: ['Service', 'ver', 'META', 'The screen stays dark in this mode'],
  flash: ['Flash', 'acc', 'BROM / Preloader', 'Power off, then plug in the cable'],
  unauthorized: ['Unauthorized', 'warn', 'ADB', 'Tap Allow on the phone to trust this PC'],
  unresponsive: ['Unresponsive', 'risk', '—', 'Unplug the phone and plug it in again'],
};

const BOOTLOADER = {
  locked: ['Locked', 'Verified boot is on'],
  unlocked: ['Unlocked', 'Verified boot is off'],
  unknown: ['Unknown', 'Not reported in this mode'],
};

export function modeInfo(device) {
  const [label, tone, tech, hint] = MODES[device.mode] || MODES.unresponsive;
  const chipTech = device.mode === 'flash' && device.mode_detail ? device.mode_detail : tech;
  return { label, tone, tech: chipTech, hint };
}

export function panelState(device) {
  if (!device) return 'none';
  if (!device.serial && (device.chip || device.mode === 'flash')) return 'chip';
  if (device.mode === 'unauthorized') return 'unauthorized';
  return device.supported === false ? 'unsupported' : 'connected';
}

// The phone icon shows the OS screen of a running iodéOS or Ubuntu Touch phone (styles/chrome.css).
const OS_SCREENS = ['iodeos', 'ubuntu-touch'];
export function phoneClass(device, extra = '') {
  const os = device.mode === 'normal' && OS_SCREENS.includes(device.os_family) ? `os-${device.os_family}` : '';
  return ['phone', extra, os].filter(Boolean).join(' ');
}

const chevron = html`<svg class="ic" viewBox="0 0 24 24" aria-hidden="true" style="width: 12px; height: 12px"><path d="M6 9l6 6 6-6"/></svg>`;

function NoDevice() {
  return html`
    <div class="tb-c full">
      <div class="phone offp" style="opacity: 0.45"></div>
      <div class="col tight grow">
        <div class="tb-big">Connect your phone</div>
        <div class="sm">Use the data cable that came with the phone, plugged straight into this PC — no USB hub. The toolkit detects it automatically.</div>
      </div>
      <span class="row" style="gap: 8px"><span class="spin"></span><span class="sm t4">Waiting for a device</span></span>
    </div>`;
}

function ChipOnly({ device }) {
  return html`
    <div class="tb-c full">
      <div class="phone offp"></div>
      <div class="col tight grow">
        <div class="tb-big">Unidentified device · chip ${device.chip || 'unknown'}</div>
        <div class="sm">The phone is powered off or not starting, so it only reports its chip.${device.port ? html` Port <span class="v">${device.port}</span>` : null}</div>
      </div>
      <${Pill} tone="warn">Flash · ${device.mode_detail || 'BROM'}<//>
      <${Pill}>Model not confirmed<//>
    </div>`;
}

function Unauthorized({ device }) {
  return html`
    <div class="tb-c full">
      <div class="phone"></div>
      <div class="col tight grow">
        <div class="tb-big">Allow this PC on the phone</div>
        <div class="sm">The phone is connected but does not trust this PC yet. Unlock it and tap <b class="t1">Allow</b> when it asks about USB debugging.${device.serial ? html` Serial <span class="v">${device.serial}</span>` : null}</div>
      </div>
      <${Pill} tone="warn">Unauthorized · ADB<//>
    </div>`;
}

function DeviceMenu({ devices, selected, onSelect }) {
  return html`
    <div class="card tb-menu" role="menu">
      <div class="cap" style="padding: 8px 10px 4px">Connected devices</div>
      ${devices.map((d) => {
        const active = d.serial === selected;
        return html`
          <button type="button" role="menuitem" class=${`choice ${active ? 'on' : ''}`} style="padding: 10px 12px"
            onClick=${() => onSelect(d.serial)}>
            <div class=${phoneClass(d, d.mode === 'normal' ? 'mini' : 'mini offp')}></div>
            <span class="col tight grow">
              <span class="h3">${d.model || 'Unidentified device'}${d.os_label ? ` · ${d.os_label}` : ''}</span>
              <span class="xs">${d.serial ? html`<span class="v">${d.serial}</span> · ` : null}${modeInfo(d).label}</span>
            </span>
            ${active ? html`<${Pill} tone="acc" dot=${false}>Active<//>` : null}
          </button>`;
      })}
      <div class="xs t4" style="padding: 6px 10px 8px">Operations always run on the active device only. Its serial is shown in every confirmation.</div>
    </div>`;
}

const LOCK = 'M6 11h12v9H6zM8 11V8a4 4 0 0 1 8 0v3';

function Connected({ device, devices, onSelectDevice, lock }) {
  const [open, setMenuOpen] = useState(false);
  const menuOpen = open && !lock;   // a task or a flow holds this phone: the list of phones stays closed
  const mode = modeInfo(device);
  const [blName, blHint] = BOOTLOADER[device.bootloader] || BOOTLOADER.unknown;
  const unsupported = device.supported === false;
  const battery = typeof device.battery === 'number' ? device.battery : null;
  const select = (serial) => {
    setMenuOpen(false);
    if (serial !== device.serial) onSelectDevice(serial);
  };

  return html`
    <div class="tb-c">
      <div class=${phoneClass(device)}></div>
      <div class="col tight grow">
        <div class="tb-big">${device.model || 'Unidentified device'}</div>
        ${device.serial ? html`<div class="sm">Serial <span class="v">${device.serial}</span></div>` : null}
        ${devices.length > 1 && !lock ? html`
          <button type="button" class="tb-x devs" aria-expanded=${menuOpen ? 'true' : 'false'}
            onClick=${() => setMenuOpen(!menuOpen)}>${devices.length} devices connected ${chevron}</button>` : null}
        ${devices.length > 1 && lock ? html`
          <span class="tb-x devs off" title=${lock} style="cursor: default">
            <svg class="ic" viewBox="0 0 24 24" aria-hidden="true" style="width: 12px; height: 12px"><path d=${LOCK}/></svg>
            Locked to this phone · ${devices.length} connected</span>
          <span class="xs t4">${lock}</span>` : null}
      </div>
    </div>
    <div class="tb-c">
      <span class="cap">Operating system</span>
      <span class="row wrap" style="gap: 4px 8px">
        <span class="tb-big">${device.os_label || 'Unknown OS'}</span>
        ${unsupported ? html`<${Pill} tone="risk">Not supported<//>` : null}
      </span>
      ${unsupported
        ? html`<span class="xs c-risk">${device.unsupported_reason || 'This OS build is not recognised'}</span>`
        : html`<span class="xs">Supported in this beta</span>`}
    </div>
    <div class="tb-c wide">
      <span class="cap">Connection</span>
      <span class="row" style="gap: 8px"><${Pill} tone=${mode.tone}>${mode.label}<//><span class="xs t4">${mode.tech}</span></span>
      <span class="xs">${mode.hint}</span>
    </div>
    <div class="tb-c">
      <span class="cap">Bootloader</span>
      <span class="row" style="gap: 8px">
        <svg class="ic" viewBox="0 0 24 24" aria-hidden="true"><rect x="5" y="11" width="14" height="9" rx="1"/><path d=${device.bootloader === 'unlocked' ? 'M8 11V8a4 4 0 0 1 7.5-2' : 'M8 11V8a4 4 0 0 1 8 0v3'}/></svg>
        <span class="tb-big">${blName}</span>
      </span>
      <span class="xs">${blHint}</span>
    </div>
    <div class="tb-c narrow">
      <span class="cap">Battery</span>
      <span class="tb-big">${battery === null ? '—' : `${battery}%`}</span>
      ${battery === null ? null : html`<div class=${`bar ${battery >= 50 ? 'ok' : ''}`} style="height: 4px"><i style=${`width: ${battery}%`}></i></div>`}
    </div>
    ${menuOpen ? html`<${DeviceMenu} devices=${devices} selected=${device.serial} onSelect=${select} />` : null}`;
}

export function DevicePanel({ device, devices = [], onSelectDevice, lock = null }) {
  const kind = panelState(device);
  return html`
    <div class="tb-d" aria-label="Device">
      ${kind === 'none' ? html`<${NoDevice} />` : null}
      ${kind === 'chip' ? html`<${ChipOnly} device=${device} />` : null}
      ${kind === 'unauthorized' ? html`<${Unauthorized} device=${device} />` : null}
      ${kind === 'connected' || kind === 'unsupported'
        ? html`<${Connected} device=${device} devices=${devices} onSelectDevice=${onSelectDevice} lock=${lock} />` : null}
    </div>`;
}
