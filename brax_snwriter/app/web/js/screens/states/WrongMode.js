// Device in the wrong mode (S-WrongMode): unauthorized, recovery, bootloader or unresponsive.
import { html } from '../../html.js';
import { Pill } from '../../components/Pill.js';
import { modeInfo } from '../../components/DevicePanel.js';

const START = ['Wait for the phone to start and unlock it.', 'Leave the cable in. The toolkit picks the phone up by itself.'];
// mode -> [title, steps]
const MODES = {
  unauthorized: ['Allow this PC on the phone.', [
    'Unlock the phone.',
    'Tap Allow when it asks to trust this PC. Tick "Always allow from this computer" to skip this next time.',
    'No question on the phone? Check that USB debugging is on in Developer options, then unplug the cable and plug it in again.',
  ]],
  recovery: ['The phone is in recovery mode.', ['Choose "Reboot system now" in the recovery menu.', ...START]],
  fastboot: ['The phone is in bootloader mode.', ['Use the volume keys to choose Start, then press Power.', ...START]],
  unresponsive: ['The phone is not responding.', [
    'Unplug the cable.',
    'Check that the phone has started and is unlocked.',
    'Plug it straight into this PC again, not through a hub.',
  ]],
};

export function WrongMode({ route = null, device }) {
  const [title, steps] = MODES[device.mode] || MODES.unresponsive;
  const mode = modeInfo(device);
  return html`
    <div class="col tight">
      <span class="eyebrow">— ${route ? route.label : 'Home'}</span>
      <h1 class="h1">${title}</h1>
      <p class="lede">${route ? route.label : 'The toolkit'} needs the phone started normally, with USB debugging allowed for this PC. Nothing is written while it is in this mode.</p>
    </div>
    <div class="grid2">
      <div class="card">
        <span class="cap">What to do</span>
        ${steps.map((step, i) => html`
          <div class="row top"><span class="chip q">${i + 1}</span><span class="grow">${step}</span></div>`)}
      </div>
      <div class="card" style="align-items: center; justify-content: center; text-align: center; gap: 14px">
        <div class="phone big"></div>
        <span class="row" style="gap: 8px"><${Pill} tone=${mode.tone}>${mode.label}<//><span class="xs t4">${mode.tech}</span></span>
        ${device.serial ? html`<span class="sm">Serial <span class="v">${device.serial}</span></span>` : null}
        <div class="row" style="gap: 8px"><span class="spin"></span><span class="sm t4">Waiting for the phone to start normally</span></div>
      </div>
    </div>`;
}
