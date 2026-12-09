// One app-wide state object, filled from the bridge and kept current by its events.
import { useEffect, useState } from '../vendor/hooks.mjs';
import { bridge } from './bridge.js';
import { DEFAULT_ROUTE, findRoute } from './routes.js';

const ACTIVITY_LIMIT = 500;

let state = {
  // first_run_done, adb and data_dir come from settings.json and the data root.
  app: { version: '', platform: '', theme: 'light', first_run_done: true, adb: '', spflash: '', data_dir: '',
    simulated: false },
  loaded: false,
  // 'pywebview', 'mock' (preview asked for with ?mock) or 'missing' (no Python side); null until known.
  backend: null,
  device: null,
  devices: [],
  // Why ADB could not list phones (not found or failed), or null.
  adb_error: null,
  // The SP Flash Tool launcher found from the spflash setting or the usual places, or null.
  spflash_tool: null,
  job: null,
  // Toolkit updates (update_state / 'update' events): {status, current, latest, message, done, total, auto,
  // can_install}; status is idle, checking, current, available, downloading, waiting, installed or error.
  update: null,
  recovery: null,
  // An identity write not verified yet ({serial, values, record, saved, earlier_run, unreadable}), or null.
  pending_verify: null,
  activity: [],
  // Why the active phone cannot be changed now (a screen holds it for a flow that is not a running job), or null.
  device_hold: null,
  // The OS family chosen on the Restore screen for Install OS ('iodeos' or 'ubuntu-touch'), or null.
  install_intent: null,
  // Set by Rescue: {serial, symptom} of a phone that does not start, for which Install OS then installs.
  install_rescue: null,
  // Set by Restore: {record, os, os_label, created} of the device image backup the Install OS screen restores.
  install_restore: null,
  // Where the Rescue wizard is ({stage, symptom, cable, read, dismissed}); kept while other screens are open.
  rescue_flow: null,
  route: DEFAULT_ROUTE,
};
const subscribers = new Set();

export function getState() {
  return state;
}

export function setState(patch) {
  state = { ...state, ...patch };
  for (const fn of subscribers) fn(state);
}

/** Preact hook: the current store state, re-rendering on every change. */
export function useStore() {
  const [current, setCurrent] = useState(state);
  useEffect(() => {
    subscribers.add(setCurrent);
    setCurrent(state);
    return () => subscribers.delete(setCurrent);
  }, []);
  return current;
}

export function setRoute(name) {
  if (findRoute(name)) setState({ route: name });
}

export function setTheme(theme) {
  setState({ app: { ...state.app, theme } });
  bridge.call('set_theme', theme).catch(() => {});
}

/** Saves whitelisted settings (first_run_done, adb, spflash); rejects with {code, message}. */
export async function updateSettings(changes) {
  await bridge.call('update_settings', changes);
  setState({ app: { ...state.app, ...changes } });
}

export function finishFirstRun() {
  setState({ app: { ...state.app, first_run_done: true } });
  bridge.call('update_settings', { first_run_done: true }).catch(() => {});
}

// Why the active phone cannot be changed now, or null: a running task, or a flow that holds the phone
// (Install OS, from choosing the package to the result). The Python side refuses it during a task too.
export function deviceLock(s = state) {
  if (s.job && s.job.state === 'running') return 'A task is running on this phone. You can choose another phone when it has finished or failed.';
  return s.device_hold;
}

export function holdDevice(reason) {
  if (state.device_hold !== reason) setState({ device_hold: reason });
}

export function selectDevice(serial) {
  if (deviceLock()) return Promise.resolve();
  return bridge.call('select_device', serial).catch(() => {});
}

// Python numbers its events (seq); an entry already shown, e.g. delivered both by the
// initial activity() fetch and by the bus flush, is dropped.
let lastSeq = 0;

function appendActivity(entries) {
  const fresh = entries.filter((e) => typeof e.seq !== 'number' || e.seq > lastSeq);
  for (const e of fresh) if (typeof e.seq === 'number') lastSeq = Math.max(lastSeq, e.seq);
  if (fresh.length) setState({ activity: [...state.activity, ...fresh].slice(-ACTIVITY_LIMIT) });
}

bridge.on('devices', (event) => {
  const devices = event.devices || [];
  const device = devices.find((d) => d.serial === event.selected) || devices[0] || null;
  setState({ devices, device, adb_error: event.adb_error || null });
  // The lock of an unfinished install clears itself once its phone is seen started normally
  // (Api.get_state); ask again when the phones change while a lock is shown.
  if (state.recovery) refreshState();
});
// A job event carries id, kind, state, step, done, total, result, error, awaiting_restart (the job
// waits for the user to restart the phone by hand; the screens show RestartHint), awaiting_unlock (the
// job waits for the user to unlock an Ubuntu Touch phone, which then restarts by itself; RestartHint
// says so; cleared when the job ends), restart_deadline (epoch seconds, sent with either prompt: when
// the toolkit stops waiting for the phone; RestartHint counts down to it), restart_requested
// (the phone was restarted, or the user asked to, during the job; it stays set once the job ends, so
// the Backup screen shows the Power hint only then), record_dir (the job's record folder, set when it
// ends: a failed dump's partial folder) and, once finished, nothing_written / recovery_required.
// The whole event is kept as state.job.
bridge.on('job', (event) => {
  setState({ job: event });
  // A finished job may have left or removed the recovery lock or an unverified identity write.
  if (event.state !== 'running') refreshState();
});
bridge.on('activity', (event) => appendActivity([event]));
bridge.on('update', (event) => setState({ update: event }));

/** Reloads app, device, job and recovery state from Python (or the mock). */
export async function refreshState() {
  try {
    const snapshot = await bridge.call('get_state');
    setState({
      app: { ...state.app, ...snapshot.app },
      device: snapshot.device,
      devices: snapshot.devices || [],
      adb_error: snapshot.adb_error || null,
      spflash_tool: snapshot.spflash_tool || null,
      job: snapshot.job,
      recovery: snapshot.recovery,
      pending_verify: snapshot.pending_verify || null,
    });
  } catch (err) {
    console.error('get_state failed', err);
  }
}

/** Loads the initial state and the activity so far. */
export async function loadState() {
  const backend = await bridge.kind();
  setState({ backend });
  if (backend === 'missing') {
    setState({ loaded: true });
    return;
  }
  await refreshState();
  setState({ loaded: true });
  bridge.call('update_state').then((update) => { if (!state.update) setState({ update }); }).catch(() => {});
  try {
    appendActivity(await bridge.call('activity', ACTIVITY_LIMIT));
  } catch (err) {
    console.error('activity failed', err);
  }
}
