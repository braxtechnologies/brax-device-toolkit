"""Guided identity write for the Identity screen: prepare in service mode, review, write, verify.

The sequence mirrors the old guided repair flow (repair_ui prepare_guided / write_guided /
verify_guided) and keeps its engine calls and checks: identity probe on the META port, the IMEI
transaction (write_assigned: identity re-check, journal backup, readback), the MAC and serial
transactions, and a restart with a second read. Only the record families listed in the phone's
firmware profile are offered; in this beta that is the IMEI on Ubuntu Touch. The serial and MAC
branches run only for a profile that lists them.

The prepared state (port, profile, phone serial) stays here, server-side: the screen sends only
the values it wants written.

A write that is not verified yet is also saved to identity-pending-verify.json in the data root,
so it survives closing the app: the next start restores the session (Restart & verify can run)
and reminds the user. The file is removed by a successful verify or when the user forgets it.
"""
import json
import os
from datetime import datetime, timezone
from pathlib import Path

from serial.tools.list_ports import comports

from brax_snwriter import mac_records, profiles
from brax_snwriter.app.jobs import JobCancelled
from brax_snwriter.app.paths import new_record_path
from brax_snwriter.app.services.meta import (enter_meta, leave_meta, monitor_paused, nothing_written,
                                             nothing_written_on_error, platform_refusal, profile_for,
                                             service_mode_hint)
from brax_snwriter.app.services.records import BLANK_IMEI_RECORD, RecordsService
from brax_snwriter.app.services.selection import selected_device
from brax_snwriter.imei import inspect_imeis, validate_imei, write_assigned
from brax_snwriter.modem import ModemSession
from brax_snwriter.repair_records import probe_identity
from brax_snwriter.serial_record import PRODUCT_LID, _save_exclusive, change_serial, patch_serial, validate_serial
from brax_snwriter.session import MetaSession, open_serial

CONFIRM_WORD = 'WRITE'
# Record family (profile operation) -> the fields it offers, in screen order.
FIELDS = (('imei', ('imei1', 'imei2')), ('serial', ('serial',)), ('mac', ('bluetooth', 'wifi')))
LABELS = {'imei1': 'IMEI · SIM 1', 'imei2': 'IMEI · SIM 2', 'serial': 'Serial number',
          'bluetooth': 'Bluetooth MAC', 'wifi': 'Wi-Fi MAC'}
IMEI_FIELDS = ('imei1', 'imei2')
MAC_FIELDS = ('bluetooth', 'wifi')
PREPARE_STEPS = ('Enter service mode', 'Read identity')
WRITE_STEPS = ('Check phone', 'Write & read back')
VERIFY_STEPS = ('Leave service mode', 'Enter service mode', 'Read back', 'Back to normal')
LEAVE_STEPS = ('Back to normal',)
PENDING_VERIFY_NAME = 'identity-pending-verify.json'


def meta_port_present(port):
    """Whether a MediaTek serial port with this name is still enumerated (no port is opened)."""
    return any(p.device == port and p.vid == 0x0e8d for p in comports())


def offered_fields(profile):
    return [field for operation, fields in FIELDS if operation in profile.operations for field in fields]


def identity_support(device):
    """Whether the identity write can run on a device snapshot, which fields it offers, and why not."""
    def refused(reason):
        return {'supported': False, 'reason': reason, 'fields': [], 'restart_needed': False}
    if not device:
        return refused('Connect a BraX3 to work on its identity.')
    if not device.get('supported'):
        return refused(device.get('unsupported_reason') or 'This phone is not supported.')
    try:
        profile = profile_for(device)
    except ValueError:
        return refused('The OS build of this phone is not recognised, so its identity records are not touched.')
    fields = offered_fields(profile)
    if not fields:
        return refused(f'IMEI service is not yet verified on {profile.label}.')
    if platform_refusal(profile):
        return refused(platform_refusal(profile))
    return {'supported': True, 'reason': None, 'fields': fields, 'restart_needed': not profile.adb}


