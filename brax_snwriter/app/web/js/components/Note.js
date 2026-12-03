// Escalating warning note (Components.dc.html). tone: info | warn | risk | ok | legal.
import { html } from '../html.js';

const ICONS = {
  info: html`<circle cx="12" cy="12" r="9"/><path d="M12 11v5M12 8v.5"/>`,
  warn: html`<path d="M12 4l9 16H3z"/><path d="M12 10v4M12 17v.5"/>`,
  risk: html`<path d="M12 4l9 16H3z"/><path d="M12 10v4M12 17v.5"/>`,
  ok: html`<path d="M5 12.5l4.5 4.5L19 7.5"/>`,
  legal: html`<path d="M12 3l8 4v5c0 5-3.4 8-8 9-4.6-1-8-4-8-9V7z"/><path d="M12 9v4M12 16v.5"/>`,
};

// extra: optional content under the text, such as the legal acknowledgment checkbox.
export function Note({ tone = 'info', title, extra = null, children }) {
  const text = html`<span>${title ? html`<b>${title}</b> ` : null}${children}</span>`;
  return html`
    <div class=${`note ${tone}`}>
      <svg class="ic" viewBox="0 0 24 24" aria-hidden="true">${ICONS[tone] || ICONS.info}</svg>
      ${extra ? html`<div class="col" style="gap: 8px">${text}${extra}</div>` : text}
    </div>`;
}
