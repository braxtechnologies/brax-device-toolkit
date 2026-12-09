import hashlib
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from brax_snwriter import profiles
from brax_snwriter.app.jobs import JobCancelled
from brax_snwriter.app.services import userdata
from brax_snwriter.app.services.records import RecordsService
from brax_snwriter.app.services.userdata import DATA_STEPS, RESTORE_STEPS, DataService, parse_apps, parse_listing

SERIAL = 'BX3TEST000000001'
ADB = '/opt/adb'
# What the simulated phone holds under its root: relative path -> content.
IODE_FILES = {'DCIM/Camera/a.jpg': b'a' * 300, 'Download/doc one.pdf': b'b' * 50, 'notes.txt': b'c' * 7,
              'Android/data/app/cache.bin': b'x' * 900}
UT_FILES = {'Pictures/shot.png': b'p' * 40, 'Documents/x.txt': b'd', '.cache/big': b'z' * 500}


def device(profile=profiles.IODEOS, **extra):
    value = {'serial': SERIAL, 'mode': 'normal', 'model': 'BraX3', 'fingerprint': profile.fingerprint,
             'profile': profile.name, 'supported': True, 'unsupported_reason': None}
    value.update(extra)
    return value


class FakeCtx:
    def __init__(self):
        self.steps, self.logs, self.progress_calls = [], [], []
        self.record_dir, self.cancelled = None, False

    def step(self, name):
        self.steps.append(name)

    def log(self, entry):
        self.logs.append(entry)

    def progress(self, done, total, log=True):
        self.progress_calls.append((done, total))


class FakePhone:
    """Answers the adb shell commands of the service and copies files on `adb pull`."""

    def __init__(self, root, files, apps='', listed=True):
        self.root, self.files, self.apps, self.listed = root, dict(files), apps, listed
        self.shells, self.pulls = [], []
        self.pull_code, self.apps_code, self.drop, self.on_pull = 0, 0, (), None
        self.pushes, self.push_code = [], 0

    def tops(self):
        return sorted({path.split('/')[0] for path in self.files})

    def run(self, args, **kwargs):
        if args[1:] == ['devices']:
            state = 'device' if self.listed else 'offline'
            return subprocess.CompletedProcess(args, 0, f'List of devices attached\n{SERIAL}\t{state}\n', '')
        if args[:5] == [ADB, '-s', SERIAL, 'push', '-a']:
            self.pushes.append(args[6])
            if self.push_code:
                return subprocess.CompletedProcess(args, self.push_code, 'adb: error: device offline\n', '')
            self.files[args[6][len(self.root) + 1:]] = Path(args[5]).read_bytes()
            return subprocess.CompletedProcess(args, 0, '1 file pushed\n', '')
        assert args[:4] == [ADB, '-s', SERIAL, 'shell'], args
        command = args[4]
        self.shells.append(command)
        if command.startswith('ls -A1'):
            return subprocess.CompletedProcess(args, 0, '\n'.join(self.tops()) + '\n', '')
        if command.startswith('[ -e'):
            names = [n for n in self.tops() if f"echo '{n}'" in command]
            return subprocess.CompletedProcess(args, 0, '\n'.join(names) + '\n', '')
        if command.startswith('find '):
            lines = [f'{len(data)} {self.root}/{path}' for path, data in sorted(self.files.items())
                     if f"'{self.root}/{path.split('/')[0]}'" in command]
            return subprocess.CompletedProcess(args, 0, '\n'.join(lines) + '\n', '')
        return subprocess.CompletedProcess(args, self.apps_code, self.apps, 'no apps' if self.apps_code else '')

    def popen(self, args, **kwargs):
        assert args[:5] == [ADB, '-s', SERIAL, 'pull', '-a'], args
        source, dest = args[5], Path(args[6])
        self.pulls.append(source)
        if self.on_pull:
            self.on_pull()
        top = source[len(self.root) + 1:]
        for path, data in self.files.items():
            if (path == top or path.startswith(top + '/')) and path not in self.drop:
                target = dest / path
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(data)
        proc = mock.Mock()
        proc.returncode = self.pull_code
        proc.communicate.return_value = ('adb: error: device offline\n' if self.pull_code else 'pulled\n', None)
        proc.poll.return_value = self.pull_code
        return proc


class DataServiceTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / 'data'
        self.phone = FakePhone('/sdcard', IODE_FILES, 'package:org.app.one versionCode:12\npackage:a.b versionCode:3\n')

    def service(self, phone=None, adb=ADB):
        phone = phone or self.phone
        return DataService(self.root, adb_path=lambda: adb, runner=phone.run, popen=phone.popen, poll=0.01)

    def test_parsers(self):
        self.assertEqual(parse_listing('12 /sdcard/a b.txt\n5 /sdcard/odd\nname\n7 /other/x\n', '/sdcard'),
                         [('a b.txt', 12), ('odd\nname\n7 /other/x', 5)])
        self.assertEqual(parse_apps('package:b.c versionCode:2\nnoise\npackage:a.b\n', 'iodeos'),
                         [{'name': 'a.b', 'version': ''}, {'name': 'b.c', 'version': '2'}])
        self.assertEqual(parse_apps('clock.ubports\t4.1.1\n', 'ubuntu-touch'),
                         [{'name': 'clock.ubports', 'version': '4.1.1'}])

    def test_support(self):
        service = self.service()
        self.assertEqual(service.support(device())['supported'], True)
        self.assertIn('Shared storage', service.support(device())['copies'])
        self.assertFalse(service.support(None)['supported'])
        self.assertFalse(service.support(device(supported=False))['supported'])
        self.assertIn('Start the phone normally', service.support(device(mode='meta'))['reason'])
        self.assertIn('ADB was not found', self.service(adb=None).support(device())['reason'])
        ut = device(profiles.UBUNTU_TOUCH)
        self.assertTrue(service.support(ut)['supported'])
        hidden = FakePhone('/home/phablet', UT_FILES, listed=False)
        self.assertIn('Developer mode', self.service(hidden).support(ut)['reason'])

    def test_iodeos_backup_copies_shared_storage_without_android(self):
        ctx = FakeCtx()
        result = self.service().run(ctx, device())
        folder = Path(result['path'])
        self.assertEqual(folder.parent, self.root / 'mydata')
        self.assertEqual(ctx.steps, list(DATA_STEPS))
        self.assertEqual(self.phone.pulls, ['/sdcard/DCIM', '/sdcard/Download', '/sdcard/notes.txt'])
        self.assertEqual((result['files'], result['bytes'], result['apps'], result['folders']),
                         (3, 357, 2, ['DCIM', 'Download', 'notes.txt']))
        self.assertFalse((folder / 'files' / 'Android').exists())
        self.assertEqual((folder / 'files' / 'Download' / 'doc one.pdf').read_bytes(), b'b' * 50)
        files = json.loads((folder / 'files.json').read_text())
        self.assertEqual(files[0], {'path': 'DCIM/Camera/a.jpg', 'size': 300,
                                    'sha256': hashlib.sha256(b'a' * 300).hexdigest()})
        payload = (folder / 'manifest.json').read_bytes()
        self.assertEqual((folder / 'manifest.sha256').read_text(), hashlib.sha256(payload).hexdigest())
        manifest = json.loads(payload)
        self.assertEqual((manifest['serial'], manifest['profile'], manifest['root'], manifest['files']),
                         (SERIAL, 'iodeos', '/sdcard', 3))
        self.assertEqual(manifest['files_sha256'], hashlib.sha256((folder / 'files.json').read_bytes()).hexdigest())
        self.assertEqual(len(json.loads((folder / 'apps.json').read_text())), 2)
        self.assertEqual(folder.stat().st_mode & 0o777, 0o700)
        self.assertEqual(ctx.progress_calls[-1], (100, 100))
        # Only reads on the phone: find/stat, ls, the app list and adb pull.
        self.assertTrue(all(c.startswith(('ls -A1', 'find ', 'pm list packages')) for c in self.phone.shells))
        rows = RecordsService(self.root).list()
        self.assertEqual([(r['kind'], r['verified'], r['values']['Files']) for r in rows], [('data', True, '3')])

    def test_ubuntu_touch_backup_copies_only_the_user_folders(self):
        phone = FakePhone('/home/phablet', UT_FILES, 'clock.ubports\t4.1.1\n')
        result = self.service(phone).run(FakeCtx(), device(profiles.UBUNTU_TOUCH))
        self.assertEqual(phone.pulls, ['/home/phablet/Documents', '/home/phablet/Pictures'])
        self.assertEqual((result['files'], result['apps']), (2, 1))
        self.assertFalse((Path(result['path']) / 'files' / '.cache').exists())

    def test_missing_file_saves_no_verified_backup(self):
        self.phone.drop = ('DCIM/Camera/a.jpg',)
        ctx = FakeCtx()
        with self.assertRaisesRegex(ValueError, '1 of 3 files are missing or differ in size'):
            self.service().run(ctx, device())
        self.assertFalse((ctx.record_dir / 'manifest.json').exists())
        self.assertIn('not a verified backup', (ctx.record_dir / 'FAILED.txt').read_text())
        self.assertEqual(RecordsService(self.root).list(), [])

    def test_copy_failure_and_cancel(self):
        self.phone.pull_code = 1
        ctx = FakeCtx()
        with self.assertRaisesRegex(ValueError, 'Copying DCIM from the phone failed: adb: error: device offline'):
            self.service().run(ctx, device())
        self.assertTrue((ctx.record_dir / 'FAILED.txt').is_file())
        phone = FakePhone('/sdcard', IODE_FILES)
        ctx = FakeCtx()
        phone.on_pull = lambda: setattr(ctx, 'cancelled', True)
        with self.assertRaises(JobCancelled):
            self.service(phone).run(ctx, device())
        self.assertEqual(len(phone.pulls), 1)
        self.assertIn('cancelled', (ctx.record_dir / 'FAILED.txt').read_text())

    def test_unread_app_list_is_a_warning(self):
        self.phone.apps_code = 1
        ctx = FakeCtx()
        result = self.service().run(ctx, device())
        self.assertIsNone(result['apps'])
        self.assertTrue(any(e['level'] == 'warn' and 'installed apps' in e['msg'] for e in ctx.logs))

    def test_refusals_come_before_any_folder(self):
        with self.assertRaisesRegex(ValueError, 'not supported'):
            self.service().run(FakeCtx(), device(supported=False, unsupported_reason='This phone is not supported.'))
        with mock.patch.object(userdata.shutil, 'disk_usage', return_value=mock.Mock(free=10)):
            with self.assertRaisesRegex(ValueError, 'Not enough free disk space'):
                self.service().run(FakeCtx(), device())
        self.assertFalse(list((self.root / 'mydata').glob('*')))
        self.phone.files['DCIM/../../evil'] = b'1'
        with self.assertRaisesRegex(ValueError, 'unsafe path'):
            self.service().run(FakeCtx(), device())

    def test_job_is_registered_read_only(self):
        kinds = userdata.job_kinds(self.service(), mock.Mock())
        self.assertEqual({k: v[1] for k, v in kinds.items()}, {'records.data': False, 'records.data_restore': False})


