// Logs & Support (Logs.dc.html): the support bundle of the phone's logs (collect, review, save a
// file; nothing is uploaded) and this session's app activity.
import { useEffect, useState } from '../../vendor/hooks.mjs';
import { html } from '../html.js';
import { bridge } from '../bridge.js';
import { useStore } from '../store.js';
import { clock, errorText } from '../format.js';
import { LEVEL_CLASS } from '../components/ActivityDrawer.js';
import { Note } from '../components/Note.js';
import { Pill } from '../components/Pill.js';

const COLLECT = 'support.collect';
const TITLES = { idle: 'Logs from the phone.', collecting: 'Collecting from the phone.', review: 'Review before saving.',
  saved: 'Saved on this PC.', activity: 'What the toolkit did.' };
// Personal data level of an item (level in app/services/support.py).
// Where a bundle is reported, by the OS of the phone (SUPPORT_URLS in app/services/support.py).
const FORUMS = { iodeos: 'Brax community, BraX3 iodéOS bug reports', 'ubuntu-touch': 'Brax community, BraX3 Ubuntu Touch category' };
const LEVEL_TONE = { Low: 'ok', Medium: 'warn', High: 'risk' };

/** Bytes as KB below 1 MB, otherwise MB. */
function size(bytes) {
  if (!bytes) return '—';
  return bytes < 2 ** 20 ? `${Math.max(1, Math.round(bytes / 1024))} KB` : `${(bytes / 2 ** 20).toFixed(1)} MB`;
}

