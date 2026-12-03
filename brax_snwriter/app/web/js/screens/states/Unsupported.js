// Unsupported phone (S-Unsupported): an OS this beta does not support, with the reason.
import { html } from '../../html.js';
import { Note } from '../../components/Note.js';
import { RouteLink } from '../../components/RouteLink.js';

export function Unsupported({ route = null, device }) {
  return html`
    <div class="col tight">
      <span class="eyebrow">— ${route ? route.label : 'Home'}</span>
      <h1 class="h1">${route ? `${route.label} can't run on this phone.` : "This phone isn't supported in this beta."}</h1>
    </div>
    <${Note} tone="warn" title="Not supported.">${device.unsupported_reason || 'This OS build is not recognised.'}<//>
    <div class="grid2">
      <div class="card flat">
        <span class="cap">Connected</span>
        <dl class="kv sm" style="margin: 0">
          <span class="k">Model</span><span class="t1">${device.model || 'Not reported'}</span>
          <span class="k">Serial</span><span>${device.serial ? html`<span class="v">${device.serial}</span>` : '—'}</span>
          <span class="k">OS</span><span class="t1">${device.os_label || 'Unknown OS'}</span>
        </dl>
      </div>
      <div class="card flat">
        <span class="cap">Supported in this beta</span>
        <div class="row"><span class="dot ok"></span><span class="grow">BraX3 with iodéOS</span></div>
        <div class="row"><span class="dot ok"></span><span class="grow">BraX3 with Ubuntu Touch</span></div>
        <p class="xs t4">The toolkit never writes to a phone it doesn't recognise.</p>
      </div>
    </div>
    <div class="row"><${RouteLink} to="logs" className="btn s">Open logs<//></div>`;
}
