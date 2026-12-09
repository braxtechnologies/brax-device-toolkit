// Recovery required (S-Recovery): a write did not finish, so writes stay locked until someone has
// checked the phone and cleared the lock with a note. Python refuses to clear while a job runs.
import { useState } from '../../../vendor/hooks.mjs';
import { html } from '../../html.js';
import { bridge } from '../../bridge.js';
import { refreshState, useStore } from '../../store.js';
import { errorText, when } from '../../format.js';
import { Note } from '../../components/Note.js';
import { RouteLink } from '../../components/RouteLink.js';

const KINDS = {
  'identity.write': 'Identity write',
  'identity.verify': 'Identity restart & verify',
  'records.restore': 'Identity restore',
  'install.run': 'Install OS',
};

export function operationName(recovery) {
  if (!recovery.kind) return 'An operation (the lock file could not be read)';
  return KINDS[recovery.kind] || recovery.kind;
}

function Cleared() {
  return html`
    <div class="col tight">
      <span class="eyebrow">— Recovery</span>
      <h1 class="h1">No recovery needed.</h1>
      <p class="lede">There is no unfinished write. Every task is available.</p>
    </div>
    <div class="row"><${RouteLink} to="home" className="btn primary">Go to Home<//></div>`;
}

export function Recovery() {
  const s = useStore();
  const [note, setNote] = useState('');
  const [error, setError] = useState(null);
  const [clearing, setClearing] = useState(false);
  const recovery = s.recovery;
  if (!recovery) return html`<${Cleared} />`;

  const busy = !!(s.job && s.job.state === 'running');
  const ready = note.trim() && !busy && !clearing;
  const open = () => bridge.call('open_folder', recovery.record_dir || null).catch((e) => setError(errorText(e)));
  const clear = () => {
    setError(null);
    setClearing(true);
    bridge.call('clear_recovery', note.trim())
      .then(refreshState)
      .catch((e) => setError(errorText(e)))
      .finally(() => setClearing(false));
  };

  return html`
    <div class="col tight">
      <span class="eyebrow">— Recovery</span>
      <h1 class="h1">Recovery required.</h1>
      <p class="lede">A write to the phone did not finish, so the toolkit can't tell what is on the phone now. Tasks that write to a phone are locked until you have checked it.</p>
    </div>
    <div class="grid2">
      <div class="card">
        <span class="cap">What was running</span>
        <dl class="kv sm" style="margin: 0">
          <span class="k">Operation</span><span class="t1">${operationName(recovery)}</span>
          <span class="k">Started</span><span class="t1">${when(recovery.started)}</span>
          <span class="k">Record</span><span>${recovery.record_dir
            ? html`<span class="v" style="white-space: normal; overflow-wrap: anywhere">${recovery.record_dir}</span>` : 'No record folder for this operation'}</span>
        </dl>
        <span class="sp"></span>
        <div class="row"><button type="button" class="btn ghost s" onClick=${open}>${recovery.record_dir ? 'Open folder' : 'Open data folder'}</button></div>
      </div>
      <div class="card flat">
        <span class="cap">What happened</span>
        <p class="sm">The operation failed, was cancelled or the app closed while it was changing the phone. The toolkit left this lock so nothing else writes to the phone before someone checks it. The lock stays after the app restarts.</p>
        <p class="sm">Your backups are not touched. Each one is in its own folder under <span class="v">snapshots/</span>.</p>
      </div>
    </div>
    <div class="card">
      <span class="cap">Check the phone</span>
      <div class="row top"><span class="chip q">1</span><span class="grow">If the screen stays dark, the phone may still be in service mode. Hold Power until it restarts, with the cable in.</span></div>
      <div class="row top"><span class="chip q">2</span><span class="grow">Let it start and check it works: mobile signal, calls, Wi-Fi.</span></div>
      <div class="row top"><span class="chip q">3</span><span class="grow">Dial <span class="v">*#06#</span> and check that the IMEIs are the ones you expect.</span></div>
      <hr class="hr" />
      <label class="lbl" for="recovery-note">What did you check?</label>
      <input id="recovery-note" class="input" type="text" value=${note} placeholder="For example: phone starts, IMEIs match the backup"
        onInput=${(e) => setNote(e.currentTarget.value)} />
      <span class="xs t4">Your note is saved in the activity log when the lock is cleared.</span>
      ${busy ? html`<${Note} tone="info">Wait until the running operation has finished.<//>` : null}
      ${error ? html`<${Note} tone="risk">${error}<//>` : null}
      <div class="row wrap">
        <button type="button" class=${`btn primary ${ready ? '' : 'off'}`} disabled=${!ready} onClick=${clear}>I've checked the phone — clear the lock</button>
        <span class="sp"></span>
        <${RouteLink} to="logs" className="btn ghost">Open logs<//>
      </div>
    </div>`;
}
