import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from brax_snwriter import platform_support, profiles
from brax_snwriter.advanced_records import save_snapshot
from brax_snwriter.app.devices import DeviceSnapshot
from brax_snwriter.app.jobs import NothingWritten
from brax_snwriter.app.services import identity as identity_module
from brax_snwriter.app.services import meta
from brax_snwriter.app.services.identity import IdentityService, job_kinds
from brax_snwriter.app.services.records import RecordsService
from brax_snwriter.imei import decode_record, encode_record


def setUpModule():
    # Ubuntu Touch identity is refused up front on Windows in this beta (services/meta.platform_refusal).
    # These tests exercise the Linux flow, so they run it as on Linux on every CI platform.
    patcher = mock.patch.object(platform_support, 'IS_WINDOWS', False)
    patcher.start()
    unittest.addModuleCleanup(patcher.stop)


IMEI1, IMEI2 = '490154203237518', '356938035643809'
OTHER1 = '352099001761481'
SERIAL, NEW_SERIAL = 'BX3UTPHONE000001', 'BX3UTPHONE000009'
BLANK = b'\xff' * 10
BT, WIFI = '4C:5E:0C:A1:27:9E', '4C:5E:0C:A1:27:9F'


def ut_device(serial=SERIAL, **extra):
    device = {'serial': serial, 'mode': 'normal', 'model': 'BraX3', 'os_family': 'ubuntu-touch',
              'fingerprint': profiles.UBUNTU_TOUCH.fingerprint, 'profile': 'ubuntu-touch',
              'supported': True, 'unsupported_reason': None, 'usb_location': '1-2', 'port': None}
    device.update(extra)
    return device


def baseos_device():
    # BaseOS is not supported in this beta; flagged supported here to exercise the serial/MAC branches.
    return ut_device(os_family='baseos', fingerprint=profiles.BASEOS.fingerprint, profile='baseos')


def imei_records(first=IMEI1, second=IMEI2):
    records = {i: BLANK for i in range(1, 11)}
    records[1] = encode_record(first) if first else BLANK
    records[2] = encode_record(second) if second else BLANK
    return records


def values_of(records):
    values = {}
    for i, data in records.items():
        try:
            values[i] = {'imei': decode_record(data), 'valid': True}
        except ValueError as exc:
            values[i] = {'valid': False, 'reason': str(exc)}
    return values


def snapshot(serial=SERIAL, first=IMEI1, second=IMEI2):
    return {'serial': serial, 'fingerprint': profiles.UBUNTU_TOUCH.fingerprint, 'profile': 'ubuntu-touch',
            'imeis': {str(i): data.hex() for i, data in imei_records(first, second).items()}}


class FakeCtx:
    def __init__(self):
        self.steps, self.logs, self.record_dir, self.cancelled = [], [], None, False
        self.restart_flags = []

    def step(self, name):
        self.steps.append(name)

    def log(self, entry):
        self.logs.append(entry)

    def progress(self, done, total, log=True):
        pass

    def awaiting_restart(self, waiting, deadline=None):
        self.restart_flags.append(waiting)


class FakeMetaSession:
    def __init__(self, fakes):
        self._fakes = fakes

    def property(self, name):
        self._fakes.calls.append('probe')
        return {'ro.vendor.serialno': self._fakes.phone_serial,
                'ro.build.fingerprint': self._fakes.fingerprint}[name]

    def read_record(self, lid, record=1):
        data = bytearray(1024)
        data[116:116 + len(self._fakes.phone_serial)] = self._fakes.phone_serial.encode()
        return bytes(data)