def _clean(field, raw):
    """(normalised value or None for 'leave unchanged', error message or None)."""
    text = raw.strip() if isinstance(raw, str) else ''
    try:
        if field in MAC_FIELDS:
            if not text:
                return None, None
            text = text.upper()
            mac_records.parse_address(text)
        elif field == 'serial':
            text = text.upper()
            if not text:
                return None, 'Enter the serial number.'
            try:
                validate_serial(text)
            except ValueError:
                return None, 'Use 16 uppercase letters and digits.'
        else:
            if not text:
                return None, 'Enter the IMEI.'
            validate_imei(text)
    except ValueError as exc:
        return None, str(exc)
    return text, None


def review(values, prepared):
    """What a write of these values would change on the prepared phone (no phone access).

    Only the fields of the prepared profile are looked at. needs_legal_ack is true when an IMEI or
    the serial differs from this phone's latest backup, or, without a backup, when an IMEI changes.
    """
    fields = offered_fields(profiles.by_name(prepared['profile']))
    current = prepared['current']
    backup = (prepared.get('backup') or {}).get('values')
    values = values if isinstance(values, dict) else {}
    clean, errors = {}, {}
    for field in fields:
        clean[field], error = _clean(field, values.get(field))
        if error:
            errors[field] = error
    if 'imei2' in fields and clean['imei1'] and clean['imei1'] == clean['imei2']:
        clean['imei2'], errors['imei2'] = None, 'SIM 1 and SIM 2 must have distinct IMEIs.'
    empty = prepared.get('empty_imei_slots') or []
    changes, initialize = [], []
    for field in fields:
        if clean[field] is None or clean[field] == current.get(field):
            continue
        change = {'field': field, 'label': LABELS[field], 'from': current.get(field), 'to': clean[field]}
        slot = IMEI_FIELDS.index(field) + 1 if field in IMEI_FIELDS else None
        if slot in empty:
            change.update(label=f'Initialise empty IMEI record for SIM {slot}', initialize=True)
            initialize.append(slot)
        changes.append(change)
    if backup is not None:
        differs = [f for f in fields if clean[f] is not None and clean[f] != backup.get(f)]
        needs_ack = any(f in IMEI_FIELDS or f == 'serial' for f in differs)
    else:
        differs = []
        needs_ack = any(c['field'] in IMEI_FIELDS for c in changes)
    return {'fields': fields, 'values': {f: v for f, v in clean.items() if v is not None},
            'changes': changes, 'differs_from_backup': differs, 'needs_legal_ack': needs_ack,
            'errors': errors, 'initialize_blank': initialize}


def check_write(prepared, reviewed, legal_ack):
    """Refusals before a write; each one raises NothingWritten."""
    if reviewed['errors']:
        raise nothing_written('Some values are not valid. Correct them and review again')
    if not reviewed['changes']:
        raise nothing_written('The phone already has these values')
    if reviewed['needs_legal_ack'] and legal_ack is not True:
        raise nothing_written('These values differ from this phone\'s backup and need the legal acknowledgment')
    if not prepared.get('in_meta'):
        raise nothing_written('The phone is no longer in service mode. Prepare it again')


