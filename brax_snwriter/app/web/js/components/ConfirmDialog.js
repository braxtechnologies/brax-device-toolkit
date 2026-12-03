// Typed-confirmation dialog (Components.dc.html).
// rows: [{tone, label, text}] for Changes / Kept / Erased. word: what the user must type.
import { useEffect, useRef, useState } from '../../vendor/hooks.mjs';
import { html } from '../html.js';
import { Pill } from './Pill.js';

export function ConfirmDialog({
  eyebrow = '— Confirm', title, rows = [], word, actionLabel, danger = false,
  onConfirm, onCancel, children,
}) {
  const [typed, setTyped] = useState('');
  const input = useRef(null);
  const cancelRef = useRef(onCancel);
  cancelRef.current = onCancel;
  const ready = !word || typed === word;

  useEffect(() => {
    if (input.current) input.current.focus();
    const onKey = (e) => { if (e.key === 'Escape') cancelRef.current(); };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, []);

  const submit = (e) => {
    e.preventDefault();
    if (ready) onConfirm();
  };
  const inputCls = `input ${typed === word ? 'good' : typed ? 'bad' : ''}`;

  return html`
    <div class="overlay">
      <form class="dialog" role="dialog" aria-modal="true" aria-label=${title} onSubmit=${submit}>
        <span class="eyebrow">${eyebrow}</span>
        <h2 class="h2">${title}</h2>
        ${rows.map((r) => html`
          <div class="row top"><${Pill} tone=${r.tone} className="w1">${r.label}<//><span class="grow sm">${r.text}</span></div>`)}
        ${children}
        ${word ? html`
          <div>
            <label class="lbl" for="confirm-typed">Type <span class="v">${word}</span> to start</label>
            <input id="confirm-typed" ref=${input} class=${inputCls} value=${typed} placeholder=${word}
              autocomplete="off" spellcheck="false" onInput=${(e) => setTyped(e.currentTarget.value)} />
          </div>` : null}
        <div class="row" style="justify-content: flex-end">
          <button type="button" class="btn ghost" onClick=${onCancel}>Cancel</button>
          <button type="submit" class=${`btn ${danger ? 'danger' : 'primary'} ${ready ? '' : 'off'}`}
            disabled=${!ready}>${actionLabel}</button>
        </div>
      </form>
    </div>`;
}