class DataRestoreTests(DataServiceTests):
    """My data restore: copies what is missing, never overwrites or deletes."""

    def backed_up(self):
        return self.service().run(FakeCtx(), device())['record_id']

    def test_restore_copies_only_what_is_missing(self):
        record = self.backed_up()
        saved = {p: d for p, d in IODE_FILES.items() if not p.startswith('Android/')}
        keep = sorted(saved)[0]
        self.phone.files = {keep: saved[keep]}                      # the phone was reinstalled: one file is back
        plan = self.service().restore_plan(device(), record)
        self.assertEqual((plan['blocked'], plan['files'], plan['same_phone']), (False, len(saved), True))
        ctx = FakeCtx()
        result = self.service().restore(ctx, device(), record)
        self.assertEqual(ctx.steps, list(RESTORE_STEPS))
        self.assertEqual((result['copied'], result['already_there'], result['kept_different']), (len(saved) - 1, 1, []))
        self.assertEqual(self.phone.files, saved)
        self.assertNotIn(f'/sdcard/{keep}', self.phone.pushes)
        self.assertEqual(ctx.progress_calls[-1], (100, 100))

    def test_a_file_that_differs_on_the_phone_is_left_alone(self):
        record = self.backed_up()
        path = sorted(p for p in IODE_FILES if not p.startswith('Android/'))[0]
        self.phone.files[path] = b'newer on the phone'
        ctx = FakeCtx()
        result = self.service().restore(ctx, device(), record)
        self.assertEqual((result['copied'], result['kept_different']), (0, [path]))
        self.assertEqual(self.phone.files[path], b'newer on the phone')
        self.assertEqual(self.phone.pushes, [])
        self.assertIn('left as they are', ' '.join(e['msg'] for e in ctx.logs))

    def test_files_of_another_os_are_not_restored(self):
        record = self.backed_up()
        ut = FakePhone('/home/phablet', {})
        plan = self.service(ut).restore_plan(device(profiles.UBUNTU_TOUCH), record)
        self.assertTrue(plan['blocked'])
        self.assertIn('backed up on iodéOS. Install iodéOS first', plan['reason'])
        with self.assertRaisesRegex(ValueError, 'Install iodéOS first'):
            self.service(ut).restore(FakeCtx(), device(profiles.UBUNTU_TOUCH), record)
        self.assertEqual(ut.pushes, [])

    def test_a_changed_backup_is_refused_before_anything_is_copied(self):
        record = self.backed_up()
        self.phone.files = {}
        folder = self.root / 'mydata' / record
        victim = next(p for p in (folder / 'files').rglob('*') if p.is_file())
        victim.write_bytes(b'X' * victim.stat().st_size)
        with self.assertRaisesRegex(ValueError, 'does not match its checksum. Nothing was copied'):
            self.service().restore(FakeCtx(), device(), record)
        self.assertEqual(self.phone.pushes, [])
        (folder / 'files.json').write_text('[]')
        with self.assertRaisesRegex(ValueError, 'does not match its checksum. It is not restored'):
            self.service().restore_plan(device(), record)
        for bad in (None, '../x', 'nope-not-there'):
            with self.assertRaises(ValueError):
                self.service().restore_plan(device(), bad)

    def test_a_failed_copy_says_what_to_do(self):
        record = self.backed_up()
        self.phone.files = {}
        self.phone.push_code = 1
        with self.assertRaisesRegex(ValueError, 'failed: adb: error: device offline.*run the restore again'):
            self.service().restore(FakeCtx(), device(), record)


if __name__ == '__main__':
    unittest.main()
