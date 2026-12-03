// One app-wide state object, filled from the bridge and kept current by its events.
import { useEffect, useState } from '../vendor/hooks.mjs';
import { bridge } from './bridge.js';
import { DEFAULT_ROUTE, findRoute } from './routes.js';

const ACTIVITY_LIMIT = 500;

let state = {
  app: { version: '', platform: '', theme: 'light' },
  device: null,
  devices: [],
  job: null,
  recovery: null,
  activity: [],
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

export function selectDevice(serial) {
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
  setState({ devices, device });
});
bridge.on('job', (event) => setState({ job: event }));
bridge.on('activity', (event) => appendActivity([event]));

/** Loads the initial state from Python (or the mock). */
export async function loadState() {
  try {
    const snapshot = await bridge.call('get_state');
    setState({
      app: { ...state.app, ...snapshot.app },
      device: snapshot.device,
      devices: snapshot.devices || [],
      job: snapshot.job,
      recovery: snapshot.recovery,
    });
  } catch (err) {
    console.error('get_state failed', err);
  }
  try {
    appendActivity(await bridge.call('activity', ACTIVITY_LIMIT));
  } catch (err) {
    console.error('activity failed', err);
  }
}
