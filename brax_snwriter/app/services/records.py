"""Identity backups (snapshots/<record>) and reviewed restores for the Backup screen.

Scope follows the phone's firmware profile: only the record families the profile lists and this
service implements are captured or restored. In this beta that is the IMEI, which is read and
written through the engine's IMEI transaction (inspect_imeis / write_assigned: identity re-check,
journal backup, readback). A restore is then verified by restarting the phone and reading again.

iodéOS has no service mode: its identity is backed up read-only over ADB (adb_identity) into a
snapshot with source "adb", which can never be restored. The history also lists the factory
partitions backups saved by services/dump.py under dumps/<record>.
"""
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

from brax_snwriter import adb_identity
from brax_snwriter.advanced_records import save_snapshot, serial_text
from brax_snwriter.app.jobs import JobCancelled
from brax_snwriter.app.paths import new_record_path
from brax_snwriter.app.services.meta import (enter_meta, leave_meta, monitor_paused, nothing_written,
                                              nothing_written_on_error, platform_refusal, profile_for,
                                              service_mode_hint)
from brax_snwriter.app.services.selection import selected_device
from brax_snwriter.discovery import OPERATION_NAMES
from brax_snwriter.imei import decode_record, inspect_imeis, write_assigned
from brax_snwriter.modem import ModemSession
from brax_snwriter.serial_record import _save_exclusive
from brax_snwriter.session import open_serial

IMPLEMENTED = frozenset({'imei'})
CONFIRM_WORD = 'RESTORE'
BLANK_IMEI_RECORD = b'\xff' * 10
_STAMP = '%Y%m%dT%H%M%SZ'
BACKUP_STEPS = ('Enter service mode', 'Read identity', 'Save backup', 'Back to normal')
RESTORE_STEPS = ('Enter service mode', 'Write & read back', 'Restart & verify', 'Back to normal')
ADB_BACKUP_STEPS = ('Read identity', 'Save backup')
ADB_OPERATIONS = ['imei', 'serial', 'bt_mac']
IODEOS_RESTORE_REFUSAL = ('Identity restore is not available on iodéOS: it writes the IMEIs through service mode, '
                          'which iodéOS does not have.')


def mask_imei(value):
    """An IMEI as the activity log may show it: only its last 4 digits."""
    return '…' + str(value)[-4:] if value else '(none)'


def mask_mac(value):
    """A MAC address as the activity log may show it: only its last byte."""
    return '…:' + str(value)[-2:] if value else '(none)'


def _is_iodeos(device):
    try:
        return profile_for(device).name == 'iodeos'
    except ValueError:
        return False


def identity_support(device):
    """Whether identity backup/restore can run on a device snapshot, and why not."""
    def refused(reason):
        return {'supported': False, 'reason': reason, 'method': None, 'operations': [], 'restart_needed': False,
                'restore_supported': False}
    if not device:
        return refused('Connect a BraX3 to back up its identity.')
    if not device.get('supported'):
        return refused(device.get('unsupported_reason') or 'This phone is not supported.')
    try:
        profile = profile_for(device)
    except ValueError:
        return refused('The OS build of this phone is not recognised, so its identity records are not touched.')
    if profile.name == 'iodeos':
        # No service mode: a read-only backup over ADB. IODEOS.operations stays empty (nothing writable).
        return {'supported': True, 'reason': None, 'method': 'adb', 'operations': list(ADB_OPERATIONS),
                'restart_needed': False, 'restore_supported': False}
    operations = sorted(profile.operations & IMPLEMENTED)
    if not operations:
        return refused(f'Identity backup is not yet verified on {profile.label}.')
    if platform_refusal(profile):
        return refused(platform_refusal(profile))
    return {'supported': True, 'reason': None, 'method': 'meta', 'operations': operations,
            'restart_needed': not profile.adb, 'restore_supported': True}


def _require_support(device):
    support = identity_support(device)
    if not support['supported']:
        raise ValueError(support['reason'])
    return support


def _imei(snapshot, index):
    try:
        return decode_record(bytes.fromhex(snapshot['imeis'][str(index)]))
    except (KeyError, ValueError):
        return None


