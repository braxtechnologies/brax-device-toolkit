// Reminder for an identity write that is not verified yet (state.pending_verify, kept by Python in
// identity-pending-verify.json so it survives closing the app). It can lead to the Identity screen
// and lets the user forget the write without verifying it, with a typed confirmation.
import { useState } from '../../vendor/hooks.mjs';
import { html } from '../html.js';
import { bridge } from '../bridge.js';
import { refreshState } from '../store.js';
import { errorText } from '../format.js';
import { Note } from './Note.js';
import { RouteLink } from './RouteLink.js';
import { ConfirmDialog } from './ConfirmDialog.js';

const FORGET_WORD = 'FORGET';

export function PendingVerify({ pending, busy = false, showLink = true, onForgotten = null }) {
  const [confirming, setConfirming] = useState(false);
  const [error, setError] = useState(null);
  if (!pending) return null;
  const forget = () => {
    setConfirming(false);
    setError(null);
    bridge.call('identity_forget_unverified', 'forgotten on the toolkit screen without verifying')
      .then(() => { refreshState(); if (onForgotten) onForgotten(); })
      .catch((e) => setError(errorText(e)));
  };
  const phone = pending.serial ? html`<span class="v">${pending.serial}</span>` : 'a phone';
  return html`
    <${Note} tone="warn" title="An identity write is not verified yet." extra=${html`
      <div class="row wrap" style="gap: 6px">
        ${showLink && !pending.unreadable ? html`<${RouteLink} to="identity" className="btn s">Open Write Identity<//>` : null}
        <button type="button" class=${`btn ghost s ${busy ? 'off' : ''}`} disabled=${busy}
          onClick=${() => setConfirming(true)}>Forget without verifying</button>
      </div>`}>
      ${pending.unreadable
        ? 'The toolkit was closed before a written identity was checked after a restart, and the saved details of that write cannot be read.'
        : html`Values were written to ${phone}${pending.earlier_run ? ' before the toolkit was last closed' : ''}, but not yet checked after a restart.
          Connect that phone to the same USB port and run Restart & verify. If its screen stays dark (service mode), hold the power button to restart it first.`}
      ${error ? html` <b>${error}</b>` : null}<//>
    ${confirming ? html`
      <${ConfirmDialog} eyebrow="— Forget unverified write" title="Forget this write without verifying it?"
        word=${FORGET_WORD} actionLabel="Forget" danger=${true}
        rows=${[{ tone: 'warn', label: 'Kept', text: 'The phone and the session record are not touched' }]}
        onCancel=${() => setConfirming(false)} onConfirm=${forget}>
        <span class="sm">The toolkit stops reminding you. Whether the values survive a restart stays unknown;
          the session folder under guided-sessions/ keeps the backups taken before the write.</span>
      <//>` : null}`;
}