class EngineFakes:
    """Patches the phone-facing calls of the identity module and records their order."""

    def __init__(self, test, reads, fingerprint=profiles.UBUNTU_TOUCH.fingerprint, phone_serial=SERIAL):
        self.reads = list(reads)
        self.fingerprint, self.phone_serial = fingerprint, phone_serial
        self.calls, self.writes = [], []
        self.port_present = True
        mac = mock.Mock()
        mac.capture.side_effect = lambda session, serial: self.calls.append('mac.capture') or {'records': {}}
        mac.addresses.return_value = {'bluetooth': BT, 'wifi': WIFI}
        mac.plan.side_effect = lambda snap, changes: {'changes': changes}
        mac.write_reviewed.side_effect = lambda *a: self.calls.append('mac.write_reviewed') or 'mac'
        mac.parse_address.side_effect = identity_module.mac_records.parse_address
        patches = {
            'enter_meta': mock.patch.object(identity_module, 'enter_meta', side_effect=self._enter),
            'leave_meta': mock.patch.object(identity_module, 'leave_meta', side_effect=self._leave),
            'open_serial': mock.patch.object(identity_module, 'open_serial', side_effect=lambda port: mock.MagicMock()),
            'ModemSession': mock.patch.object(identity_module, 'ModemSession'),
            'MetaSession': mock.patch.object(identity_module, 'MetaSession', side_effect=lambda s: FakeMetaSession(self)),
            'inspect_imeis': mock.patch.object(identity_module, 'inspect_imeis', side_effect=self._inspect),
            'write_assigned': mock.patch.object(identity_module, 'write_assigned', side_effect=self._write),
            'probe_identity': mock.patch.object(identity_module, 'probe_identity', side_effect=self._probe),
            'change_serial': mock.patch.object(identity_module, 'change_serial', side_effect=self._change_serial),
            'mac_records': mock.patch.object(identity_module, 'mac_records', mac),
            'meta_port_present': mock.patch.object(identity_module, 'meta_port_present',
                                                   side_effect=lambda port: self.port_present),
        }
        self.mocks = {}
        for name, patcher in patches.items():
            self.mocks[name] = patcher.start()
            test.addCleanup(patcher.stop)

    def _enter(self, ctx, device, profile, adb, operation='imei'):
        self.calls.append('enter_meta')
        return {'port': '/dev/ttyACM0', 'usb_location': '1-2'}

    def _leave(self, ctx, port, device, profile, adb, expected_after=None):
        self.calls.append('leave_meta')
        return {'state': 'meta_exited', 'normal_confirmed': bool(profile.adb)}

    def _inspect(self, session, serial):
        self.calls.append('inspect_imeis')
        records = self.reads.pop(0)
        return {'serial': serial}, records, values_of(records)

    def _probe(self, port, serial):
        self.calls.append('probe_identity')
        return {'serial': serial, 'serial_field': self.phone_serial}

    def _write(self, session, serial, imeis, directory, initialize_blank=False):
        self.calls.append('write_assigned')
        self.writes.append((serial, list(imeis), Path(directory), initialize_blank))
        Path(directory).mkdir(parents=True)
        return {'status': 'assigned_values_written_and_read_back'}

    def _change_serial(self, session, expected, replacement, directory, initialize_blank=False):
        self.calls.append('change_serial')
        self.phone_serial = replacement
        return {'status': 'written'}


class IdentityTestBase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.service = IdentityService(self.root, lambda: None, records=RecordsService(self.root))

    def save_backup(self, snap=None, name='20261130T180200Z-aaaaaaaaaaaa'):
        save_snapshot(snap or snapshot(), self.root / 'snapshots' / name)
        return name

    def prepare(self, device=None, reads=None, **fakes):
        self.fakes = EngineFakes(self, reads if reads is not None else [imei_records(None, IMEI2)], **fakes)
        return self.service.prepare(FakeCtx(), device or ut_device())