def _fields(snapshot):
    """(field, operation, label, value or None) for each identity value in a backup."""
    fields = []
    if snapshot.get('source') == 'adb':
        values = snapshot.get('values') or {}
        return [('serial', 'serial', 'Serial number', snapshot.get('serial') or None),
                ('imei1', 'imei', 'IMEI · SIM 1', values.get('imei1') or None),
                ('imei2', 'imei', 'IMEI · SIM 2', values.get('imei2') or None),
                ('bt_mac', 'bt_mac', 'Bluetooth MAC', values.get('bt_mac') or None)]
    if 'product' in snapshot:
        value = serial_text(bytes.fromhex(snapshot['product']))
        fields.append(('serial', 'serial', 'Serial number', None if value.startswith('(') else value))
    if 'imeis' in snapshot:
        fields += [('imei1', 'imei', 'IMEI · SIM 1', _imei(snapshot, 1)),
                   ('imei2', 'imei', 'IMEI · SIM 2', _imei(snapshot, 2))]
    return fields


def snapshot_values(snapshot):
    """{field: value or None} of a backup, e.g. {'imei1': ..., 'imei2': ...}."""
    return {field: value for field, _, _, value in _fields(snapshot)}


def build_plan(record_id, snapshot, device, include_identity):
    """What a restore of this backup to this device would write and leave out (no phone access)."""
    if snapshot.get('source') == 'adb' or _is_iodeos(device):
        raise ValueError(IODEOS_RESTORE_REFUSAL)
    support = _require_support(device)
    same = snapshot.get('serial') == device['serial']
    restore, skip = [], []
    for field, operation, label, value in _fields(snapshot):
        item = {'field': field, 'label': label, 'value': value}
        if operation not in support['operations']:
            reason = f'{OPERATION_NAMES.get(operation, operation).capitalize()} restore is not available on this OS'
        elif value is None:
            reason = 'Empty or unreadable in the backup'
        elif not same and not include_identity:
            reason = 'Left out because the backup came from another phone; this phone keeps its own'
        elif field == 'imei2' and not any(i['field'] == 'imei1' for i in restore):
            reason = 'SIM 2 can only be restored together with SIM 1'
        elif field == 'imei2' and value == restore[-1]['value']:
            reason = 'Same IMEI as SIM 1 in the backup'
        else:
            reason = None
        if reason:
            skip.append({**item, 'reason': reason})
        else:
            restore.append(item)
    return {'record_id': record_id, 'backup_serial': snapshot.get('serial'), 'same_serial': same,
            'include_identity': bool(include_identity), 'restore': restore, 'skip': skip,
            'needs_legal_ack': not same and bool(include_identity), 'device': dict(device)}


def _created(name, path):
    try:
        stamp = datetime.strptime(name[:16], _STAMP).replace(tzinfo=timezone.utc)
    except ValueError:
        stamp = datetime.fromtimestamp(path.stat().st_mtime, timezone.utc).replace(microsecond=0)
    return stamp.isoformat()


def _read_checked(payload_path, sha_path):
    """(parsed JSON object or None, whether its sha256 file matches)."""
    try:
        payload = payload_path.read_bytes()
        data = json.loads(payload)
    except (OSError, ValueError):
        return None, False
    if not isinstance(data, dict):
        return None, False
    try:
        expected = sha_path.read_text(encoding='ascii').strip()
    except (OSError, ValueError):
        expected = None
    return data, hashlib.sha256(payload).hexdigest() == expected


def _dump_summary(manifest):
    macs = manifest.get('macs') if isinstance(manifest.get('macs'), dict) else {}
    partitions = manifest.get('partitions') if isinstance(manifest.get('partitions'), dict) else {}
    return {'Wi-Fi MAC': macs.get('wifi_mac') or '(unknown)', 'Bluetooth MAC': macs.get('bt_mac') or '(unknown)',
            'Partitions': str(len(partitions))}


def _image_summary(manifest):
    partitions = manifest.get('partitions') if isinstance(manifest.get('partitions'), dict) else {}
    size = sum(p.get('size', 0) for p in partitions.values() if isinstance(p, dict))
    return {'Partitions': str(len(partitions)), 'Size': f'{size / 2**30:.1f} GiB'}


