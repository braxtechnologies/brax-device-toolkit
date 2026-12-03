// JS side of the Python bridge.
// Calls go to window.pywebview.api once pywebview says it is ready. When there is no
// pywebview (a plain browser) or its API has no methods yet, the built-in mock answers.
import { createMockApi } from './mock.js';

const READY_TIMEOUT_MS = 1500;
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
  let settled = false;
  const pick = () => {
    if (settled) return;
    settled = true;
    resolve(hasPythonApi()
      ? { kind: 'pywebview', api: window.pywebview.api }
      : { kind: 'mock', api: createMockApi(dispatch) });
  };
  if (hasPythonApi()) return pick();
  window.addEventListener('pywebviewready', pick, { once: true });
  // pywebview injects itself after the page loads; if the ready event was missed, pick() decides from whatever is there.
  setTimeout(pick, READY_TIMEOUT_MS);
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

  /** Resolves to 'pywebview' or 'mock'. */
  async kind() {
    return (await backend).kind;
  },
};