class ReviewTests(IdentityTestBase):
    def test_review_prefills_and_flags_difference(self):
        record = self.save_backup()
        prepared = self.prepare()
        self.assertEqual(prepared['backup']['id'], record)
        self.assertEqual(prepared['backup']['values'], {'imei1': IMEI1, 'imei2': IMEI2})
        self.assertEqual(prepared['current']['imei1'], None)
        self.assertEqual(prepared['current']['imei2'], IMEI2)
        self.assertEqual(prepared['empty_imei_slots'], [1])
        self.assertEqual(prepared['port'], '/dev/ttyACM0')

        same = self.service.review({'imei1': IMEI1, 'imei2': IMEI2}, prepared)
        self.assertEqual(same['errors'], {})
        self.assertEqual(same['differs_from_backup'], [])
        self.assertFalse(same['needs_legal_ack'])
        self.assertEqual([(c['field'], c['from'], c['to']) for c in same['changes']], [('imei1', None, IMEI1)])
        self.assertEqual(same['changes'][0]['label'], 'Initialise empty IMEI record for SIM 1')
        self.assertEqual(same['initialize_blank'], [1])

        other = self.service.review({'imei1': OTHER1, 'imei2': IMEI2}, prepared)
        self.assertEqual(other['differs_from_backup'], ['imei1'])
        self.assertTrue(other['needs_legal_ack'])

    def test_review_without_backup_needs_ack_when_an_imei_changes(self):
        prepared = self.prepare(reads=[imei_records()])
        self.assertIsNone(prepared['backup'])
        unchanged = self.service.review({'imei1': IMEI1, 'imei2': IMEI2}, prepared)
        self.assertEqual((unchanged['changes'], unchanged['needs_legal_ack']), ([], False))
        changed = self.service.review({'imei1': OTHER1, 'imei2': IMEI2}, prepared)
        self.assertTrue(changed['needs_legal_ack'])

    def test_review_rejects_duplicate_imeis(self):
        prepared = self.prepare()
        reviewed = self.service.review({'imei1': IMEI2, 'imei2': IMEI2}, prepared)
        self.assertIn('distinct', reviewed['errors']['imei2'])
        self.assertNotIn('imei2', [c['field'] for c in reviewed['changes']])

    def test_review_rejects_invalid_imei(self):
        prepared = self.prepare()
        reviewed = self.service.review({'imei1': '490154203237519', 'imei2': ''}, prepared)
        self.assertEqual(set(reviewed['errors']), {'imei1', 'imei2'})
        self.assertEqual(reviewed['changes'], [])

    def test_review_hides_fields_not_in_profile(self):
        prepared = self.prepare()
        self.assertEqual(prepared['fields'], ['imei1', 'imei2'])
        reviewed = self.service.review({'imei1': IMEI1, 'imei2': IMEI2, 'serial': 'bad', 'bluetooth': 'zz',
                                        'wifi': WIFI}, prepared)
        self.assertEqual(reviewed['errors'], {})
        self.assertEqual(set(reviewed['values']), {'imei1', 'imei2'})
        self.assertTrue(all(c['field'] in ('imei1', 'imei2') for c in reviewed['changes']))


class PrepareTests(IdentityTestBase):
    def test_prepare_refuses_unsupported_profile(self):
        fakes = EngineFakes(self, [])
        unsupported = ut_device(os_family='baseos', fingerprint=profiles.BASEOS.fingerprint, profile='baseos',
                                supported=False, unsupported_reason='BaseOS is not supported in this beta')
        with self.assertRaisesRegex(ValueError, 'BaseOS is not supported'):
            self.service.prepare(FakeCtx(), unsupported)
        iode = ut_device(os_family='iodeos', fingerprint=profiles.IODEOS.fingerprint, profile='iodeos')
        with self.assertRaisesRegex(ValueError, 'IMEI service is not yet verified on iodéOS'):
            self.service.prepare(FakeCtx(), iode)
        fakes.mocks['enter_meta'].assert_not_called()
        self.assertIsNone(self.service.prepared())

    def test_ubuntu_touch_identity_refused_on_windows(self):
        fakes = EngineFakes(self, [])
        with mock.patch.object(meta.platform_support, 'IS_WINDOWS', True):
            status = self.service.status(ut_device())
            self.assertFalse(status['supported'])
            self.assertIn('not yet supported on Windows', status['reason'])
            with self.assertRaisesRegex(ValueError, 'not yet supported on Windows'):
                self.service.prepare(FakeCtx(), ut_device())
        fakes.mocks['enter_meta'].assert_not_called()

    def test_support_reason_for_iodeos(self):
        iode = ut_device(os_family='iodeos', fingerprint=profiles.IODEOS.fingerprint, profile='iodeos')
        status = self.service.status(iode)
        self.assertFalse(status['supported'])
        self.assertEqual(status['reason'], 'IMEI service is not yet verified on iodéOS.')
        self.assertTrue(self.service.status(ut_device())['restart_needed'])

    def test_prepare_refuses_unsupported_stored_imei_format(self):
        records = imei_records()
        records[2] = b'\x00' * 10
        fakes = EngineFakes(self, [records])
        with self.assertRaisesRegex(ValueError, 'SIM 2 stored IMEI has an unsupported format'):
            self.service.prepare(FakeCtx(), ut_device())
        self.assertEqual(fakes.writes, [])


