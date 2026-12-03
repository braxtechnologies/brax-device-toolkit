"""Thread-safe event channel from Python to the web UI."""
import json
import threading
from datetime import datetime

HISTORY_LIMIT = 2000


class EventBus:
    def __init__(self):
        self._lock = threading.Lock()
        self._window = None
        self._history = []
        self._seq = 0

    def attach(self, window):
        """Connects the window and flushes every event buffered so far, in order."""
        with self._lock:
            self._window = window
            for event in self._history:
                self._send(event)

    def emit(self, event):
        with self._lock:
            self._seq += 1
            event = {**event, 'seq': self._seq}
            self._history.append(event)
            del self._history[:-HISTORY_LIMIT]
            if self._window is not None:
                self._send(event)

    def history(self, limit=500):
        with self._lock:
            return list(self._history[-limit:]) if limit > 0 else []

    def _send(self, event):
        payload = json.dumps(event, default=str)
        try:
            self._window.evaluate_js(f'window.__bx_event({payload})')
        except Exception:  # a closing window must not break the emitting worker
            pass


def activity_event(msg, level='info', **extra):
    return {'type': 'activity', 'ts': datetime.now().astimezone().isoformat(timespec='seconds'),
            'msg': msg, 'level': level, **extra}
