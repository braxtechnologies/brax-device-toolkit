import io
import json
import subprocess
import tempfile
import unittest
import zipfile
from pathlib import Path

from brax_snwriter import profiles
from brax_snwriter.app.jobs import JobCancelled
from brax_snwriter.app.services import support
from brax_snwriter.app.services.support import SupportService, mask_identifiers

SERIAL = 'BX3TEST000000001'
OTHER = 'BX3TEST000000002'
IMEI = '490154203237518'      # passes the IMEI check digit
KNOWN_IMEI = '356938035643809'
ADB = '/opt/adb'


def device(profile=profiles.IODEOS, **extra):
    value = {'serial': SERIAL, 'mode': 'normal', 'mode_detail': 'ADB', 'model': 'BraX3', 'os_label': profile.label,
             'fingerprint': profile.fingerprint, 'supported': True}
    value.update(extra)
    return value


class FakeCtx:
    def __init__(self, cancel_at=None):
        self.steps, self.logs, self.cancel_at = [], [], cancel_at
        self.record_dir = None

    @property
    def cancelled(self):
        return self.cancel_at is not None and len(self.steps) >= self.cancel_at

    def step(self, name):
        self.steps.append(name)

    def log(self, entry):
        self.logs.append(entry)

    def progress(self, done, total, log=True):
        pass


class FakePhone:
    """Answers the read commands; `dmesg` is refused as on a release build."""

    def __init__(self, bugreport=True, refuse=('dmesg',)):
        self.commands, self.bugreport, self.refuse = [], bugreport, refuse

    def run(self, argv, **kwargs):
        self.commands.append(argv[-1])
        if argv[-1] in self.refuse:
            return subprocess.CompletedProcess(argv, 1, b'', b'dmesg: klogctl: Permission denied\n')
        text = f'out of {argv[-1]}\nserial {SERIAL}\nimei {IMEI}\nnot an imei 111111111111111\n'
        return subprocess.CompletedProcess(argv, 0, text.encode(), b'')

    def popen(self, argv, **kwargs):
        phone = self

        class Process:
            returncode = None

            def communicate(self, timeout=None):
                if phone.bugreport:
                    with zipfile.ZipFile(argv[-1], 'w') as report:
                        report.writestr('bugreport.txt', f'serial {SERIAL} imei {KNOWN_IMEI}\n')
                        report.writestr('data.bin', b'\x00\x01' + SERIAL.encode() + b'\xff')
                self.returncode = 0 if phone.bugreport else 1
                return (b'' if phone.bugreport else b'failed to get bugreport\n'), None

            def poll(self):
                return self.returncode

            def kill(self):
                self.returncode = -9

        return Process()


class SupportTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.phone = FakePhone()

    def service(self, reachable=True, adb=ADB, **extra):
        return SupportService(self.root, lambda: adb, runner=self.phone.run, popen=self.phone.popen,
                              reachable=lambda a, s: reachable, poll=0.01,
                              session=lambda: [{'ts': 'T', 'level': 'ok', 'msg': f'Read {SERIAL}'}],
                              identifiers=lambda serial: [KNOWN_IMEI] if serial == SERIAL else [], **extra)

    def ids(self, result):
        return [(i['id'], i['available']) for i in result['items']]

    # --- plan ---------------------------------------------------------------------------------

    def test_plan_lists_everything_for_a_reachable_android_phone(self):
        plan = self.service().plan(device())
        self.assertEqual([i['id'] for i in plan['items']], ['info', 'session', 'kernel', 'crash', 'logcat', 'bugreport'])
        self.assertIsNone(plan['limited'])

    def test_plan_for_ubuntu_touch_has_the_journal_and_no_bugreport(self):
        plan = self.service().plan(device(profiles.UBUNTU_TOUCH))
        self.assertEqual([i['id'] for i in plan['items']], ['info', 'session', 'kernel', 'crash', 'journal'])

    def test_plan_is_limited_without_a_reachable_phone(self):
        for dev, adb, reachable in ((None, ADB, True), (device(mode='flash', serial=None), ADB, True),
                                    (device(mode='recovery'), ADB, True), (device(), None, True),
                                    (device(), ADB, False)):
            plan = self.service(reachable=reachable, adb=adb).plan(dev)
            self.assertEqual([i['id'] for i in plan['items']], ['info', 'session'])
            self.assertTrue(plan['limited'])

    # --- collect ------------------------------------------------------------------------------

    def test_collect_stages_every_item_and_marks_a_refused_one(self):
        service, ctx = self.service(), FakeCtx()
        result = service.collect(ctx, device(), [device()])
        self.assertEqual(self.ids(result), [('info', True), ('session', True), ('kernel', False), ('crash', True),
                                            ('logcat', True), ('bugreport', True)])
        kernel = result['items'][2]
        self.assertIn('Permission denied', kernel['reason'])
        self.assertEqual(ctx.steps, ['Device info', 'Toolkit session', 'Kernel log', 'Last crash log', 'logcat', 'Bugreport'])
        staging = self.root / 'support' / 'collecting'
        self.assertEqual(sorted(p.name for p in staging.iterdir()),
                         ['bugreport.zip', 'crash.txt', 'device-info.txt', 'logcat.txt', 'toolkit-session.txt'])
        self.assertIn(b'Detected by the toolkit', (staging / 'device-info.txt').read_bytes())
        self.assertEqual(service.pending(), result)
        self.assertEqual(list((self.root / 'support').glob('*.zip')), [])  # nothing is saved before the review

    def test_only_read_commands_reach_the_phone(self):
        self.service().collect(FakeCtx(), device(), [])
        self.service().collect(FakeCtx(), device(profiles.UBUNTU_TOUCH), [])
        allowed = ('getprop', 'df ', 'dumpsys battery', 'dumpsys dropbox --print', 'dmesg', 'logcat -d', 'cat /etc/',
                   'uname -a', 'ls -l /var/crash', 'journalctl -b')
        for command in self.phone.commands:
            self.assertTrue(command.startswith(allowed), command)
            self.assertNotRegex(command, r'[>|&]|\brm\b|\bsu\b')

    def test_collect_without_the_bugreport(self):
        result = self.service().collect(FakeCtx(), device(), [], bugreport=False)
        self.assertNotIn('bugreport', [i['id'] for i in result['items']])

    def test_a_failed_bugreport_is_left_out_not_fatal(self):
        self.phone.bugreport = False
        result = self.service().collect(FakeCtx(), device(), [])
        self.assertEqual(result['items'][-1]['available'], False)
        self.assertIn('failed to get bugreport', result['items'][-1]['reason'])

    def test_collect_without_a_phone_keeps_what_the_toolkit_knows(self):
        result = self.service().collect(FakeCtx(), None, [])
        self.assertEqual(self.ids(result), [('info', True), ('session', True)])
        self.assertEqual(self.phone.commands, [])
        self.assertIsNone(result['serial'])

    def test_cancel_deletes_the_staged_files(self):
        service = self.service()
        with self.assertRaises(JobCancelled):
            service.collect(FakeCtx(cancel_at=3), device(), [])
        self.assertFalse((self.root / 'support' / 'collecting').exists())
        self.assertIsNone(service.pending())

    def test_staging_of_an_earlier_run_is_removed_at_start(self):
        stale = self.root / 'support' / 'collecting'
        stale.mkdir(parents=True)
        (stale / 'logcat.txt').write_text('old')
        self.service()
        self.assertFalse(stale.exists())

    # --- save ---------------------------------------------------------------------------------

    def bundle(self, saved):
        return zipfile.ZipFile(saved['path'])

    def test_save_masks_serials_and_imeis_everywhere(self):
        service = self.service()
        service.collect(FakeCtx(), device(), [device(), device(serial=OTHER)])
        saved = service.save(['info', 'session', 'logcat', 'bugreport'], True)
        bundle = self.bundle(saved)
        self.assertEqual(bundle.namelist(), ['bundle.json', 'device-info.txt', 'toolkit-session.txt', 'logcat.txt',
                                             'bugreport.zip'])
        inner = zipfile.ZipFile(io.BytesIO(bundle.read('bugreport.zip')))
        everything = b''.join(bundle.read(n) for n in bundle.namelist() if n != 'bugreport.zip')
        everything += b''.join(inner.read(n) for n in inner.namelist())
        for secret in (SERIAL, OTHER, IMEI, KNOWN_IMEI):
            self.assertNotIn(secret.encode(), everything, secret)
        self.assertIn(b'************0001', everything)
        self.assertIn(b'***********7518', everything)
        self.assertIn(b'111111111111111', everything)  # 15 digits that are no IMEI stay
        self.assertEqual(len(inner.read('data.bin')), 3 + len(SERIAL))
        manifest = json.loads(bundle.read('bundle.json'))
        self.assertEqual((manifest['identifiers_masked'], manifest['serial'], manifest['left_out']),
                         (True, '************0001', ['crash']))
        self.assertEqual(manifest['not_available'][0]['id'], 'kernel')
        self.assertTrue(saved['name'].endswith('_0001.zip'))
        self.assertEqual((saved['items'], saved['of'], saved['masked']), (4, 6, True))
        # The staged files are gone once the bundle is saved.
        self.assertFalse((self.root / 'support' / 'collecting').exists())
        self.assertIsNone(service.pending())

    def test_save_without_masking_keeps_the_files_as_read(self):
        service = self.service()
        service.collect(FakeCtx(), device(), [])
        saved = service.save(['logcat'], False)
        self.assertIn(SERIAL.encode(), self.bundle(saved).read('logcat.txt'))
        self.assertIn(SERIAL, saved['name'])

    def test_save_refusals(self):
        service = self.service()
        with self.assertRaisesRegex(ValueError, 'Collect one first'):
            service.save(['info'])
        service.collect(FakeCtx(), device(), [])
        for include in ([], ['kernel'], ['nope'], 'info', None):
            with self.assertRaisesRegex(ValueError, 'at least one'):
                service.save(include)
        self.assertIsNotNone(service.pending())

    def test_a_second_bundle_in_the_same_minute_gets_its_own_file(self):
        service = self.service()
        names = set()
        for _ in range(2):
            service.collect(FakeCtx(), device(), [], bugreport=False)
            names.add(service.save(['info'])['name'])
        self.assertEqual(len(list((self.root / 'support').glob('*.zip'))), 2)
        self.assertEqual(len(names), 2)

    def test_discard_deletes_the_collection(self):
        service = self.service()
        service.collect(FakeCtx(), device(), [])
        service.discard()
        self.assertIsNone(service.pending())
        self.assertFalse((self.root / 'support' / 'collecting').exists())

    def test_mask_keeps_the_length(self):
        data = f'a {SERIAL} b {IMEI} c'.encode()
        masked = mask_identifiers(data, [SERIAL, 'abc'])
        self.assertEqual(len(masked), len(data))
        self.assertEqual(masked, b'a ************0001 b ***********7518 c')

    def test_job_kind_is_read_only(self):
        kinds = support.job_kinds(self.service(), None)
        self.assertEqual({k: mutating for k, (_, mutating) in kinds.items()}, {'support.collect': False})


if __name__ == '__main__':
    unittest.main()
