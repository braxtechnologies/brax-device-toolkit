// Status pill (Components.dc.html). tone: ok | warn | risk | info | ver | acc, or none for neutral.
import { html } from '../html.js';

export function Pill({ tone = '', dot = true, className = '', children }) {
  const cls = ['pill', tone, dot ? '' : 'nodot', className].filter(Boolean).join(' ');
  return html`<span class=${cls}>${children}</span>`;
}