class WriteTests(IdentityTestBase):
    def test_write_requires_legal_ack_when_differs(self):
        self.save_backup()
        prepared = self.prepare()
        reviewed = self.service.review({'imei1': OTHER1, 'imei2': IMEI2}, prepared)
        with self.assertRaisesRegex(NothingWritten, 'legal acknowledgment. Nothing was written'):
            self.service.write(FakeCtx(), prepared, reviewed, False)
        self.assertEqual(self.fakes.writes, [])
        self.assertFalse((self.root / 'guided-sessions').exists())
        result = self.service.write(FakeCtx(), prepared, reviewed, True)
        self.assertEqual(self.fakes.writes[0][1], [OTHER1, IMEI2])
        self.assertTrue(result['written'])

    def test_write_initialises_blank_record_with_disclosure(self):
        self.save_backup()
        prepared = self.prepare()
        reviewed = self.service.review({'imei1': IMEI1, 'imei2': IMEI2}, prepared)
        ctx = FakeCtx()
        result = self.service.write(ctx, prepared, reviewed, False)
        serial, imeis, directory, initialize_blank = self.fakes.writes[0]
        self.assertEqual((serial, imeis, initialize_blank), (SERIAL, [IMEI1, IMEI2], True))
        self.assertEqual(result['initialized_blank'], [1])
        init_log = ctx.logs.index({'msg': 'Initialising empty IMEI record for SIM 1', 'level': 'warn'})
        self.assertGreaterEqual(init_log, 0)
        session = directory.parent
        self.assertEqual(session.parent, self.root / 'guided-sessions')
        self.assertEqual(ctx.record_dir, session)
        self.assertEqual(json.loads((session / 'session.json').read_text())['values'], {'imei1': IMEI1, 'imei2': IMEI2})
        written = json.loads((session / 'write-result.json').read_text())
        self.assertFalse(written['reboot_persistence_verified'])
        self.assertEqual(ctx.steps, ['Check phone', 'Write & read back'])

    def test_write_calls_engine_in_order(self):
        prepared = self.prepare(baseos_device(), reads=[imei_records()], fingerprint=profiles.BASEOS.fingerprint)
        self.assertEqual(prepared['fields'], ['imei1', 'imei2', 'serial', 'bluetooth', 'wifi'])
        self.assertEqual(prepared['current']['serial'], SERIAL)
        self.assertEqual(prepared['current']['bluetooth'], BT)
        reviewed = self.service.review({'imei1': OTHER1, 'imei2': IMEI2, 'serial': NEW_SERIAL,
                                        'bluetooth': '4C:5E:0C:A1:27:A0', 'wifi': WIFI}, prepared)
        self.assertEqual(reviewed['errors'], {})
        self.assertEqual([c['field'] for c in reviewed['changes']], ['imei1', 'serial', 'bluetooth'])
        self.fakes.calls.clear()
        with mock.patch.object(identity_module, 'patch_serial', side_effect=lambda *a, **k: b'') as patch:
            self.service.write(FakeCtx(), prepared, reviewed, True)
        patch.assert_called_once()
        order = []
        for call in self.fakes.calls:
            if call in ('probe', 'write_assigned', 'mac.write_reviewed', 'change_serial') and call not in order:
                order.append(call)
        self.assertEqual(order, ['probe', 'write_assigned', 'mac.write_reviewed', 'change_serial'])
        self.assertEqual(self.fakes.mocks['mac_records'].plan.call_args.args[1], {'bluetooth': '4C:5E:0C:A1:27:A0'})

    def test_write_refuses_other_phone_on_port(self):
        prepared = self.prepare()
        reviewed = self.service.review({'imei1': IMEI1, 'imei2': IMEI2}, prepared)
        self.fakes.phone_serial = 'BX3UTPHONE000002'
        with self.assertRaisesRegex(NothingWritten, 'identity/profile changed. Nothing was written'):
            self.service.write(FakeCtx(), prepared, reviewed, True)
        self.assertEqual(self.fakes.writes, [])

    def test_write_refuses_without_changes_or_with_errors(self):
        prepared = self.prepare(reads=[imei_records()])
        with self.assertRaisesRegex(NothingWritten, 'already has these values'):
            self.service.write(FakeCtx(), prepared, self.service.review({'imei1': IMEI1, 'imei2': IMEI2}, prepared), True)
        with self.assertRaisesRegex(NothingWritten, 'not valid'):
            self.service.write(FakeCtx(), prepared, self.service.review({'imei1': IMEI1, 'imei2': ''}, prepared), True)
        self.assertEqual(self.fakes.writes, [])


