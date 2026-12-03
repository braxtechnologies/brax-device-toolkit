// Risky-write stepper (Components.dc.html).
// steps: labels in order. current: index of the active step. failedAt: index of a stopped step.
import { html } from '../html.js';

export function Stepper({ steps, current = 0, failedAt = null }) {
  return html`
    <ol class="stepper" style="margin: 0; padding: 0; list-style: none">
      ${steps.map((label, i) => {
        const failed = failedAt === i;
        const done = !failed && (failedAt !== null ? i < failedAt : i < current);
        const on = !failed && failedAt === null && i === current;
        const cls = failed ? 'st bad' : done ? 'st done' : on ? 'st on' : 'st';
        const n = failed ? `${i + 1} · stopped` : done ? `✓ ${i + 1}` : `${i + 1}`;
        return html`
          <li class=${cls} aria-current=${on ? 'step' : null}>
            <span class="n">${n}</span><span>${label}</span>
          </li>`;
      })}
    </ol>`;
}
