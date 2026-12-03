"""Methods the web UI can call. Every public method is exposed to JavaScript."""
import os
import platform
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Tuple

from brax_snwriter import __version__
from brax_snwriter.app import settings
from brax_snwriter.app.services.selection import selected_device

THEMES = ('light', 'dark')
# Settings the UI may change through update_settings, with the type each must have.
EDITABLE_SETTINGS = {'first_run_done': bool, 'adb': str, 'spflash': str}
PACKAGE_FILE_TYPES = ('SP Flash package (*.zip)', 'All files (*.*)')


class ApiError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message

    def __str__(self):
        # pywebview rejects the JS promise with only {name, message: str(e), stack}, so the
        # code travels inside the message as "code: message"; bridge.js toError() parses it.
        return f'{self.code}: {self.message}'


@dataclass
class Services:
    monitor: Optional[Any] = None
    jobs: Optional[Any] = None
    identity: Optional[Any] = None
    records: Optional[Any] = None
    dump: Optional[Any] = None  # factory partitions backup (services/dump.py)
    # kind -> (fn(JobContext, params) -> dict, mutating)
    registry: Dict[str, Tuple[Callable, bool]] = field(default_factory=dict)
    simulated: bool = False  # mock services (--mock): no phone connection


def _need(service, name):
    if service is None:
        raise ApiError('not_available', f'{name} is not available yet')
    return service


def _webview_pick_package():
    """Asks for an SP Flash package in a native open dialog. The path, or None if cancelled."""
    import webview
    if not webview.windows:
        raise ApiError('not_available', 'The file dialog is not available')
    chosen = webview.windows[0].create_file_dialog(webview.OPEN_DIALOG, file_types=PACKAGE_FILE_TYPES)
    if not chosen:
        return None
    return str(chosen[0] if isinstance(chosen, (list, tuple)) else chosen)


