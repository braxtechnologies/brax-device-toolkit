"""One-at-a-time job runner with a persistent recovery lock.

A mutating job writes recovery-required.json before it runs and removes it only when the job
returns normally; a failure of any kind (including IndeterminateWrite) leaves it behind, so the
lock survives an app restart until the user clears it. The one exception is NothingWritten: a job
raises it to refuse before its first phone write, so there is nothing to recover from.
"""
import json
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Optional

from brax_snwriter.app.api import ApiError
from brax_snwriter.app.bus import EventBus, activity_event
from brax_snwriter.app.paths import new_record_path

MARKER_NAME = 'recovery-required.json'
_ACTIVITY_LEVEL = {'running': 'info', 'done': 'ok', 'failed': 'error', 'cancelled': 'warn'}


class JobBusy(Exception):
    pass


class JobCancelled(Exception):
    """Raised by a job function that stopped because the user cancelled it."""


class NothingWritten(Exception):
    """Raised by a job that refused or stopped before its first phone write.

    The job is reported failed, but a mutating job does not leave the recovery lock behind.
    """


def _now():
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


def _message(exc):
    """The text of a job failure; an exception without a message is named by its type."""
    return str(exc) or type(exc).__name__


class JobContext:
    def __init__(self, runner, job_id, cancel_event, record_dir=None):
        self._runner = runner
        self._job_id = job_id
        self._cancel = cancel_event
        self.record_dir: Optional[Path] = record_dir

    @property
    def cancelled(self):
        return self._cancel.is_set()

    def step(self, name):
        self._runner._update(self._job_id, step=name, activity=name)

    def progress(self, done, total, log=True):
        """Updates the job's progress. With log=False only the job event is sent, no activity line."""
        self._runner._update(self._job_id, done=done, total=total, activity=f'{done}/{total}' if log else None)

    def awaiting_restart(self, waiting, deadline=None):
        """Marks the job as waiting (or no longer waiting) for the user to restart the phone.

        deadline: when the toolkit stops waiting for the phone (epoch seconds), or None if unknown. It is
        sent as restart_deadline while the prompt is shown, and cleared with it.
        """
        self._runner._update(self._job_id, awaiting_restart=bool(waiting),
                             restart_deadline=deadline if waiting else None, activity=None)

    def awaiting_unlock(self, waiting, deadline=None):
        """Marks the job as waiting (or no longer waiting) for the user to unlock the phone's screen.

        An Ubuntu Touch phone with ADB restarts by itself, but only while its screen is unlocked; a
        Power restart is caught as well. deadline as for awaiting_restart.
        """
        self._runner._update(self._job_id, awaiting_unlock=bool(waiting),
                             restart_deadline=deadline if waiting else None, activity=None)

    def restart_requested(self):
        """Notes that the phone was restarted, or the user was asked to restart it, during this job.

        Unlike awaiting_restart it stays set on the finished job, so the screens know whether the
        phone may still need a Power restart after a failure or cancel.
        """
        self._runner._update(self._job_id, restart_requested=True, activity=None)

    def log(self, entry):
        """Adds an activity line; entry may carry 'msg' and 'level', otherwise it is dumped as JSON."""
        msg = entry.get('msg') or json.dumps(entry, default=str)
        self._runner._activity(self._job_id, msg, entry.get('level', 'info'))


