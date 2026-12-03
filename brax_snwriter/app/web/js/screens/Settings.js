// Settings & About (Settings.dc.html): theme, data folder, ADB program, SP Flash Tool folder and About. The update
// channel, toolkit updates and Expert mode are not part of this build.
import { useEffect, useState } from '../../vendor/hooks.mjs';
import { html } from '../html.js';
import { bridge } from '../bridge.js';
import { refreshState, setTheme, updateSettings, useStore } from '../store.js';
import { errorText } from '../format.js';
import { Note } from '../components/Note.js';
import { Pill } from '../components/Pill.js';

function AdbSetting({ saved }) {
  const [value, setValue] = useState(saved);
  const [status, setStatus] = useState(null); // {tone, text}
  useEffect(() => setValue(saved), [saved]);
  const changed = value.trim() !== saved;
  const save = () => {
    setStatus(null);
    updateSettings({ adb: value.trim() })
      .then(() => setStatus({ tone: 'ok', text: 'Saved. The device list uses it on its next scan.' }))
      .catch((e) => setStatus({ tone: 'risk', text: errorText(e) }));
  };
  return html`
    <div class="col tight"><span class="h3">ADB program</span>
      <span class="xs t4">Leave empty to use the ADB found on this PC. Give a full path to use another one.</span></div>
    <div class="row">
      <input class="input grow" type="text" aria-label="ADB program" value=${value} placeholder="Found automatically"
        onInput=${(e) => { setValue(e.currentTarget.value); setStatus(null); }} />
      <button type="button" class=${`btn s ${changed ? '' : 'off'}`} disabled=${!changed} onClick=${save}>Save</button>
    </div>
    ${status ? html`<${Note} tone=${status.tone}>${status.text}<//>` : null}`;
}

// The SP Flash Tool used by the factory partitions backup. Detected comes from get_state.spflash_tool.
function SpflashSetting({ saved, detected }) {
  const [value, setValue] = useState(saved);
  const [status, setStatus] = useState(null); // {tone, text}
  useEffect(() => setValue(saved), [saved]);
  const changed = value.trim() !== saved;
  const save = () => {
    setStatus(null);
    updateSettings({ spflash: value.trim() })
      .then(refreshState)
      .then(() => setStatus({ tone: 'ok', text: 'Saved.' }))
      .catch((e) => setStatus({ tone: 'risk', text: errorText(e) }));
  };
  return html`
    <div class="col tight"><span class="h3">SP Flash Tool folder</span>
      <span class="xs t4">Used by the factory partitions backup. Leave empty to look in the usual places on this PC.</span></div>
    <div class="row">
      <input class="input grow" type="text" aria-label="SP Flash Tool folder" value=${value} placeholder="Found automatically"
        onInput=${(e) => { setValue(e.currentTarget.value); setStatus(null); }} />
      <button type="button" class=${`btn s ${changed ? '' : 'off'}`} disabled=${!changed} onClick=${save}>Save</button>
    </div>
    <span class="xs t4">Detected: ${detected ? html`<span class="v" style="white-space: normal">${detected}</span>`
      : 'SP Flash Tool not found'}</span>
    ${status ? html`<${Note} tone=${status.tone}>${status.text}<//>` : null}`;
}

export function Settings() {
  const s = useStore();
  const { app } = s;
  const [error, setError] = useState(null);
  const dark = app.theme === 'dark';
  const openData = () => bridge.call('open_folder').catch((e) => setError(errorText(e)));
  return html`
    <div class="col tight">
      <span class="eyebrow">— Settings & About</span>
      <h1 class="h1">Settings and about this toolkit.</h1>
    </div>
    <div class="grid2">
      <div class="card flat">
        <span class="cap">About</span>
        <dl class="kv sm" style="margin: 0">
          <span class="k">Toolkit</span><span>${app.version ? html`<span class="v">${app.version}</span>` : '—'}${app.platform ? ` · ${app.platform}` : ''}</span>
          <span class="k">Devices</span><span class="t1">BraX3 (MediaTek MT6835)</span>
          <span class="k">Operating systems</span><span class="t1">iodéOS · Ubuntu Touch</span>
          <span class="k">Records</span><span class="t1">Stay on this PC</span>
        </dl>
      </div>
      <div class="card">
        <span class="cap">Settings</span>
        <div class="row wrap"><span class="col tight grow"><span class="h3">Theme</span><span class="xs t4">Light is the default</span></span>
          <div class="seg" role="group" aria-label="Theme">
            <button type="button" class=${dark ? '' : 'on'} onClick=${() => setTheme('light')}>Light</button>
            <button type="button" class=${dark ? 'on' : ''} onClick=${() => setTheme('dark')}>Dark</button>
          </div></div>
        <hr class="hr" />
        <div class="col tight"><span class="h3">Data folder</span>
          <span class="xs t4">Backups, records and activity logs. One timestamped folder per operation. Backups are write-once.</span></div>
        <div class="row wrap"><span class="v grow" style="padding: 9px 12px; white-space: normal">${app.data_dir || '~/BraxDeviceToolkit/'}</span>
          <button type="button" class="btn ghost s" onClick=${openData}>Open</button></div>
        ${error ? html`<${Note} tone="risk">${error}<//>` : null}
        <hr class="hr" />
        <${AdbSetting} saved=${app.adb || ''} />
        <hr class="hr" />
        <${SpflashSetting} saved=${app.spflash || ''} detected=${s.spflash_tool} />
        <hr class="hr" />
        <div class="row wrap"><span class="col tight grow"><span class="h3">Telemetry</span><span class="xs t4">There is none. No account. No tracking. No uploads.</span></span>
          <${Pill} tone="ok">Off · can't be turned on<//></div>
      </div>
    </div>`;
}