class Api:
    def __init__(self, services, bus, data_root, pick_file=None):
        self._services = services
        self._bus = bus
        self._root = Path(data_root)
        # Opens the package dialog; replaced in tests. None: the pywebview dialog (not in --mock).
        self._pick_file = pick_file
        self._spflash_tool = None  # (found path or None,) once looked up; cleared when spflash changes

    def get_state(self):
        monitor, jobs = self._services.monitor, self._services.jobs
        devices = list(monitor.devices()) if monitor else []
        device = selected_device(monitor)
        values = settings.load(self._root)
        dump = self._services.dump
        return {
            'app': {'version': __version__, 'platform': platform.system() or sys.platform,
                    'theme': values['theme'], 'first_run_done': values['first_run_done'],
                    'adb': values['adb'], 'spflash': values['spflash'], 'data_dir': str(self._root),
                    'simulated': bool(self._services.simulated)},
            'device': device,
            'devices': devices,
            'adb_error': monitor.adb_error() if monitor and hasattr(monitor, 'adb_error') else None,
            'job': jobs.current() if jobs else None,
            # The SP Flash Tool launcher found from the spflash setting or the usual places, or None.
            'spflash_tool': self._spflash(dump),
            'recovery': jobs.recovery() if jobs else None,
            # An identity write not verified yet, possibly left by an earlier run of the app.
            'pending_verify': self._services.identity.pending_verify() if self._services.identity else None,
        }

    def _spflash(self, dump):
        """The SP Flash Tool launcher, looked up once (the lookup scans folders) until spflash changes."""
        if dump is None:
            return None
        if self._spflash_tool is None:
            self._spflash_tool = (dump.tool(),)
        return self._spflash_tool[0]

    def set_theme(self, theme):
        if theme not in THEMES:
            raise ApiError('invalid_theme', f'Unknown theme "{theme}"')
        values = settings.load(self._root)
        values['theme'] = theme
        settings.save(self._root, values)

    def update_settings(self, changes):
        """Saves first_run_done, adb and/or spflash (the theme has set_theme); anything else is refused."""
        if not isinstance(changes, dict):
            raise ApiError('invalid_setting', 'Settings must be given as name and value pairs')
        for name, value in changes.items():
            kind = EDITABLE_SETTINGS.get(name)
            if kind is None or not isinstance(value, kind):
                raise ApiError('invalid_setting', f'"{name}" cannot be set to {value!r}')
        values = settings.load(self._root)
        values.update({name: value.strip() if isinstance(value, str) else value for name, value in changes.items()})
        settings.save(self._root, values)
        if 'spflash' in changes:
            self._spflash_tool = None

    def select_device(self, serial):
        _need(self._services.monitor, 'Device monitor').select(serial)

    def start_job(self, kind, params):
        from brax_snwriter.app.jobs import JobBusy  # jobs imports ApiError from this module
        jobs = _need(self._services.jobs, 'Jobs')
        if kind not in self._services.registry:
            raise ApiError('unknown_job', f'Unknown job "{kind}"')
        fn, mutating = self._services.registry[kind]
        params = {} if params is None else params
        if not isinstance(params, dict):
            # Refused before the job starts, so a mutating job leaves no recovery marker behind.
            raise ApiError('invalid_params', 'Job parameters must be given as name and value pairs')
        try:
            return jobs.start(kind, lambda ctx: fn(ctx, params), mutating=mutating)
        except JobBusy as exc:
            raise ApiError('busy', str(exc)) from exc

    def cancel_job(self, job_id):
        return bool(_need(self._services.jobs, 'Jobs').cancel(job_id))

    def clear_recovery(self, note):
        from brax_snwriter.app.jobs import JobBusy
        jobs = _need(self._services.jobs, 'Jobs')
        try:
            jobs.clear_recovery(note)
        except JobBusy as exc:
            raise ApiError('busy', str(exc)) from exc

    def identity_status(self):
        """Whether the identity write can run on the selected phone, and the session in progress."""
        return _need(self._services.identity, 'Identity').status(self._selected())

    def identity_review(self, values):
        """Reviews values against the latest prepare, which the service keeps (never the client)."""
        identity = _need(self._services.identity, 'Identity')
        prepared = identity.prepared()
        if prepared is None:
            raise ApiError('not_prepared', 'Prepare the phone first')
        return identity.review(values, prepared)

    def identity_discard(self):
        """Forgets the identity session (no phone access); refused while a write is unverified."""
        identity, jobs = _need(self._services.identity, 'Identity'), self._services.jobs
        job = jobs.current() if jobs else None
        if job and job['state'] == 'running':
            raise ApiError('busy', 'Wait until the running operation has finished')
        try:
            identity.discard()
        except ValueError as exc:
            raise ApiError('discard_refused', str(exc)) from exc

    def identity_forget_unverified(self, note):
        """Drops an unverified identity write without verifying it; logged with the user's note."""
        from brax_snwriter.app.bus import activity_event
        identity, jobs = _need(self._services.identity, 'Identity'), self._services.jobs
        job = jobs.current() if jobs else None
        if job and job['state'] == 'running':
            raise ApiError('busy', 'Wait until the running operation has finished')
        pending = identity.pending_verify()
        identity.forget_unverified()
        if pending:
            note = str(note or '').strip()
            self._bus.emit(activity_event(
                f'Unverified identity write to {pending["serial"] or "an unknown phone"} forgotten without '
                f'verifying it' + (f': {note}' if note else ''), 'warn'))

    def records_list(self):
        return _need(self._services.records, 'Records').list()

    def records_support(self):
        """Whether identity backup/restore can run on the selected phone, and why not."""
        return _need(self._services.records, 'Records').support(self._selected())

    def latest_identity(self, serial):
        """The newest identity backup of a serial, or None (read-only; None without records)."""
        records = self._services.records
        return records.latest_identity(serial) if records and serial else None

    def records_restore_plan(self, record_id, include_identity):
        records = _need(self._services.records, 'Records')
        try:
            return records.restore_plan(record_id, self._selected(), bool(include_identity))
        except ValueError as exc:
            raise ApiError('restore_refused', str(exc)) from exc

    def dump_support(self):
        """Whether the factory partitions backup can run on the selected phone, and why not."""
        return _need(self._services.dump, 'Factory partitions backup').support(self._selected())

    def dump_inspect_package(self, path):
        """Name, checksum state and factory partition sizes of an SP Flash package (.zip or folder)."""
        dump = _need(self._services.dump, 'Factory partitions backup')
        try:
            return dump.inspect_package(path)
        except ValueError as exc:
            raise ApiError('package_refused', str(exc)) from exc
        except OSError as exc:
            reason = exc.strerror or str(exc) or type(exc).__name__
            raise ApiError('package_refused', f'The package could not be read or unpacked: {reason}. Check '
                                              'that the file is readable and the disk has free space.') from exc

    def pick_package(self):
        """Asks the user for an SP Flash package; its path, or None if the dialog was cancelled."""
        if self._pick_file is not None:
            return self._pick_file()
        if self._services.simulated:
            raise ApiError('not_available', 'Choosing a package is not available with simulated devices')
        return _webview_pick_package()

    def _selected(self):
        return selected_device(self._services.monitor)

    def open_folder(self, record_id=None):
        folder = self._root
        if record_id:
            # A record folder directly in the data root or one level down (snapshots/<record>).
            folder, root = (self._root / record_id).resolve(), self._root.resolve()
            if root not in (folder.parent, folder.parent.parent) or not folder.is_dir():
                raise ApiError('unknown_record', f'No record {record_id}')
        if sys.platform == 'win32':
            os.startfile(folder)  # noqa: S606
        else:
            subprocess.Popen(['open' if sys.platform == 'darwin' else 'xdg-open', str(folder)])

    def activity(self, limit=500):
        return [e for e in self._bus.history(2000) if e.get('type') == 'activity'][-limit:]
