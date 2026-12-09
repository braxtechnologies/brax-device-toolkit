// Device seen only by its chip (S-ChipOnly: the Home "chip" view). The "Is this your BraX3?"
// choice leads to Rescue; here only what the port reports is shown.
import { html } from '../../html.js';
import { Note } from '../../components/Note.js';
import { RouteLink } from '../../components/RouteLink.js';

export function ChipOnly({ route = null, device }) {
  return html`
    <div class="col tight">
      <span class="eyebrow">— Device found by chip</span>
      <h1 class="h1">A phone was found by its chip.</h1>
      <p class="lede">A powered-off phone only reports its chip, <span class="v">${device.chip || 'unknown'}</span>. The toolkit needs to know the model before it reads or writes anything. Until then it stays read-only.</p>
    </div>
    <div class="card flat">
      <span class="cap">Read-only probe</span>
      <dl class="kv" style="margin: 0">
        <span class="k">Chip</span><span><span class="v">${device.chip || 'unknown'}</span></span>
        <span class="k">Port</span><span>${device.port ? html`<span class="v">${device.port}</span> · ` : null}${device.mode_detail || 'Flash'}</span>
        <span class="k">Written so far</span><span class="t1">Nothing</span>
      </dl>
    </div>
    <${Note} tone="info" title="The phone does not start?">
      Rescue reads it in this mode and leads you to a fix. If it does start, turn it on normally and leave the cable
      in${route ? `: ${route.label} needs it running` : ''}.<//>
    <div class="row"><${RouteLink} to="rescue" className="btn s primary">Open Rescue<//><${RouteLink} to="logs" className="btn s">Open logs<//></div>`;
}