def _data_summary(manifest):
    size = manifest.get('bytes') if isinstance(manifest.get('bytes'), int) else 0
    apps = manifest.get('apps')
    return {'Files': str(manifest.get('files', 0)), 'Size': f'{size / 2**20:.1f} MiB',
            'Apps listed': '(not read)' if apps is None else str(apps)}


def _full_summary(manifest):
    size = manifest.get('bytes') if isinstance(manifest.get('bytes'), int) else 0
    return {'Files': str(manifest.get('files', 0)), 'Size': f'{size / 2**30:.2f} GiB',
            **({'Build': manifest['build']} if isinstance(manifest.get('build'), str) else {})}


# Record kinds saved with a manifest.json and manifest.sha256: (folder in the data root, kind, summary).
_MANIFEST_KINDS = (('dumps', 'dump', _dump_summary), ('images', 'image', _image_summary),
                   ('mydata', 'data', _data_summary), ('fulldata', 'full', _full_summary))


def snapshot_summary(snapshot):
    return {label: value or '(empty)' for _, _, label, value in _fields(snapshot)}


OS_LABELS = {'iodeos': 'iodéOS', 'ubuntu-touch': 'Ubuntu Touch'}


def made_on(saved):
    """{'os', 'os_label'}: the OS a backup was made on, from what its manifest or snapshot recorded.

    os_label is the label the phone had then (with its version, when the backup saved it); older
    backups only recorded the profile, which still names the OS.
    """
    saved = saved if isinstance(saved, dict) else {}
    family = saved.get('profile') if saved.get('profile') in OS_LABELS else None
    label = saved.get('os_label') if isinstance(saved.get('os_label'), str) and saved.get('os_label') else None
    return {'os': family, 'os_label': label or OS_LABELS.get(family)}