class VerifyTests(IdentityTestBase):
    def written(self):
        self.save_backup()
        prepared = self.prepare(reads=[imei_records(None, IMEI2), imei_records()])
        reviewed = self.service.review({'imei1': IMEI1, 'imei2': IMEI2}, prepared)
        self.service.write(FakeCtx(), prepared, reviewed, False)
        return prepared, reviewed

    def test_verify_ubuntu_touch_skips_adb(self):
        prepared, reviewed = self.written()
        for name in ('enter_meta', 'leave_meta'):
            self.fakes.mocks[name].side_effect = getattr(meta, name)  # the real helpers
        with mock.patch.object(meta, 'check_connection') as check, mock.patch.object(meta, 'boot_meta') as adb_boot, \
                mock.patch.object(meta, 'boot_meta_from_preloader',
                                  return_value={'port': '/dev/ttyACM1', 'usb_location': '1-2:1.0'}) as preloader, \
                mock.patch.object(meta, 'return_normal', return_value={'state': 'meta_exited'}) as normal:
            ctx = FakeCtx()
            result = self.service.verify(ctx, prepared, reviewed)
        check.assert_not_called()
        adb_boot.assert_not_called()
        preloader.assert_called_once()
        self.assertEqual([c.args[0] for c in normal.call_args_list], [None, None])  # no ADB path
        self.assertEqual([c.args[1] for c in normal.call_args_list], ['/dev/ttyACM0', '/dev/ttyACM1'])
        self.assertFalse(result['normal_confirmed'])
        self.assertTrue(result['reboot_persistence_verified'])
        self.assertTrue(any('Restart the phone now' in e['msg'] for e in ctx.logs))
        record = Path(result['record'])
        self.assertTrue((record / 'reboot-verified.json').is_file())
        self.assertIsNone(self.service.prepared())

    def test_verify_fails_when_values_did_not_persist(self):
        prepared, reviewed = self.written()
        self.fakes.reads[:] = [imei_records(None, IMEI2)]
        ctx = FakeCtx()
        with self.assertRaisesRegex(ValueError, 'Persisted IMEI readback differs'):
            self.service.verify(ctx, prepared, reviewed)
        # The recovery lock points at the session record of the unverified write.
        self.assertEqual(str(ctx.record_dir), self.service.status(None)['written']['record'])

    def test_verify_meta_timeout_keeps_lock_with_retry_message(self):
        prepared, reviewed = self.written()
        self.fakes.mocks['enter_meta'].side_effect = TimeoutError('no META endpoint within timeout')
        with self.assertRaisesRegex(TimeoutError, 'Nothing more was written; the written values are still '
                                                  'unverified.*retry Restart & verify') as caught:
            self.service.verify(FakeCtx(), prepared, reviewed)
        self.assertNotIsInstance(caught.exception, NothingWritten)
        self.assertEqual(self.fakes.calls.count('leave_meta'), 1)
        self.fakes.mocks['enter_meta'].side_effect = self.fakes._enter
        result = self.service.verify(FakeCtx(), prepared, reviewed)
        self.assertTrue(result['reboot_persistence_verified'])
        self.assertEqual(self.fakes.calls.count('leave_meta'), 2)  # not left twice before the re-entry

    def test_verify_usb_location_mismatch_keeps_lock(self):
        prepared, reviewed = self.written()
        self.fakes.mocks['enter_meta'].side_effect = lambda *a, **k: {'port': '/dev/ttyACM3', 'usb_location': '3-4'}
        with self.assertRaisesRegex(ValueError, 'USB location changed') as caught:
            self.service.verify(FakeCtx(), prepared, reviewed)
        self.assertNotIsInstance(caught.exception, NothingWritten)

    def test_verify_timeout_in_runner_keeps_recovery_lock(self):
        import time
        from brax_snwriter.app.bus import EventBus
        from brax_snwriter.app.jobs import JobRunner
        self.written()
        self.fakes.mocks['enter_meta'].side_effect = TimeoutError('no META endpoint within timeout')
        monitor = mock.Mock()
        monitor.selected.return_value = DeviceSnapshot(**ut_device())
        verify = job_kinds(self.service, monitor)['identity.verify'][0]
        runner = JobRunner(EventBus(), self.root)
        params = {'values': {'imei1': IMEI1, 'imei2': IMEI2}, 'confirm': 'WRITE'}
        runner.start('identity.verify', lambda ctx: verify(ctx, params), mutating=True)
        for _ in range(500):
            job = runner.current()
            if job['state'] != 'running':
                break
            time.sleep(0.01)
        self.assertEqual(job['state'], 'failed')
        self.assertTrue(job['recovery_required'])
        self.assertNotIn('nothing_written', job)
        self.assertIsNotNone(runner.recovery())

    def test_verify_refuses_values_other_than_written(self):
        prepared, _ = self.written()
        other = self.service.review({'imei1': OTHER1, 'imei2': IMEI2}, prepared)
        with self.assertRaisesRegex(NothingWritten, 'differ from the ones written'):
            self.service.verify(FakeCtx(), prepared, other)


