// Stand-in for screens that are ported later in this milestone.
import { html } from '../html.js';

export function Placeholder({ route }) {
  return html`
    <div class="col tight">
      <span class="eyebrow">— ${route.label}</span>
      <h1 class="h1">${route.label}</h1>
      <p class="lede">This screen is being moved to the new interface and will appear here soon.</p>
    </div>`;
}