class IdentityService:
    pending_name = PENDING_VERIFY_NAME

    def __init__(self, data_root, adb_path_fn=lambda: None, records=None):
        self._root = Path(data_root)
        self._adb_path = adb_path_fn
        self._records = records or RecordsService(data_root, adb_path_fn)
        self._prepared = None  # the latest prepare; the phone waits in service mode on its port
        self._written = None   # what the write of that session put on the phone
        self._pending = None   # {'saved', 'earlier_run'} while a write is unverified, or None
        self._load_pending()

    # --- unverified write, kept on disk -----------------------------------------------------

    def _pending_path(self):
        return self._root / self.pending_name

    def _load_pending(self):
        """Restores a write left unverified by an earlier run of the app."""
        path = self._pending_path()
        if not path.exists():
            return
        try:
            saved = json.loads(path.read_text(encoding='utf-8'))
            written, prepared = dict(saved['written']), dict(saved['prepared'])
            if not {'values', 'record', 'serial', 'mac'} <= set(written) or \
                    not {'device', 'port', 'usb_location', 'profile'} <= set(prepared) or \
                    'serial' not in prepared['device']:
                raise ValueError('incomplete')
        except (OSError, ValueError, KeyError, TypeError):
            self._pending = {'saved': None, 'earlier_run': True, 'unreadable': True}
            return
        # Whether the phone is still in service mode is unknown after a restart: verify enters it again.
        prepared['in_meta'] = False
        self._prepared, self._written = prepared, written
        self._pending = {'saved': saved.get('saved'), 'earlier_run': True, 'unreadable': False}

    def _remember_written(self, ctx, written):
        """Keeps the unverified write in memory and on disk until Restart & verify succeeds."""
        self._written = written
        saved = datetime.now(timezone.utc).isoformat(timespec='seconds')
        self._pending = {'saved': saved, 'earlier_run': False, 'unreadable': False}
        prepared = dict(self._prepared) if self._prepared else {}
        path = self._pending_path()
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_name(path.name + '.tmp')
            tmp.write_text(json.dumps({'saved': saved, 'written': written, 'prepared': prepared},
                                      indent=2, default=str), encoding='utf-8')
            os.replace(tmp, path)
        except OSError as exc:
            ctx.log({'msg': f'The unverified write could not be saved to {path} ({exc}). Run Restart & verify '
                            'before closing the toolkit.', 'level': 'warn'})

    def _end_session(self):
        """Forgets the session and any unverified write, in memory and on disk."""
        self._prepared = self._written = self._pending = None
        self._pending_path().unlink(missing_ok=True)

    def pending_verify(self):
        """The write still waiting for Restart & verify, or None.

        {'serial', 'values', 'record', 'saved', 'earlier_run' (written before this app start),
        'unreadable' (the saved file could not be read, so only the reminder is left)}.
        """
        if not self._pending:
            return None
        written = self._written or {}
        return {'serial': written.get('serial'), 'values': dict(written.get('values') or {}),
                'record': written.get('record'), **self._pending}

    def forget_unverified(self):
        """Drops an unverified write without verifying it (the user chose to; nothing on the phone changes)."""
        self._end_session()

    review = staticmethod(review)

    def prepared(self):
        """A copy of the latest prepared state, or None."""
        return dict(self._prepared) if self._prepared else None

    def session(self):
        """The live prepared state for the jobs (not a copy: they record where the phone is)."""
        return self._prepared

    def status(self, device):
        """Support for the selected phone, plus the session in progress (which may be another phone)."""
        written = self._written
        return {**identity_support(device), 'prepared': self.prepared(),
                'written': {'values': dict(written['values']), 'record': written['record']} if written else None}

    def _backup(self, serial):
        latest = self._records.latest_identity(serial)
        if not latest or not latest['verified']:
            return None
        try:
            values = self._records.identity_values(latest['id'])
        except ValueError:
            return None
        return {'id': latest['id'], 'created': latest['created'],
                'values': {f: v for f, v in values.items() if f in LABELS}}

    # --- prepare (read-only) ----------------------------------------------------------------

    def prepare(self, ctx, device):
        """Enter service mode and read the current identity; the phone stays in service mode.

        While the prepared phone is still in service mode, a new prepare reads that phone again
        on the same port instead of entering service mode a second time.
        """
        if self._written:
            raise ValueError('Values were written in this session and are not verified yet. '
                             'Run Restart & verify first.')
        previous = self._prepared if self._prepared and self._prepared['in_meta'] else None
        if previous and not self._port_present(previous['port']):
            ctx.log({'msg': f'The service port {previous["port"]} is gone; entering service mode again',
                     'level': 'warn'})
            previous = None
        if previous:
            device = previous['device']
        support = identity_support(device)
        if not support['supported']:
            raise ValueError(support['reason'])
        profile = profile_for(device)
        serial = device['serial']
        if ctx.cancelled:
            raise JobCancelled()
        if previous:
            entered = {'port': previous['port'], 'usb_location': previous['usb_location']}
            ctx.log({'msg': f'The phone is already in service mode on {entered["port"]}; reading it again',
                     'level': 'info'})
            ctx.step(PREPARE_STEPS[1])
            # The session keeps the phone in service mode, so Leave service mode stays available.
            current, empty, serial_blank = self._read_identity(entered['port'], serial, profile)
        else:
            self._prepared = None  # a new session; the old one no longer has the phone in service mode
            # A failure keeps no session, so the phone may be left in service mode: say how to restart it.
            with service_mode_hint():
                ctx.step(PREPARE_STEPS[0])
                entered = self._enter_meta(ctx, device, profile)
                ctx.step(PREPARE_STEPS[1])
                current, empty, serial_blank = self._read_identity(entered['port'], serial, profile)
        port = entered['port']
        for slot in empty:
            ctx.log({'msg': f'The IMEI record for SIM {slot} is empty', 'level': 'warn'})
        self._prepared = {
            'device': dict(device), 'port': port, 'usb_location': entered['usb_location'], 'in_meta': True,
            'profile': profile.name, 'fields': support['fields'], 'restart_needed': not profile.adb,
            'current': current, 'empty_imei_slots': empty, 'serial_blank': serial_blank,
            'backup': self._backup(serial)}
        ctx.log({'msg': f'Identity read on {port}; nothing was changed', 'level': 'ok'})
        return self.prepared()

    def leave(self, ctx):
        """Return the prepared phone from service mode to normal mode without writing anything.

        A session without a write ends here. After a write the session stays, so Restart & verify
        can still check the written values (it then enters service mode again).
        """
        prepared = self._prepared
        if not prepared or not prepared['in_meta']:
            raise ValueError('The phone is not in service mode in this session.')
        profile = profiles.by_name(prepared['profile'])
        ctx.step(LEAVE_STEPS[0])
        try:
            normal = self._leave_meta(ctx, prepared['port'], prepared['device'], profile)
        except Exception:
            # The restart may have been sent even though normal mode was not confirmed: once the
            # service port is gone, the session no longer has the phone in service mode.
            if not self._port_present(prepared['port']):
                self._left(prepared)
            raise
        self._left(prepared)
        return {'left': True, 'normal_confirmed': normal['normal_confirmed'],
                'written_unverified': bool(self._written)}

    def _left(self, prepared):
        prepared['in_meta'] = False
        if not self._written:
            self._prepared = None

    def discard(self):
        """Forget a session that has no unverified write, without touching the phone."""
        if self._written:
            raise ValueError('Values were written in this session and are not verified yet. '
                             'Run Restart & verify first.')
        self._prepared = None

    # Phone access of prepare and leave; the mock replaces these.

    def _port_present(self, port):
        return meta_port_present(port)

    def _enter_meta(self, ctx, device, profile):
        return enter_meta(ctx, device, profile, self._adb_path())

    def _leave_meta(self, ctx, port, device, profile):
        return leave_meta(ctx, port, device, profile, self._adb_path())

    def _read_identity(self, port, serial, profile):
        """(current values, empty IMEI slots, serial field blank) read on the META port."""
        current = {'serial': serial, 'imei1': None, 'imei2': None, 'bluetooth': None, 'wifi': None}
        serial_blank = False
        if 'serial' in profile.operations:
            stored = probe_identity(port, serial)['serial_field']
            current['serial'], serial_blank = stored or None, stored == ''
        empty = []
        if 'imei' in profile.operations:
            with open_serial(port) as stream:
                _, records, values = inspect_imeis(ModemSession(stream, timeout=20), serial)
            for slot in (1, 2):
                if records[slot] == BLANK_IMEI_RECORD:
                    empty.append(slot)
                elif not values[slot]['valid']:
                    raise ValueError(f'SIM {slot} stored IMEI has an unsupported format. '
                                     'No write attempted; inspect the modem records.')
                else:
                    current[f'imei{slot}'] = values[slot]['imei']
        if 'mac' in profile.operations:
            with open_serial(port) as stream:
                current.update(mac_records.addresses(mac_records.capture(MetaSession(stream), serial)))
        return current, empty, serial_blank

    # --- write (mutating) -------------------------------------------------------------------

    def write(self, ctx, prepared, reviewed, legal_ack):
        """Write the reviewed values in the old guided order: probe, IMEI, MAC, serial."""
        check_write(prepared, reviewed, legal_ack)
        if ctx.cancelled:
            return {'cancelled': True, 'written': False}
        profile = profiles.by_name(prepared['profile'])
        serial, port = prepared['device']['serial'], prepared['port']
        values = reviewed['values']
        changed = {c['field'] for c in reviewed['changes']}
        new_serial = values['serial'] if 'serial' in changed else serial
        ctx.step(WRITE_STEPS[0])
        with nothing_written_on_error():
            path = new_record_path(self._root / 'guided-sessions')
            path.mkdir(parents=True)
            ctx.record_dir = path
            _save_exclusive(path / 'session.json', json.dumps({
                'serial': serial, 'profile': profile.name, 'port': port, 'values': values,
                'changes': reviewed['changes'], 'legal_ack': bool(legal_ack),
                'backup': (prepared.get('backup') or {}).get('id')}, indent=2).encode())
            with open_serial(port) as stream:
                session = MetaSession(stream)
                # Check the phone on the port before changing any identity record.
                found = (session.property('ro.vendor.serialno'), session.property('ro.build.fingerprint'))
                if found[0] != serial or not profile.matches(found[1]):
                    raise ValueError('Selected phone identity/profile changed')
                mac_changes = {f: values[f] for f in MAC_FIELDS if f in changed}
                mac_review = mac_records.plan(mac_records.capture(session, serial), mac_changes) if mac_changes else None
                if 'serial' in profile.operations:
                    record = session.read_record(PRODUCT_LID)
                    if 'serial' in changed:
                        patch_serial(record, serial, new_serial, initialize_blank=prepared['serial_blank'])
                    elif record[116:136].split(b'\0', 1)[0] != serial.encode('ascii'):
                        raise ValueError('Stored serial differs; reconcile before writing')
        ctx.step(WRITE_STEPS[1])
        result = {'record': str(path), 'written': True, 'values': values, 'initialized_blank': [],
                  'reboot_persistence_verified': False}
        if changed & set(IMEI_FIELDS):
            result['initialized_blank'] = reviewed['initialize_blank']
            for slot in reviewed['initialize_blank']:
                ctx.log({'msg': f'Initialising empty IMEI record for SIM {slot}', 'level': 'warn'})
            with open_serial(port) as stream:
                result['imei'] = write_assigned(ModemSession(stream, timeout=20), serial,
                                                [values['imei1'], values['imei2']], path / 'imei',
                                                initialize_blank=bool(reviewed['initialize_blank']))
            ctx.log({'msg': 'IMEIs written and read back', 'level': 'ok'})
        if mac_review:
            with open_serial(port) as stream:
                result['mac'] = mac_records.write_reviewed(MetaSession(stream), serial, mac_review, path / 'mac')
            ctx.log({'msg': 'MAC addresses written and read back', 'level': 'ok'})
        if 'serial' in changed:
            with open_serial(port) as stream:
                result['serial'] = change_serial(MetaSession(stream), serial, new_serial, path / 'serial',
                                                 initialize_blank=prepared['serial_blank'])
            ctx.log({'msg': 'Serial number written and read back', 'level': 'ok'})
        _save_exclusive(path / 'write-result.json', json.dumps(result, indent=2, default=str).encode())
        self._remember_written(ctx, {'values': dict(values), 'record': str(path), 'serial': new_serial,
                                     'mac': bool(mac_review)})
        return result

    # --- verify (mutating until the readback matches) ---------------------------------------

    def verify(self, ctx, prepared, reviewed):
        """Restart the phone, enter service mode again and check that the written values persisted.

        Without ADB (Ubuntu Touch) the return to normal mode cannot be confirmed: normal_confirmed
        is then False.
        """
        written = self._written
        if not written:
            raise nothing_written('Nothing was written in this session, so there is nothing to verify')
        if reviewed['values'] != written['values']:
            raise nothing_written('These values differ from the ones written. Review again')
        if ctx.cancelled:
            return {'cancelled': True}
        profile = profiles.by_name(prepared['profile'])
        adb = self._adb_path()
        device = prepared['device']
        target = dict(device, serial=written['serial'])
        values = written['values']
        record = Path(written['record'])
        ctx.record_dir = record  # a failure from here on locks recovery on this session's record
        ctx.step(VERIFY_STEPS[0])
        if prepared['in_meta']:
            leave_meta(ctx, prepared['port'], device, profile, adb, expected_after=written['serial'])
            prepared['in_meta'] = False
        ctx.step(VERIFY_STEPS[1])
        # Values were written before this job, so every failure from here on keeps the recovery lock.
        try:
            entered = enter_meta(ctx, target, profile, adb)
        except TimeoutError as exc:
            raise TimeoutError(f'{str(exc).rstrip(". ")}. Nothing more was written; the written values are still '
                               'unverified. Resolve the recovery lock, then retry Restart & verify.') from exc
        prepared.update(port=entered['port'], in_meta=True)
        if entered['usb_location'] != prepared['usb_location']:
            raise ValueError('USB location changed after the restart; reconcile the selected phone')
        port = entered['port']
        ctx.step(VERIFY_STEPS[2])
        evidence = {}
        if 'serial' in profile.operations:
            evidence['serial'] = probe_identity(port, written['serial'])
            if evidence['serial']['serial_field'] != written['serial']:
                raise ValueError('Persisted serial differs from the assigned serial.')
        if 'imei' in profile.operations:
            with open_serial(port) as stream:
                _, _, imeis = inspect_imeis(ModemSession(stream, timeout=20), written['serial'])
            if any(imeis[i].get('imei') != values[f'imei{i}'] for i in (1, 2)):
                raise ValueError('Persisted IMEI readback differs. See backups before retrying.')
            evidence['imeis'] = {str(i): imeis[i] for i in (1, 2)}
        if written['mac']:
            transaction = json.loads((record / 'mac' / 'mac-transaction.json').read_text(encoding='utf-8'))
            with open_serial(port) as stream:
                actual = mac_records.capture(MetaSession(stream), written['serial'])
            if actual['records'] != transaction['after']['records']:
                raise ValueError('MAC records did not persist. Preserve session backups before recovery.')
        ctx.log({'msg': 'Written values read back after the restart', 'level': 'ok'})
        ctx.step(VERIFY_STEPS[3])
        normal = leave_meta(ctx, port, target, profile, adb)
        prepared['in_meta'] = False
        result = {**evidence, 'record': str(record), 'values': values, 'reboot_persistence_verified': True,
                  'mac_records_verified': written['mac'], 'normal_confirmed': normal['normal_confirmed']}
        _save_exclusive(record / 'reboot-verified.json', json.dumps(result, indent=2, default=str).encode())
        self._end_session()  # the session is complete
        return result