class SessionTests(IdentityTestBase):
    def test_prepare_again_while_in_meta_reuses_the_port(self):
        first = self.prepare(reads=[imei_records(None, IMEI2), imei_records()])
        self.fakes.mocks['enter_meta'].side_effect = AssertionError('must not enter service mode again')
        selected_now = ut_device('BX3UTPHONE000002')  # what the monitor shows while the phone is in META
        again = self.service.prepare(FakeCtx(), selected_now)
        self.assertEqual(self.fakes.calls.count('enter_meta'), 1)
        self.assertEqual(self.fakes.calls.count('inspect_imeis'), 2)
        self.assertEqual((again['port'], again['device']['serial']), (first['port'], SERIAL))
        self.assertEqual(again['current']['imei1'], IMEI1)
        self.assertTrue(again['in_meta'])

    def test_failed_prepare_tells_how_to_restart_a_phone_left_in_service_mode(self):
        self.fakes = EngineFakes(self, [])
        self.fakes.mocks['inspect_imeis'].side_effect = OSError('port busy')
        with self.assertRaisesRegex(OSError, 'port busy.*hold the power button'):
            self.service.prepare(FakeCtx(), ut_device())
        self.fakes.mocks['enter_meta'].side_effect = TimeoutError('no META endpoint within timeout')
        with self.assertRaisesRegex(TimeoutError, 'no META endpoint within timeout.*hold the power button'):
            self.service.prepare(FakeCtx(), ut_device())
        self.assertIsNone(self.service.prepared())

    def test_failed_read_again_keeps_the_session(self):
        self.prepare()
        self.fakes.mocks['inspect_imeis'].side_effect = OSError('port busy')
        with self.assertRaises(OSError):
            self.service.prepare(FakeCtx(), ut_device())
        self.assertTrue(self.service.prepared()['in_meta'])

    def test_prepare_refused_while_a_write_is_unverified(self):
        self.save_backup()
        prepared = self.prepare()
        self.service.write(FakeCtx(), prepared, self.service.review({'imei1': IMEI1, 'imei2': IMEI2}, prepared), False)
        with self.assertRaisesRegex(ValueError, 'Restart & verify first'):
            self.service.prepare(FakeCtx(), ut_device())
        self.assertIsNotNone(self.service.status(ut_device())['written'])

    def test_leave_returns_the_phone_and_ends_the_session(self):
        self.prepare()
        ctx = FakeCtx()
        result = self.service.leave(ctx)
        self.assertEqual(ctx.steps, ['Back to normal'])
        self.assertEqual(self.fakes.mocks['leave_meta'].call_args.args[1], '/dev/ttyACM0')
        self.assertFalse(result['normal_confirmed'])
        self.assertIsNone(self.service.prepared())
        with self.assertRaisesRegex(ValueError, 'not in service mode'):
            self.service.leave(FakeCtx())
        self.fakes.reads.append(imei_records())
        self.service.prepare(FakeCtx(), ut_device())  # enters service mode again
        self.assertEqual(self.fakes.calls.count('enter_meta'), 2)

    def test_leave_after_write_keeps_the_session_for_verify(self):
        self.save_backup()
        prepared = self.prepare(reads=[imei_records(None, IMEI2), imei_records()])
        reviewed = self.service.review({'imei1': IMEI1, 'imei2': IMEI2}, prepared)
        self.service.write(FakeCtx(), prepared, reviewed, False)
        self.assertTrue(self.service.leave(FakeCtx())['written_unverified'])
        self.assertFalse(self.service.prepared()['in_meta'])
        result = self.service.verify(FakeCtx(), self.service.session(), reviewed)
        self.assertTrue(result['reboot_persistence_verified'])
        self.assertEqual(self.fakes.calls.count('leave_meta'), 2)  # the leave job, then after the readback


    def test_vanished_port_allows_a_fresh_prepare(self):
        self.prepare(reads=[imei_records(None, IMEI2), imei_records()])
        self.fakes.port_present = False  # unplugged or re-enumerated while in service mode
        again = self.service.prepare(FakeCtx(), ut_device())
        self.assertEqual(self.fakes.calls.count('enter_meta'), 2)
        self.assertTrue(again['in_meta'])

    def test_leave_failing_after_the_restart_was_sent_ends_reuse(self):
        self.prepare(reads=[imei_records(None, IMEI2), imei_records()])

        def restart_sent_then_timeout(*args, **kwargs):
            self.fakes.port_present = False
            raise TimeoutError('Normal boot not verified within timeout')
        self.fakes.mocks['leave_meta'].side_effect = restart_sent_then_timeout
        with self.assertRaises(TimeoutError):
            self.service.leave(FakeCtx())
        self.assertIsNone(self.service.prepared())
        self.service.prepare(FakeCtx(), ut_device())
        self.assertEqual(self.fakes.calls.count('enter_meta'), 2)

    def test_leave_failing_before_the_restart_keeps_the_phone_in_service_mode(self):
        self.prepare()
        self.fakes.mocks['leave_meta'].side_effect = RuntimeError('Partial reboot command')
        with self.assertRaises(RuntimeError):
            self.service.leave(FakeCtx())
        self.assertTrue(self.service.prepared()['in_meta'])

    def test_discard_forgets_a_session_without_a_write(self):
        self.prepare()
        self.service.discard()
        self.assertIsNone(self.service.prepared())
        self.fakes.mocks['leave_meta'].assert_not_called()

    def test_discard_refused_while_a_write_is_unverified(self):
        self.save_backup()
        prepared = self.prepare()
        self.service.write(FakeCtx(), prepared, self.service.review({'imei1': IMEI1, 'imei2': IMEI2}, prepared), False)
        with self.assertRaisesRegex(ValueError, 'Restart & verify first'):
            self.service.discard()
        self.assertIsNotNone(self.service.prepared())


