// JS side of the Python bridge.
// Calls go to window.pywebview.api once pywebview says it is ready. The built-in mock answers
// only when the page URL asks for it (?mock or ?mock=<scenario>, for a plain-browser preview);
// the real app never falls back to it. If pywebview never arrives, the backend is 'missing'
// and the app shows an error instead of simulated phones.
import { createMockApi } from './mock.js';

// pywebview can take a while on a slow PC (Qt or WebView2 start-up); wait long before giving up.
const READY_TIMEOUT_MS = 30000;
const POLL_MS = 250;
const MOCK_REQUESTED = new URLSearchParams(window.location.search).has('mock');
const listeners = new Map();

function dispatch(event) {
  if (!event || typeof event.type !== 'string') return;
  for (const key of [event.type, '*']) {
    for (const fn of listeners.get(key) || []) {
      try {
        fn(event);
      } catch (err) {
        console.error('bridge listener failed', err);
      }
    }
  }
}

// Python delivers events with window.evaluate_js("window.__bx_event(<json>)").
window.__bx_event = (payload) => {
  dispatch(typeof payload === 'string' ? JSON.parse(payload) : payload);
};

function hasPythonApi() {
  const api = window.pywebview && window.pywebview.api;
  return !!api && typeof api.get_state === 'function';
}

const backend = new Promise((resolve) => {
  if (MOCK_REQUESTED) {
    resolve({ kind: 'mock', api: createMockApi(dispatch) });
    return;
  }
  let settled = false;
  let poll = null;
  const settle = (value) => {
    settled = true;
    clearInterval(poll);
    resolve(value);
  };
  const pick = () => {
    if (!settled && hasPythonApi()) settle({ kind: 'pywebview', api: window.pywebview.api });
  };
  if (hasPythonApi()) return pick();
  window.addEventListener('pywebviewready', () => {
    // Arriving after the wait gave up: start again, now with the Python side.
    if (settled) window.location.reload();
    else pick();
  });
  // pywebview injects itself after the page loads; if the ready event was missed, the poll finds it.
  poll = setInterval(pick, POLL_MS);
  setTimeout(() => { if (!settled) settle({ kind: 'missing', api: null }); }, READY_TIMEOUT_MS);
});

// pywebview rejects with {name, message, stack}; Python's ApiError puts its code in the
// message as "code: message".
const CODED = /^([a-z][a-z0-9_]*): ([\s\S]*)$/;

function toError(err, method) {
  if (err && typeof err === 'object') {
    const coded = !err.code && typeof err.message === 'string' && CODED.exec(err.message);
    if (coded) return { code: coded[1], message: coded[2] };
    return {
      code: err.code || err.name || 'error',
      message: err.message || `${method} failed`,
    };
  }
  return { code: 'error', message: String(err || `${method} failed`) };
}

export const bridge = {
  /** Calls a Python Api method. Rejects with {code, message}. */
  async call(method, ...args) {
    const { api } = await backend;
    if (!api) {
      throw { code: 'no_backend', message: 'The app could not reach its Python side, so no phone can be used.' };
    }
    if (typeof api[method] !== 'function') {
      throw { code: 'no_method', message: `The app has no "${method}" call` };
    }
    try {
      return await api[method](...args);
    } catch (err) {
      throw toError(err, method);
    }
  },

  /** Subscribes to events of one type ('*' for all). Returns an unsubscribe function. */
  on(type, fn) {
    if (!listeners.has(type)) listeners.set(type, new Set());
    listeners.get(type).add(fn);
    return () => listeners.get(type).delete(fn);
  },

  /** Resolves to 'pywebview', 'mock' (asked for with ?mock) or 'missing' (pywebview never arrived). */
  async kind() {
    return (await backend).kind;
  },
};