class JobRunner:
    def __init__(self, bus: EventBus, data_root):
        self._bus = bus
        self._root = Path(data_root)
        self._marker = self._root / MARKER_NAME
        self._activity_path = self._root / 'activity' / (new_record_path(self._root).name + '.txt')
        self._lock = threading.RLock()
        self._job = None
        self._cancel = {}

    # --- public -----------------------------------------------------------------------------

    def start(self, kind: str, fn: Callable[[JobContext], dict], *, mutating: bool,
              record_dir: Optional[Path] = None) -> str:
        with self._lock:
            if self._job and self._job['state'] == 'running':
                raise JobBusy('Another job is already running')
            if mutating and self._marker.exists():
                raise ApiError('recovery_required',
                               'A previous write did not finish; resolve it on the Recovery screen first')
            job_id = uuid.uuid4().hex[:12]
            cancel = threading.Event()
            self._cancel[job_id] = cancel
            ctx = JobContext(self, job_id, cancel, record_dir)
            if mutating:
                self._write_marker(job_id, kind, ctx)
            # awaiting_restart: the job waits for the user to restart the phone by hand.
            # awaiting_unlock: the job waits for the user to unlock the phone, which then restarts by itself.
            # restart_deadline: while either prompt is shown, when the wait for the phone ends (epoch s).
            # restart_requested: the phone was restarted (or the user asked to) during the job.
            # record_dir: the job's record folder, set when the job ends (a failed dump names it).
            self._job = {'type': 'job', 'id': job_id, 'kind': kind, 'state': 'running', 'step': None,
                         'done': None, 'total': None, 'result': None, 'error': None, 'awaiting_restart': False,
                         'awaiting_unlock': False, 'restart_deadline': None, 'restart_requested': False,
                         'record_dir': None}
            self._publish(f'Started {kind}')
        threading.Thread(target=self._run, args=(job_id, kind, fn, ctx, mutating), daemon=True).start()
        return job_id

    def cancel(self, job_id) -> bool:
        with self._lock:
            if not self._job or self._job['id'] != job_id or self._job['state'] != 'running':
                return False
            self._cancel[job_id].set()
            return True

    def current(self) -> Optional[dict]:
        with self._lock:
            return dict(self._job) if self._job else None

    def recovery(self) -> Optional[dict]:
        try:
            return json.loads(self._marker.read_text(encoding='utf-8'))
        except FileNotFoundError:
            return None
        except (OSError, ValueError):
            # An unreadable marker must still lock writes.
            return {'job_id': None, 'kind': None, 'started': None, 'record_dir': None}

    def clear_recovery(self, note: str) -> None:
        with self._lock:
            if self._job and self._job['state'] == 'running':
                raise JobBusy('Cannot clear recovery while a job is running')
            self._marker.unlink(missing_ok=True)
            self._activity(None, f'Recovery cleared: {note}' if note else 'Recovery cleared', 'warn')

    # --- worker -----------------------------------------------------------------------------

    def _run(self, job_id, kind, fn, ctx, mutating):
        state, result, error = 'done', None, None
        keep_marker = nothing_written = False
        try:
            result = fn(ctx) or {}
        except NothingWritten as exc:
            state, error, nothing_written = 'failed', _message(exc), True
        except JobCancelled as exc:
            # nothing_written: cancelled before the first phone write (meta.nothing_written_on_error), so no lock.
            nothing_written = bool(getattr(exc, 'nothing_written', False))
            state, keep_marker = 'cancelled', mutating and not nothing_written
        except Exception as exc:  # noqa: BLE001 - any failure of a job must reach the UI
            state, error, keep_marker = 'failed', _message(exc), mutating
        with self._lock:
            extra = {'nothing_written': True} if nothing_written else {}
            note = ''
            try:
                if mutating:
                    if keep_marker:
                        extra['recovery_required'] = True
                        self._write_marker(job_id, kind, ctx)  # refresh record_dir if the job set it
                    else:
                        self._marker.unlink(missing_ok=True)
                        if nothing_written:
                            extra['recovery_required'] = False
            except OSError as exc:
                # Never leave the runner stuck: if the marker could not be removed the lock stays.
                if not keep_marker:
                    extra['recovery_required'] = True
                    note = f' (recovery marker could not be removed: {exc})'
            finally:
                self._job.update(state=state, result=result, error=error, awaiting_restart=False,
                                 awaiting_unlock=False, restart_deadline=None,
                                 record_dir=str(ctx.record_dir) if ctx.record_dir else None, **extra)
                msg = {'done': f'Finished {kind}', 'cancelled': f'Cancelled {kind}'}.get(state) \
                    or f'Failed {kind}: {error}'
                self._publish(msg + note, state)
                self._cancel.pop(job_id, None)

    # --- events -----------------------------------------------------------------------------

    def _write_marker(self, job_id, kind, ctx):
        self._marker.parent.mkdir(parents=True, exist_ok=True)
        previous = {}
        if self._marker.exists():
            previous = self.recovery() or {}
        marker = {'job_id': job_id, 'kind': kind, 'started': previous.get('started') or _now(),
                  'record_dir': str(ctx.record_dir) if ctx.record_dir else None}
        self._marker.write_text(json.dumps(marker), encoding='utf-8')

    def _update(self, job_id, *, activity, **fields):
        with self._lock:
            if not self._job or self._job['id'] != job_id:
                return
            self._job.update(fields)
            if activity is None:
                self._bus.emit(dict(self._job))
            else:
                self._publish(activity)

    def _publish(self, msg, state=None):
        self._bus.emit(dict(self._job))
        self._activity(self._job['id'], msg, _ACTIVITY_LEVEL[state or 'running'])

    def _activity(self, job_id, msg, level):
        # Stamped in local time by activity_event, like every other activity line.
        entry = activity_event(msg, level, **({'job_id': job_id} if job_id else {}))
        self._bus.emit(entry)
        try:
            self._activity_path.parent.mkdir(parents=True, exist_ok=True)
            with self._activity_path.open('a', encoding='utf-8') as f:
                f.write(json.dumps(entry, default=str) + '\n')
        except OSError:
            pass