class PendingVerifyTests(IdentityTestBase):
    """An unverified write survives an app restart (identity-pending-verify.json in the data root)."""

    def written(self):
        self.save_backup()
        prepared = self.prepare(reads=[imei_records(None, IMEI2), imei_records()])
        reviewed = self.service.review({'imei1': IMEI1, 'imei2': IMEI2}, prepared)
        self.service.write(FakeCtx(), prepared, reviewed, False)
        return reviewed

    def restarted(self):
        return IdentityService(self.root, lambda: None, records=RecordsService(self.root))

    def test_write_persists_the_pending_verify(self):
        self.assertIsNone(self.service.pending_verify())
        self.written()
        path = self.root / identity_module.PENDING_VERIFY_NAME
        self.assertTrue(path.is_file())
        saved = json.loads(path.read_text(encoding='utf-8'))
        self.assertEqual(saved['written']['values'], {'imei1': IMEI1, 'imei2': IMEI2})
        pending = self.service.pending_verify()
        self.assertEqual((pending['serial'], pending['values']), (SERIAL, {'imei1': IMEI1, 'imei2': IMEI2}))
        self.assertFalse(pending['earlier_run'])

    def test_restart_restores_the_session_for_restart_and_verify(self):
        reviewed = self.written()
        service = self.restarted()
        pending = service.pending_verify()
        self.assertEqual(pending['serial'], SERIAL)
        self.assertTrue(pending['earlier_run'])
        status = service.status(None)
        self.assertEqual(status['written']['values'], {'imei1': IMEI1, 'imei2': IMEI2})
        self.assertFalse(status['prepared']['in_meta'])  # unknown after a restart; verify enters it again
        with self.assertRaisesRegex(ValueError, 'Restart & verify first'):
            service.prepare(FakeCtx(), ut_device())
        with self.assertRaisesRegex(ValueError, 'Restart & verify first'):
            service.discard()
        self.fakes.reads[:] = [imei_records()]
        leaves = self.fakes.calls.count('leave_meta')
        result = service.verify(FakeCtx(), service.session(), service.review(reviewed['values'], service.session()))
        self.assertTrue(result['reboot_persistence_verified'])
        self.assertEqual(self.fakes.calls.count('leave_meta'), leaves + 1)  # not in META: only the final return
        self.assertIsNone(service.pending_verify())
        self.assertFalse((self.root / identity_module.PENDING_VERIFY_NAME).exists())
        self.assertIsNone(self.restarted().pending_verify())

    def test_failed_verify_keeps_the_pending_verify(self):
        reviewed = self.written()
        self.fakes.reads[:] = [imei_records(None, IMEI2)]
        with self.assertRaises(ValueError):
            self.service.verify(FakeCtx(), self.service.session(), reviewed)
        self.assertIsNotNone(self.restarted().pending_verify())

    def test_forget_unverified_clears_the_session_and_file(self):
        self.written()
        service = self.restarted()
        service.forget_unverified()
        self.assertIsNone(service.pending_verify())
        self.assertIsNone(service.prepared())
        self.assertFalse((self.root / identity_module.PENDING_VERIFY_NAME).exists())

    def test_unreadable_pending_file_still_reminds(self):
        (self.root / identity_module.PENDING_VERIFY_NAME).write_text('{not json', encoding='utf-8')
        service = self.restarted()
        pending = service.pending_verify()
        self.assertTrue(pending['unreadable'])
        self.assertIsNone(service.status(None)['written'])
        service.forget_unverified()
        self.assertIsNone(service.pending_verify())

    def test_real_services_announce_a_pending_verify_at_start(self):
        from brax_snwriter.app.bus import EventBus
        from brax_snwriter.app.services_factory import build_real
        self.written()
        bus = EventBus()
        services = build_real(bus, self.root)
        self.assertIsNotNone(services.identity.pending_verify())
        warns = [e for e in bus.history() if e['type'] == 'activity' and e['level'] == 'warn']
        self.assertTrue(any('not verified' in e['msg'] and SERIAL in e['msg'] for e in warns))


