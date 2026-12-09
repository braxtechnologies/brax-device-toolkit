// First run (Main.dc.html): a welcome page, then "Connect your phone" inside the app chrome.
// The "Check this PC" step links to the Setup route.
import { html } from '../html.js';
import { Pill } from '../components/Pill.js';

export function Welcome({ onNext, onSkip }) {
  return html`
    <div class="fr">
      <div class="fr-l">
        <span class="fr-brand">brax</span>
        <span class="eyebrow">— Device Toolkit</span>
        <h1 class="h1 fr-title">Your phone. Your tools.</h1>
        <p class="lede">Back up your BraX3, install iodéOS or Ubuntu Touch, and rescue a phone that does not start, from this PC. Nothing is written before a verified backup exists.</p>
        <p class="sm t4" style="font-size: 13px">No account. No telemetry. Records stay on this PC under <span class="v">~/BraxDeviceToolkit/</span></p>
        <div class="row wrap" style="margin-top: 8px">
          <button type="button" class="btn primary" style="height: 48px; padding: 0 24px" onClick=${onNext}>Connect your phone</button>
          <button type="button" class="btn ghost" onClick=${onSkip}>Skip for now →</button>
        </div>
      </div>
      <div class="fr-r">
        <span class="cap" style="color: #B9BCC4">Three steps</span>
        ${[
          ['1', 'Check this PC', 'Setup checks the tools and USB access this PC needs, and installs what is missing.'],
          ['2', 'Connect your phone', 'Plug it in with a data cable. The toolkit works out which phone it is and what state it is in.'],
          ['3', 'Protect it', 'Take a first verified backup, so anything that goes wrong later can be put right.'],
        ].map(([n, title, text]) => html`
          <div class="row top"><span class="chip">${n}</span><div class="col tight"><span class="fr-step">${title}</span><span style="color: #B9BCC4">${text}</span></div></div>`)}
        <span class="xs" style="color: #9498A3; letter-spacing: 0.01em; font-size: 13px; margin-top: 12px">Empowering people, not just devices.</span>
      </div>
    </div>`;
}

// onFinish(routeId) ends the first run and opens that route.
export function FirstRun({ device, onBack, onFinish }) {
  const found = device && device.serial && device.mode === 'normal';
  return html`
    <div class="row wrap">
      <a class="pill ok nodot" href="#pcsetup" onClick=${(e) => { e.preventDefault(); onFinish('pcsetup'); }}>1 · Check this PC</a>
      <span class="pill acc nodot">2 · Connect your phone</span>
      <span class="pill nodot">3 · Protect it</span>
    </div>
    <div class="col tight">
      <h1 class="h1">Connect your phone</h1>
      <p class="lede">Turn the phone on and unlock it. Plug it straight into this PC with a data cable.</p>
    </div>
    <div class="grid2">
      <div class="card">
        <span class="cap">On the phone</span>
        <div class="row top"><span class="chip q">1</span><span class="grow">Open <b class="t1">Settings → About phone</b> and tap <b class="t1">Build number</b> seven times.</span></div>
        <div class="row top"><span class="chip q">2</span><span class="grow">In <b class="t1">Developer options</b>, turn on <b class="t1">USB debugging</b>.</span></div>
        <div class="row top"><span class="chip q">3</span><span class="grow">Plug in the cable and tap <b class="t1">Allow</b> when the phone asks to trust this PC.</span></div>
        <p class="xs t4">On Ubuntu Touch: Settings → About → Developer mode.</p>
      </div>
      <div class="card" style="align-items: center; justify-content: center; text-align: center; gap: 16px">
        ${found ? html`
          <div class="phone big"></div>
          <${Pill} tone="ok">Connected · Normal<//>
          <h2 class="h2">${device.model || 'BraX3'} found</h2>
          <p class="sm">Serial <span class="v">${device.serial}</span>${device.os_label ? ` · ${device.os_label}` : ''}</p>
          <button type="button" class="btn primary" onClick=${() => onFinish('home')}>Go to Home</button>` : html`
          <div class="phone big offp" style="opacity: 0.5"></div>
          <div class="row" style="gap: 8px"><span class="spin"></span><span class="h3">${device ? 'Phone seen, waiting for it to start normally' : 'Waiting for a device'}</span></div>
          <div class="bar ind" style="width: 220px"><i></i></div>
          <p class="xs t4">Checking USB ports for vendor <span class="v">0e8d</span></p>`}
      </div>
    </div>
    <div class="row">
      <button type="button" class="btn ghost" onClick=${onBack}>← Back</button>
      <span class="sp"></span>
      <button type="button" class="btn ghost" onClick=${() => onFinish('home')}>Skip for now →</button>
    </div>`;
}