function Activity({ activity }) {
  const [error, setError] = useState(null);
  const open = () => bridge.call('open_folder', 'activity').catch((e) => setError(errorText(e)));
  return html`
    <div class="card">
      <div class="row"><span class="cap grow">This session · ${activity.length} ${activity.length === 1 ? 'entry' : 'entries'}</span>
        <button type="button" class="btn ghost s" onClick=${open}>Open folder</button></div>
      ${error ? html`<${Note} tone="risk">${error}<//>` : null}
      ${activity.length ? html`
        <pre class="log">${activity.map((ln) => html`<span class="ts">${clock(ln.ts)}</span>  <span class=${LEVEL_CLASS[ln.level] || ''}>${ln.msg}</span>${'\n'}`)}</pre>`
        : html`<span class="sm t4">Nothing yet.</span>`}
    </div>
    <p class="sm t4">Each session's activity is also saved under <span class="v">activity/</span> in the toolkit's data folder.</p>`;
}

function Idle({ plan, last, busy, bugreport, setBugreport, onCollect }) {
  const items = plan ? plan.items : [];
  const offersBugreport = items.some((it) => it.id === 'bugreport');
  const shown = items.filter((it) => bugreport || it.id !== 'bugreport');
  return html`
    ${last && last.state === 'failed' ? html`<${Note} tone="risk" title="Collecting stopped.">${last.error} Nothing was saved.<//>` : null}
    ${last && last.state === 'cancelled' ? html`<${Note} tone="info">Collecting was cancelled. Nothing was saved.<//>` : null}
    <div class="grid2">
      <div class="card">
        <h2 class="h2">Collect a support bundle</h2>
        <p>One click gathers what Brax support needs to see. You review it before anything is saved. Nothing is
          uploaded: the bundle is a file you choose to send.</p>
        <div class="row wrap">${shown.map((it) => html`<span class="tag">${it.name}</span>`)}</div>
        ${plan && plan.limited ? html`<${Note} tone="info">${plan.limited}<//>` : null}
        ${offersBugreport ? html`
          <label class="chk"><input type="checkbox" checked=${bugreport} onChange=${(e) => setBugreport(e.target.checked)} />
            <span>Include a full bugreport<br /><span class="xs t4">The most complete picture for support, and the most
              personal. The phone takes a minute or more to make it.</span></span></label>` : null}
        <span class="sp"></span>
        <div class="row"><button type="button" class=${`btn primary ${plan && !busy ? '' : 'off'}`} disabled=${!plan || busy}
          onClick=${onCollect}>Collect support bundle</button>
          <span class="xs t4">${busy ? 'Another operation is running' : offersBugreport && bugreport
            ? 'A minute or two · the phone stays usable' : 'Under a minute · nothing on the phone changes'}</span></div>
      </div>
      <div class="card flat">
        <span class="cap">Works in any state</span>
        <div class="row"><span class="dot ok"></span><span class="grow">Normal mode with USB debugging or Developer mode: everything the phone lets a PC read</span></div>
        <div class="row"><span class="dot warn"></span><span class="grow">Any other mode, or no phone: what the toolkit detected and its own session</span></div>
        <p class="xs t4">The phone is only read: nothing on it is changed and it does not restart. Saved bundles are kept
          under <span class="v">support/</span> in the toolkit's data folder.</p>
      </div>
    </div>`;
}

function Collecting({ job, items, onCancel }) {
  const at = Math.max(0, items.findIndex((it) => it.name === job.step));
  const pct = items.length ? Math.round((100 * at) / items.length) : 0;
  const current = items[at];
  return html`
    <div class="card">
      <div class="row"><span class="h2 grow">Collecting ${current ? current.name : '…'} · ${Math.min(at + 1, items.length)} of ${items.length}</span>
        <span class="h2">${pct}%</span></div>
      <div class="bar" style="height: 10px"><i style=${`width: ${pct}%`}></i></div>
      ${items.map((it, i) => html`
        <div class="row">
          ${i < at ? html`<span class="dot ok"></span>` : i === at ? html`<span class="spin"></span>` : html`<span class="dot"></span>`}
          <span class=${`grow ${i === at ? 't1' : i > at ? 't4' : ''}`}>${it.name}${i === at && it.id === 'bugreport'
            ? ' — the phone decides how long this takes' : ''}</span>
          <span class="xs t4">${i < at ? 'done' : i === at && it.id === 'bugreport' ? 'usually about a minute' : ''}</span>
        </div>`)}
      <div class="row"><button type="button" class="btn" onClick=${onCancel}>Cancel — safe, nothing is saved</button></div>
    </div>`;
}

function Review({ pending, off, setOff, mask, setMask, saving, error, onSave, onDiscard, onOpen }) {
  const chosen = pending.items.filter((it) => it.available && !off[it.id]);
  const total = chosen.reduce((n, it) => n + it.size, 0);
  return html`
    <p class="lede">Nothing is saved yet. Untick anything you would rather not share. Support can still help with less;
      it may take longer.</p>
    ${pending.limited ? html`<${Note} tone="info">${pending.limited}<//>` : null}
    <div class="card pad0">
      <div class="li head"><span class="cap grow">Include</span><span class="cap" style="width: 340px; flex: none">Personal data inside</span>
        <span class="cap w1">Size</span></div>
      <div class="list">
        ${pending.items.map((it) => html`
          <div class="li">
            <label class="chk grow"><input type="checkbox" checked=${it.available && !off[it.id]} disabled=${!it.available || saving}
              onChange=${(e) => setOff({ ...off, [it.id]: !e.target.checked })} />
              <span><b class=${it.available ? 't1' : 't4'}>${it.name}</b><br />
                <span class="xs t4" style="overflow-wrap: anywhere">${it.available ? it.what : it.reason}</span></span></label>
            <span class="row" style="width: 340px; flex: none; gap: 8px">
              ${it.available ? html`<${Pill} tone=${LEVEL_TONE[it.level] || ''}>${it.level}<//><span class="xs">${it.personal}</span>`
                : html`<${Pill}>Not available<//>`}</span>
            <span class="w1">${it.available ? size(it.size) : '—'}</span>
          </div>`)}
      </div>
    </div>
    ${error ? html`<${Note} tone="risk">${error}<//>` : null}
    <div class="row wrap">
      <label class="chk"><input type="checkbox" checked=${mask} disabled=${saving} onChange=${(e) => setMask(e.target.checked)} />
        <span>Mask IMEI and serial except the last 4 characters</span></label>
      <span class="sp"></span>
      <span class="sm t1">${chosen.length} of ${pending.items.length} items · ${size(total)}${mask ? ' · identifiers masked' : ''}</span>
      <button type="button" class="btn ghost s" disabled=${saving} onClick=${onOpen}>Look at the files</button>
      <button type="button" class="btn ghost" disabled=${saving} onClick=${onDiscard}>Discard</button>
      <button type="button" class=${`btn primary ${chosen.length && !saving ? '' : 'off'}`} disabled=${!chosen.length || saving}
        onClick=${() => onSave(chosen.map((it) => it.id))}>${saving ? 'Saving…' : 'Save bundle'}</button>
    </div>
    <p class="xs t4">The collected files stay in <span class="v">${pending.staging}/</span> only until you save or discard. They
      are not masked there; masking is applied to the saved bundle.</p>`;
}

function Saved({ saved, error, onShow, onSupport, onAgain }) {
  return html`
    <div class="note ok" style="padding: 18px 20px">
      <svg class="ic l" viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="9" /><path d="M8 12.500l3 3 5-6" /></svg>
      <div class="col tight"><span class="h2">Bundle saved. Nothing was uploaded.</span>
        <span>${saved.items} of ${saved.of} items · ${size(saved.size)}${saved.masked ? ' · identifiers masked' : ''} · sha256
          <span class="v"> ${saved.sha256.slice(0, 8)}…${saved.sha256.slice(-4)}</span></span></div>
    </div>
    ${error ? html`<${Note} tone="risk">${error}<//>` : null}
    <div class="grid2">
      <div class="card">
        <span class="cap">The file</span>
        <span class="v" style="white-space: normal; overflow-wrap: anywhere; align-self: flex-start">${saved.path}</span>
        <div class="row wrap"><button type="button" class="btn" onClick=${onShow}>Show in file manager</button></div>
      </div>
      <div class="card">
        <span class="cap">Send it to Brax — when you decide to</span>
        <p class="sm">Post in the ${FORUMS[saved.os] || 'Brax community'} and attach the file yourself. The toolkit
          never sends it for you.</p>
        <div class="row wrap"><button type="button" class="btn primary" onClick=${onSupport}>Open Brax support</button>
          <button type="button" class="btn ghost" onClick=${onAgain}>Collect another</button></div>
      </div>
    </div>`;
}

function Bundle({ s, setStage }) {
  const [plan, setPlan] = useState(null);
  const [pending, setPending] = useState(null);
  const [saved, setSaved] = useState(null);
  const [off, setOff] = useState({});
  const [mask, setMask] = useState(true);
  const [bugreport, setBugreport] = useState(true);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState(null);
  const [dismissed, setDismissed] = useState(null);

  const job = s.job && s.job.kind === COLLECT ? s.job : null;
  const running = !!job && job.state === 'running';
  const busy = !!s.job && s.job.state === 'running';
  const device = s.device;
  const fail = (e) => setError(errorText(e));

  // What a collection would hold changes with the phone and its mode.
  useEffect(() => {
    bridge.call('support_plan').then(setPlan).catch(fail);
  }, [device && device.serial, device && device.mode, s.app.adb]);
  // A collection waiting for review survives leaving this screen.
  useEffect(() => {
    if (running) return;
    bridge.call('support_pending').then((p) => { setPending(p); if (p) setOff({}); }).catch(fail);
  }, [job && job.id, running]);

  const stage = running ? 'collecting' : pending ? 'review' : saved ? 'saved' : 'idle';
  useEffect(() => setStage(stage), [stage]);

  const collect = () => {
    setError(null);
    setSaved(null);
    bridge.call('start_job', COLLECT, { bugreport }).catch(fail);
  };
  const save = (ids) => {
    setSaving(true);
    setError(null);
    bridge.call('support_save', ids, mask)
      .then((result) => { setSaved(result); setPending(null); })
      .catch(fail)
      .finally(() => setSaving(false));
  };
  const discard = () => {
    setError(null);
    bridge.call('support_discard').then(() => { setPending(null); setDismissed(job && job.id); }).catch(fail);
  };

  if (stage === 'collecting') {
    const items = (plan ? plan.items : []).filter((it) => bugreport || it.id !== 'bugreport');
    return html`<${Collecting} job=${job} items=${items} onCancel=${() => bridge.call('cancel_job', job.id).catch(() => {})} />`;
  }
  if (stage === 'review') {
    return html`<${Review} pending=${pending} off=${off} setOff=${setOff} mask=${mask} setMask=${setMask} saving=${saving}
      error=${error} onSave=${save} onDiscard=${discard}
      onOpen=${() => bridge.call('open_folder', pending.staging).catch(fail)} />`;
  }
  if (stage === 'saved') {
    return html`<${Saved} saved=${saved} error=${error} onShow=${() => bridge.call('open_folder', 'support').catch(fail)}
      onSupport=${() => bridge.call('open_support', saved.os).catch(fail)} onAgain=${() => { setSaved(null); setDismissed(job && job.id); }} />`;
  }
  const last = job && job.id !== dismissed && (job.state === 'failed' || job.state === 'cancelled') ? job : null;
  return html`
    ${error ? html`<${Note} tone="risk">${error}<//>` : null}
    <${Idle} plan=${plan} last=${last} busy=${busy} bugreport=${bugreport} setBugreport=${setBugreport} onCollect=${collect} />`;
}

export function Logs() {
  const s = useStore();
  const [view, setView] = useState('device');
  const [stage, setStage] = useState('idle');
  const tab = (id, label) => html`
    <button type="button" class=${view === id ? 'on' : ''} onClick=${() => setView(id)}>${label}</button>`;
  return html`
    <div class="row top wrap">
      <div class="col tight grow">
        <span class="eyebrow">— Logs & Support</span>
        <h1 class="h1">${TITLES[view === 'activity' ? 'activity' : stage]}</h1>
      </div>
      <div class="seg" role="group" aria-label="View">${tab('device', 'Device logs')}${tab('activity', 'App activity')}</div>
    </div>
    ${view === 'activity' ? html`<${Activity} activity=${s.activity} />` : html`<${Bundle} s=${s} setStage=${setStage} />`}`;
}