class RecordsService:
    def __init__(self, data_root, adb_path=lambda: None):
        self._root = Path(data_root)
        self._snapshots = self._root / 'snapshots'
        self._adb_path = adb_path

    @staticmethod
    def support(device):
        return identity_support(device)

    # --- history ----------------------------------------------------------------------------

    def list(self):
        found = []
        for payload_path in self._snapshots.glob('*/snapshot.json'):
            folder = payload_path.parent
            snapshot, verified = self._read(folder)
            found.append({'id': folder.name, 'kind': 'identity', 'serial': (snapshot or {}).get('serial'),
                          'created': _created(folder.name, payload_path), 'verified': verified,
                          'path': str(folder), 'values': snapshot_summary(snapshot) if snapshot else {},
                          **made_on(snapshot)})
        for name, kind, summary in _MANIFEST_KINDS:
            for manifest_path in (self._root / name).glob('*/manifest.json'):
                folder = manifest_path.parent
                manifest, verified = _read_checked(manifest_path, folder / 'manifest.sha256')
                found.append({'id': folder.name, 'kind': kind, 'serial': (manifest or {}).get('serial'),
                              'created': _created(folder.name, manifest_path), 'verified': verified,
                              'path': str(folder), 'values': summary(manifest) if manifest else {},
                              **made_on(manifest)})
        return sorted(found, key=lambda r: (r['created'], r['id']), reverse=True)

    def latest_identity(self, serial):
        return next((r for r in self.list() if r['kind'] == 'identity' and r['serial'] == serial), None)

    def identity_values(self, record_id):
        """{field: value or None} of a verified backup."""
        return snapshot_values(self._load(record_id))

    @staticmethod
    def _read(folder):
        """(snapshot or None, checksum verified)."""
        return _read_checked(folder / 'snapshot.json', folder / 'snapshot.sha256')

    def _load(self, record_id):
        folder = self._snapshots / str(record_id)
        if not record_id or Path(str(record_id)).name != record_id or not (folder / 'snapshot.json').is_file():
            raise ValueError(f'No identity backup {record_id}')
        snapshot, verified = self._read(folder)
        if not verified or not isinstance(snapshot, dict):
            raise ValueError('Backup checksum mismatch; this backup is not used.')
        return snapshot

    # --- backup -----------------------------------------------------------------------------

    def backup_identity(self, ctx, device):
        """Read-only: enter META, read the identity records, save them, return to normal.

        On iodéOS (method 'adb') the identity is read over ADB instead; the phone does not restart.
        """
        support = _require_support(device)  # IMEI is the only META family implemented: always in scope
        profile = profile_for(device)
        serial = device['serial']
        if ctx.cancelled:
            raise JobCancelled()
        if support['method'] == 'adb':
            return self._backup_adb(ctx, device, profile, serial)
        with service_mode_hint():  # a failure may leave the phone in service mode
            return self._backup(ctx, device, profile, serial)

    def _backup_adb(self, ctx, device, profile, serial):
        adb = self._adb_path()
        if not adb:
            raise ValueError('ADB was not found. Set it up on the Setup screen first.')
        ctx.step(ADB_BACKUP_STEPS[0])
        read = adb_identity.read_identity(adb, serial)
        ctx.log({'msg': f'Identity read over ADB: IMEI SIM 1 {mask_imei(read["imei1"])}, '
                        f'SIM 2 {mask_imei(read["imei2"])}, Bluetooth MAC {mask_mac(read["bt_mac"])}',
                 'level': 'info'})
        if ctx.cancelled:
            raise JobCancelled()
        snapshot = {'serial': read['serial'], 'fingerprint': read['fingerprint'], 'profile': profile.name,
                    'source': 'adb',
                    'values': {'imei1': read['imei1'], 'imei2': read['imei2'], 'bt_mac': read['bt_mac']}}
        if device.get('os_label'):
            snapshot['os_label'] = device['os_label']     # which OS the backup was made on, as shown then
        ctx.step(ADB_BACKUP_STEPS[1])
        folder = Path(save_snapshot(snapshot, new_record_path(self._snapshots)))
        ctx.log({'msg': f'Identity backup saved: {folder}', 'level': 'ok'})
        return {'record_id': folder.name, 'path': str(folder), 'serial': serial,
                'values': snapshot_summary(snapshot), 'method': 'adb', 'normal_confirmed': True}

    def _backup(self, ctx, device, profile, serial):
        ctx.step(BACKUP_STEPS[0])
        port = enter_meta(ctx, device, profile, self._adb_path())['port']
        ctx.step(BACKUP_STEPS[1])
        with open_serial(port) as stream:
            identity, records, _ = inspect_imeis(ModemSession(stream, timeout=20), serial)
        snapshot = {'serial': serial, 'fingerprint': device['fingerprint'], 'profile': profile.name,
                    'baseband': identity.get('baseband'),
                    'imeis': {str(i): data.hex() for i, data in records.items()}}
        ctx.step(BACKUP_STEPS[2])
        folder = Path(save_snapshot(snapshot, new_record_path(self._snapshots)))
        ctx.log({'msg': f'Identity backup saved: {folder}', 'level': 'ok'})
        ctx.step(BACKUP_STEPS[3])
        normal = leave_meta(ctx, port, device, profile, self._adb_path())
        return {'record_id': folder.name, 'path': str(folder), 'serial': serial,
                'values': snapshot_summary(snapshot), 'method': 'meta', 'normal_confirmed': normal['normal_confirmed']}

    # --- restore ----------------------------------------------------------------------------

    def restore_plan(self, record_id, device, include_identity):
        return build_plan(record_id, self._load(record_id), device, include_identity)

    def restore(self, ctx, plan, legal_ack, expected_serial=None):
        """Mutating: write the reviewed IMEIs, then restart and verify they persisted.

        Refusals before the first write raise NothingWritten, so they leave no recovery lock.
        """
        if plan['needs_legal_ack'] and legal_ack is not True:
            raise nothing_written('Copying identity from another phone needs the legal acknowledgment')
        device = plan['device']
        if expected_serial and expected_serial != device['serial']:
            raise nothing_written('A different phone is selected than the one reviewed. Review again')
        if not plan['restore']:
            raise nothing_written('Nothing to restore: every value in this backup is left out for this phone')
        with nothing_written_on_error():
            if _require_support(device)['method'] != 'meta':
                raise ValueError(IODEOS_RESTORE_REFUSAL)
        if ctx.cancelled:
            return {'cancelled': True, 'restored': [], 'written': False}
        profile = profile_for(device)
        adb = self._adb_path()
        serial = device['serial']
        imeis = [item['value'] for item in plan['restore'] if item['field'] in ('imei1', 'imei2')]
        ctx.step(RESTORE_STEPS[0])
        with nothing_written_on_error():
            port = enter_meta(ctx, device, profile, adb)['port']
        ctx.step(RESTORE_STEPS[1])
        with open_serial(port) as stream:
            modem = ModemSession(stream, timeout=20)
            _, records, values = inspect_imeis(modem, serial)
            current = [values[i].get('imei') for i in range(1, len(imeis) + 1)]
            written = current != imeis
            if ctx.cancelled:
                written = None
            elif written:
                session_dir = new_record_path(self._root / 'restore-sessions')
                session_dir.mkdir(parents=True)
                ctx.record_dir = session_dir
                blank_slots = [i for i in range(1, len(imeis) + 1) if records[i] == BLANK_IMEI_RECORD]
                _save_exclusive(session_dir / 'review.json', json.dumps({
                    'record_id': plan['record_id'], 'backup_serial': plan['backup_serial'], 'target_serial': serial,
                    'include_identity': plan['include_identity'], 'legal_ack': bool(legal_ack),
                    'restore': plan['restore'], 'initialize_blank': blank_slots}).encode())
                for slot in blank_slots:
                    ctx.log({'msg': f'Initialising empty IMEI record for SIM {slot}', 'level': 'warn'})
                write_assigned(modem, serial, imeis, session_dir / 'imei', initialize_blank=bool(blank_slots))
                ctx.log({'msg': 'IMEIs written and read back', 'level': 'ok'})
        if written is None:  # cancelled after entering META, before any write
            leave_meta(ctx, port, device, profile, adb)
            return {'cancelled': True, 'restored': [], 'written': False}
        if not written:
            ctx.log({'msg': 'The phone already has these IMEIs; nothing was written', 'level': 'ok'})
            ctx.step(RESTORE_STEPS[3])
            normal = leave_meta(ctx, port, device, profile, adb)
            return {'restored': imeis, 'written': False, 'verified': True, 'initialized_blank': [],
                    'normal_confirmed': normal['normal_confirmed'],
                    'message': 'The phone already has the IMEIs from this backup. Nothing was written.'}
        ctx.step(RESTORE_STEPS[2])
        leave_meta(ctx, port, device, profile, adb)
        port = enter_meta(ctx, device, profile, adb)['port']
        with open_serial(port) as stream:
            _, _, values = inspect_imeis(ModemSession(stream, timeout=20), serial)
        if [values[i].get('imei') for i in range(1, len(imeis) + 1)] != imeis:
            raise ValueError('Restored IMEIs did not persist after the restart. Keep the backups and inspect the phone.')
        _save_exclusive(ctx.record_dir / 'verified.json',
                        json.dumps({'reboot_persistence_verified': True, 'imeis': imeis}).encode())
        ctx.log({'msg': 'Restored IMEIs verified after restart', 'level': 'ok'})
        ctx.step(RESTORE_STEPS[3])
        normal = leave_meta(ctx, port, device, profile, adb)
        return {'restored': imeis, 'written': True, 'verified': True, 'backup': str(ctx.record_dir),
                'initialized_blank': blank_slots,
                'normal_confirmed': normal['normal_confirmed'],
                'message': 'IMEIs restored and verified after a restart.'}


def check_confirmed(params):
    """Refuses a restore the user did not confirm by typing the confirmation word."""
    if params.get('confirm') != CONFIRM_WORD:
        raise nothing_written(f'The restore was not confirmed by typing {CONFIRM_WORD}')


def job_kinds(service, monitor):
    """Registry entries for records.backup (read-only) and records.restore (mutating).

    Restore params: record_id, include_identity, legal_ack, confirm ('RESTORE', typed by the user)
    and optionally serial (the reviewed phone). The plan is computed again inside the job from the
    backup on disk; a plan that cannot be made refuses with NothingWritten.
    """
    def backup(ctx, params):
        device = selected_device(monitor)
        with monitor_paused(monitor):
            return service.backup_identity(ctx, device)

    def restore(ctx, params):
        check_confirmed(params)
        device = selected_device(monitor)
        with nothing_written_on_error():
            plan = service.restore_plan(params.get('record_id'), device, bool(params.get('include_identity')))
        with monitor_paused(monitor):
            return service.restore(ctx, plan, params.get('legal_ack') is True, expected_serial=params.get('serial'))

    return {'records.backup': (backup, False), 'records.restore': (restore, True)}