def announce_pending(service, bus):
    """At start-up, a warning in the activity log for a write an earlier run left unverified."""
    from brax_snwriter.app.bus import activity_event
    pending = service.pending_verify() if service else None
    if not pending:
        return
    if pending['unreadable']:
        msg = (f'An identity write was not verified, and its saved details ({service.pending_name}) cannot be '
               'read. Check the phone, then forget the unverified write on the Write Identity screen.')
    else:
        msg = (f'The identity written to {pending["serial"]} was not verified after a restart. '
               'Open Write Identity and run Restart & verify.')
    bus.emit(activity_event(msg, 'warn'))


def job_kinds(service, monitor):
    """Registry entries for identity.prepare and identity.leave (read-only), identity.write and
    identity.verify (mutating).

    Write and verify params: {'values', 'legal_ack', 'confirm': 'WRITE'}. The job reviews the values
    again against the prepared state kept by the service; anything else from the client is ignored.
    """
    def prepare(ctx, params):
        device = selected_device(monitor)
        with monitor_paused(monitor):
            return service.prepare(ctx, device)

    def reviewed(params):
        prepared = service.session()
        if prepared is None:
            raise nothing_written('Prepare the phone first')
        if params.get('confirm') != CONFIRM_WORD:
            raise nothing_written(f'The write was not confirmed by typing {CONFIRM_WORD}')
        return prepared, service.review(params.get('values'), prepared)

    def write(ctx, params):
        prepared, checked = reviewed(params)
        with monitor_paused(monitor):
            return service.write(ctx, prepared, checked, params.get('legal_ack') is True)

    def verify(ctx, params):
        prepared, checked = reviewed(params)
        if checked['needs_legal_ack'] and params.get('legal_ack') is not True:
            raise nothing_written('These values need the legal acknowledgment')
        with monitor_paused(monitor):
            return service.verify(ctx, prepared, checked)

    def leave(ctx, params):
        with monitor_paused(monitor):
            return service.leave(ctx)

    # Leaving service mode writes nothing and stays available under a recovery lock: it is the
    # way out for a phone left in service mode.
    return {'identity.prepare': (prepare, False), 'identity.write': (write, True),
            'identity.verify': (verify, True), 'identity.leave': (leave, False)}
