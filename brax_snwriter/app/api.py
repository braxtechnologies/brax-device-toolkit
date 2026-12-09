"""Methods the web UI can call. Every public method is exposed to JavaScript."""
import json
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
EDITABLE_SETTINGS = {'first_run_done': bool, 'adb': str, 'spflash': str, 'auto_update': bool}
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
    dump: Optional[Any] = None  # factory partitions and device image backup (services/dump.py)
    data: Optional[Any] = None  # My data backup (services/userdata.py)
    full: Optional[Any] = None  # full backup of an Ubuntu Touch phone (services/fulldata.py)
    install: Optional[Any] = None  # Install OS (services/install.py)
    pcsetup: Optional[Any] = None  # Setup checklist and fixes (services/pcsetup.py)
    support: Optional[Any] = None  # support bundle of the phone's logs (services/support.py)
    update: Optional[Any] = None  # toolkit updates (services/update.py)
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
    def __init__(self, services, bus, data_root, pick_file=None, restart=None):
        self._services = services
        self._bus = bus
        self._root = Path(data_root)
        # Opens the package dialog; replaced in tests. None: the pywebview dialog (not in --mock).
        self._pick_file = pick_file
        # restart(): closes this window after the updated toolkit was started; set by window.py.
        self._restart = restart
        self._spflash_tool = None  # (found path or None,) once looked up; cleared when spflash changes

    def get_state(self):
        monitor, jobs = self._services.monitor, self._services.jobs
        devices = list(monitor.devices()) if monitor else []
        device = selected_device(monitor)
        values = settings.load(self._root)
        dump = self._services.dump
        self._settle_install_recovery(devices)
        return {
            'app': {'version': __version__, 'platform': platform.system() or sys.platform,
                    'theme': values['theme'], 'first_run_done': values['first_run_done'],
                    'adb': values['adb'], 'spflash': values['spflash'], 'data_dir': str(self._root),
                    'auto_update': bool(values['auto_update']),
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

    def _settle_install_recovery(self, devices):
        """Clears the lock of an unfinished install once its phone is seen started normally.

        The lock says the toolkit cannot tell what is on the phone. A phone that starts and reports a
        supported OS over USB answers that for an install, so nobody has to confirm it by hand. Locks of
        identity writes are never cleared here: a phone starts fine with a wrong IMEI.
        """
        jobs = self._services.jobs
        lock = jobs.recovery() if jobs else None
        if not lock or lock.get('kind') != 'install.run' or not lock.get('record_dir'):
            return
        try:
            record = Path(lock['record_dir']).resolve()
            if record.parent != (self._root / 'installs').resolve():
                return
            serial = json.loads((record / 'plan.json').read_text(encoding='utf-8')).get('serial')
        except (OSError, ValueError, AttributeError):
            return
        phone = next((d for d in devices if serial and d.get('serial') == serial and d.get('mode') == 'normal'
                      and d.get('supported') is True), None)
        if phone is None:
            return
        try:
            jobs.clear_recovery(f'the phone {serial} of the unfinished install started normally and reports '
                                f'{phone.get("os_label") or "a supported OS"} (cleared automatically)')
        except Exception:  # noqa: BLE001 - a job is running; the next state call tries again
            pass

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
        """Saves first_run_done, adb, spflash and/or auto_update (the theme has set_theme); anything else is refused."""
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
        # A running task belongs to the phone it started on: the active phone cannot change under it.
        jobs = self._services.jobs
        job = jobs.current() if jobs else None
        if job and job['state'] == 'running':
            raise ApiError('busy', 'The phone cannot be changed while a task is running. Wait until it has '
                                   'finished or failed.')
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

    def data_support(self):
        """Whether the My data backup can run on the selected phone, why not, and what it copies."""
        return _need(self._services.data, 'My data backup').support(self._selected())

    def full_support(self):
        """Whether the full backup (Ubuntu Touch) can run on the selected phone, and why not."""
        return _need(self._services.full, 'Full backup').support(self._selected())

    def full_restore_plan(self, record_id):
        """What restoring a full backup onto the selected phone would do (no phone write)."""
        try:
            return _need(self._services.full, 'Full backup').restore_plan(self._selected(), record_id)
        except ValueError as exc:
            raise ApiError('restore_refused', str(exc)) from exc

    def data_restore_plan(self, record_id):
        """What restoring a My data backup onto the selected phone would do (no phone write)."""
        try:
            return _need(self._services.data, 'My data backup').restore_plan(self._selected(), record_id)
        except ValueError as exc:
            raise ApiError('restore_refused', str(exc)) from exc

    def restore_points(self):
        """The selected phone's backups grouped by the OS they were made on, with the official package of each."""
        from brax_snwriter.app.services import rollback
        records = _need(self._services.records, 'Records').list()
        packages, note = [], None
        if self._services.install is not None:
            try:
                packages = self._services.install.catalog()
            except ValueError as exc:
                note = str(exc)
        return {**rollback.points(records, self._selected(), packages), 'catalog_error': note}

    def install_catalog(self, refresh=False):
        """The iodéOS and Ubuntu Touch packages of the Brax downloads page; path is set once downloaded."""
        try:
            return _need(self._services.install, 'Install OS').catalog(bool(refresh))
        except ValueError as exc:
            raise ApiError('catalog_unavailable', str(exc)) from exc

    def install_review(self, path, wipe=None, rescue=None, backup=None):
        """Checks, backup gate, data rule and partition list for a prepared package and the selected phone.

        rescue: the serial Rescue read a phone that does not start under; the review is then for that phone.
        backup: the id of a device image backup to restore with this package (its system images replace the
        package's; the factory partitions are never written).
        """
        monitor = self._services.monitor
        try:
            return _need(self._services.install, 'Install OS').review(
                self._selected(), list(monitor.devices()) if monitor else [], path, wipe, rescue=rescue,
                backup=backup)
        except ValueError as exc:
            raise ApiError('install_refused', str(exc)) from exc

    def identity_restore_review(self, backup):
        """Checks and partition list of an identity restore from the factory partitions backup ``backup``
        to the selected phone (job restore.identity {backup, typed})."""
        monitor = self._services.monitor
        try:
            return _need(self._services.install, 'Install OS').identity_review(
                self._selected(), list(monitor.devices()) if monitor else [], backup)
        except ValueError as exc:
            raise ApiError('identity_refused', str(exc)) from exc

    def rescue_state(self):
        """What Rescue shows before it touches a phone: whether this PC is set up, and the connected phones."""
        rows = []
        if self._services.pcsetup is not None:
            try:
                rows = self._services.pcsetup.check().get('rows') or []
            except (OSError, ValueError):
                rows = []
        monitor = self._services.monitor
        ok = sum(1 for row in rows if row.get('status') in ('ok', 'optional'))
        return {'setup': {'ok': ok, 'total': len(rows), 'ready': bool(rows) and ok == len(rows)},
                'devices': list(monitor.devices()) if monitor else []}

    def update_state(self):
        """Toolkit updates: status, current and latest version, whether this copy can replace itself."""
        return _need(self._services.update, 'Updates').state()

    def update_check(self):
        """Looks for a newer toolkit now, in the background; 'update' events report what it finds."""
        update = _need(self._services.update, 'Updates')
        update.check_async()
        return update.state()

    def update_restart(self):
        """Starts the installed new version and closes this window. Refused while a job runs."""
        update = _need(self._services.update, 'Updates')
        if self._restart is None:
            raise ApiError('not_available', 'This copy cannot restart itself. Close it and start it again.')
        from brax_snwriter.app.services.update import UpdateError  # imported here: the module imports this one
        try:
            update.restart(self._restart)
        except UpdateError as exc:
            raise ApiError('update_refused', str(exc)) from None

    def pcsetup_check(self):
        """The Setup checklist: every requirement of this PC with its status."""
        pcsetup = _need(self._services.pcsetup, 'Setup')
        self._spflash_tool = None  # a fix may have installed the tool
        return pcsetup.check()

    def support_plan(self):
        """What a support bundle would hold for the selected phone (or without one), and what is left out."""
        return _need(self._services.support, 'Support bundle').plan(self._selected())

    def support_pending(self):
        """The collected bundle waiting for review (items, sizes), or None."""
        return _need(self._services.support, 'Support bundle').pending()

    def support_save(self, include, mask=True):
        """Saves the reviewed bundle as a zip with the chosen item ids; identifiers masked unless mask is False."""
        from brax_snwriter.app.bus import activity_event
        support = _need(self._services.support, 'Support bundle')
        self._idle()
        try:
            saved = support.save(include, mask is not False)
        except ValueError as exc:
            raise ApiError('bundle_refused', str(exc)) from exc
        self._bus.emit(activity_event(
            f'Support bundle saved: {saved["items"]} of {saved["of"]} items in {saved["path"]}'
            + (', identifiers masked' if saved['masked'] else '') + '. Nothing was uploaded.', 'ok'))
        return saved

    def support_discard(self):
        """Deletes the collected bundle waiting for review; nothing is saved."""
        support = _need(self._services.support, 'Support bundle')
        self._idle()
        support.discard()

    def open_support(self, os_family=None):
        """Opens the Brax community page for reports in the PC's browser. Nothing is sent by the toolkit.

        os_family: 'iodeos' or 'ubuntu-touch' (of a saved bundle); without it, of the selected phone.
        The address is always one of the toolkit's own, never one given by the page.
        """
        import webbrowser
        from brax_snwriter.app.services.support import support_url
        if os_family is None:
            os_family = (self._selected() or {}).get('os_family')
        webbrowser.open(support_url(os_family if isinstance(os_family, str) else None))

    def _idle(self):
        jobs = self._services.jobs
        job = jobs.current() if jobs else None
        if job and job['state'] == 'running':
            raise ApiError('busy', 'Wait until the running operation has finished')

    def dump_inspect_package(self, path=None):
        """Name, checksum state and factory partition sizes of an SP Flash package (.zip or folder).

        Without a path: of the package files built into the app.
        """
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