class JobKindTests(IdentityTestBase):
    def monitor(self, device):
        monitor = mock.Mock()
        monitor.selected.return_value = DeviceSnapshot(**device)
        return monitor

    def test_kinds_and_mutating_flags(self):
        kinds = job_kinds(self.service, self.monitor(ut_device()))
        self.assertEqual({k: m for k, (_, m) in kinds.items()},
                         {'identity.prepare': False, 'identity.write': True, 'identity.verify': True,
                          'identity.leave': False})

    def test_real_services_register_identity_jobs(self):
        from brax_snwriter.app.bus import EventBus
        from brax_snwriter.app.services_factory import build_real
        services = build_real(EventBus(), self.root)
        self.assertIsInstance(services.identity, IdentityService)
        self.assertEqual({k: m for k, (_, m) in services.registry.items() if k.startswith('identity.')},
                         {'identity.prepare': False, 'identity.write': True, 'identity.verify': True,
                          'identity.leave': False})

    def test_jobs_use_server_side_prepare_and_typed_confirmation(self):
        self.save_backup()
        EngineFakes(self, [imei_records(None, IMEI2)])
        monitor = self.monitor(ut_device())
        kinds = job_kinds(self.service, monitor)
        write = kinds['identity.write'][0]
        with self.assertRaisesRegex(NothingWritten, 'Prepare'):
            write(FakeCtx(), {'values': {'imei1': IMEI1, 'imei2': IMEI2}, 'confirm': 'WRITE'})
        kinds['identity.prepare'][0](FakeCtx(), {})
        monitor.pause.assert_called_once()
        monitor.resume.assert_called_once()
        params = {'values': {'imei1': IMEI1, 'imei2': IMEI2}, 'legal_ack': False,
                  'prepared': {'port': '/dev/evil', 'device': ut_device('BX3UTPHONE000002')}}
        with self.assertRaisesRegex(NothingWritten, 'WRITE'):
            write(FakeCtx(), params)
        differing = dict(params, confirm='WRITE', legal_ack='yes', values={'imei1': OTHER1, 'imei2': IMEI2})
        with self.assertRaisesRegex(NothingWritten, 'legal acknowledgment'):
            write(FakeCtx(), differing)  # only True counts as the acknowledgment
        result = write(FakeCtx(), dict(params, confirm='WRITE'))
        self.assertTrue(result['written'])
        self.assertEqual(identity_module.open_serial.call_args.args[0], '/dev/ttyACM0')

    def test_verify_job_refuses_without_legal_ack(self):
        self.save_backup()
        EngineFakes(self, [imei_records(None, IMEI2)])
        kinds = job_kinds(self.service, self.monitor(ut_device()))
        kinds['identity.prepare'][0](FakeCtx(), {})
        values = {'imei1': OTHER1, 'imei2': IMEI2}
        kinds['identity.write'][0](FakeCtx(), {'values': values, 'legal_ack': True, 'confirm': 'WRITE'})
        with self.assertRaisesRegex(NothingWritten, 'legal acknowledgment'):
            kinds['identity.verify'][0](FakeCtx(), {'values': values, 'confirm': 'WRITE'})


if __name__ == '__main__':
    unittest.main()
