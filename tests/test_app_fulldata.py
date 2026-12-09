"""Full backup and restore of an Ubuntu Touch phone: the real service against a folder that plays the phone.

The phone's commands are replaced by local shell scripts with the same contract: the passcode is the
first line of standard input, the root marker goes to stderr, tar streams on stdout or reads stdin.
"""
import hashlib
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from brax_snwriter import profiles
from brax_snwriter.app.jobs import JobCancelled, NothingWritten
from brax_snwriter.app.services import fulldata
from brax_snwriter.app.services.fulldata import FullDataService

PASSCODE = '4321'
SUDO = ('IFS= read -r p; [ "$p" = "%s" ] || { echo "Sorry, try again." >&2; exit 1; }; echo %s >&2; '
        % (PASSCODE, fulldata.ROOT_OK))


class FakeCtx:
    cancelled = False
    record_dir = None

    def __init__(self):
        self.steps, self.logs = [], []

    def step(self, name):
        self.steps.append(name)

    def log(self, entry):
        self.logs.append(entry)

    def progress(self, done, total, log=True):
        pass


class FullDataTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / 'data'
        self.root.mkdir()
        self.phone = Path(tmp.name) / 'userdata'
        for path, text in (('user-data/phablet/.config/app.conf', 'theme=dark\n'), ('user-data/phablet/Pictures/a.jpg', 'JPG' * 5000),
                           ('system-data/etc/NetworkManager/wifi', 'psk\n'), ('cache/junk', 'x' * 100),
                           ('lost+found/old', 'y')):
            target = self.phone / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text)
        self.build = '0.9.8-beta-20261207'
        self.reach = True       # whether ADB lists the phone
        self.away = 0           # after a restore the phone is away for this many checks, then back
        self.commands = []
        self.tar_extra = self.restore_extra = ''
        self.now = 0
        self.service = FullDataService(self.root, lambda: 'adb', runner=self.run_command, popen=self.popen,
                                       reachable=self.reachable, sleep=lambda s: None, clock=self.clock)

    def clock(self):
        self.now += 1
        return self.now

    def reachable(self, adb, serial):
        if fulldata.RESTORE_CMD in self.commands and self.away:
            self.away -= 1
            return False
        return self.reach

    def device(self, **changes):
        device = {'serial': 'UT1', 'supported': True, 'mode': 'normal', 'profile': profiles.UBUNTU_TOUCH.name,
                  'fingerprint': profiles.UBUNTU_TOUCH.fingerprint, 'os_label': 'Ubuntu Touch 0.9.8'}
        device.update(changes)
        return device

    def run_command(self, argv, **kwargs):
        self.commands.append(argv[-1])
        if argv[-1] == fulldata.BUILD_CMD:
            return subprocess.CompletedProcess(argv, 0, f'current build number: 70\nversion device: {self.build}\n', '')
        assert argv[-1] == fulldata.USED_CMD, argv
        return subprocess.CompletedProcess(argv, 0, '20000 900000000000\n', '')

    def popen(self, argv, **kwargs):
        self.assertEqual(argv[:5], ['adb', '-s', 'UT1', 'shell', '-T'])
        command = argv[5]
        self.commands.append(command)
        self.assertNotIn(PASSCODE, command)
        kwargs.pop('creationflags', None)
        phone = str(self.phone)
        script = {
            fulldata.CHECK_CMD: SUDO + 'true',
            # Like the phone's adbd, the scripts always exit 0: only the printed status tells how tar ended.
            fulldata.BACKUP_CMD: SUDO + f'{self.tar_extra} tar -C "{phone}" -cpf - --exclude=./cache --exclude=./lost+found .; echo {fulldata.TAR_DONE}$? >&2; exit 0',
            fulldata.RESTORE_CMD: SUDO + (f'{self.restore_extra} tar -C "{phone}" -xpf - --overwrite --checkpoint=1 '
                                          f'--checkpoint-action=exec="echo {fulldata.CP}\\$TAR_CHECKPOINT"; s=$?; '
                                          f'echo {fulldata.TAR_DONE}$s >&2; exit 0'),
        }[command]
        return subprocess.Popen(['sh', '-c', script], **kwargs)

    def backup(self):
        return self.service.run(FakeCtx(), self.device(), PASSCODE)

    # --- support ------------------------------------------------------------------------------

    def test_only_a_reachable_ubuntu_touch_phone(self):
        self.assertTrue(self.service.support(self.device())['supported'])
        iode = self.service.support(self.device(profile=profiles.IODEOS.name, fingerprint=profiles.IODEOS.fingerprint))
        self.assertEqual((iode['supported'], iode['reason']), (False, fulldata.IODEOS_REASON))
        self.reach = False
        self.assertIn('Developer mode', self.service.support(self.device())['reason'])
        self.assertFalse(self.service.support(None)['supported'])

    def test_the_commands_are_fixed_and_take_the_passcode_on_stdin(self):
        for command in (fulldata.CHECK_CMD, fulldata.BACKUP_CMD, fulldata.RESTORE_CMD):
            self.assertTrue(command.startswith("sudo -S -p '' sh -c '"), command)
        self.assertIn('--exclude=./cache --exclude=./lost+found', fulldata.BACKUP_CMD)
        self.assertIn('tar -C /userdata -xpf -', fulldata.RESTORE_CMD)
        # tar's messages go to a file on the phone, and it reports how far it has read (see RESTORE_CMD).
        for needle in ('--warning=no-timestamp', f'--checkpoint={fulldata.CHECKPOINT}', f'2>{fulldata.ERR_FILE}',
                       'exec="echo BRAX-CP:\\$TAR_CHECKPOINT"'):
            self.assertIn(needle, fulldata.RESTORE_CMD)

    # --- backup -------------------------------------------------------------------------------

    def test_backup_saves_one_verified_archive_without_the_passcode(self):
        ctx = FakeCtx()
        result = self.service.run(ctx, self.device(), PASSCODE)
        self.assertEqual(ctx.steps, list(fulldata.STEPS))
        folder = self.root / fulldata.FOLDER / result['record_id']
        manifest = json.loads((folder / 'manifest.json').read_text())
        archive = (folder / fulldata.ARCHIVE).read_bytes()
        self.assertEqual((manifest['bytes'], manifest['sha256']), (len(archive), hashlib.sha256(archive).hexdigest()))
        self.assertEqual((manifest['kind'], manifest['serial'], manifest['files'], manifest['folders'], manifest['build']),
                         ('full', 'UT1', 3, ['system-data', 'user-data'], '0.9.8-beta-20261207'))
        self.assertEqual((folder / 'manifest.sha256').read_text(),
                         hashlib.sha256((folder / 'manifest.json').read_bytes()).hexdigest())
        self.assertNotIn(b'junk', archive)
        for path in folder.iterdir():
            if path.name != fulldata.ARCHIVE:
                self.assertNotIn(PASSCODE, path.read_text())
        self.assertFalse(any(PASSCODE in str(entry) for entry in ctx.logs))

    def test_a_wrong_passcode_saves_nothing(self):
        with self.assertRaisesRegex(NothingWritten, 'did not accept the passcode'):
            self.service.run(FakeCtx(), self.device(), '0000')
        self.assertFalse((self.root / fulldata.FOLDER).exists())
        for bad in ('', None, 'a\nb', 'x' * 200):
            with self.assertRaisesRegex(NothingWritten, 'Type the passcode'):
                self.service.run(FakeCtx(), self.device(), bad)

    def test_a_failed_tar_leaves_no_backup(self):
        self.tar_extra = 'echo "tar: cannot read" >&2; echo %s2 >&2; exit 0;' % fulldata.TAR_DONE
        with self.assertRaisesRegex(ValueError, 'could not pack its data: tar: cannot read'):
            self.backup()
        folder = next((self.root / fulldata.FOLDER).iterdir())
        self.assertEqual(sorted(p.name for p in folder.iterdir()), ['FAILED.txt'])

    def test_files_that_changed_while_read_are_a_warning(self):
        self.tar_extra = 'tar -C "%s" -cpf - --exclude=./cache --exclude=./lost+found .; echo "tar: ./x: file changed as we read it" >&2; echo %s1 >&2; exit 0;' % (self.phone, fulldata.TAR_DONE)
        ctx = FakeCtx()
        result = self.service.run(ctx, self.device(), PASSCODE)
        self.assertTrue(result['changed_while_read'])
        self.assertTrue(any(e['level'] == 'warn' and 'file changed' in e['msg'] for e in ctx.logs))

    def test_a_copy_that_ends_without_tars_status_is_not_a_backup(self):
        self.tar_extra = 'head -c 20480 /dev/zero; exit 0;'      # the stream ends, as when the cable is pulled
        with self.assertRaisesRegex(ValueError, 'stopped before the phone had packed everything'):
            self.backup()
        folder = next((self.root / fulldata.FOLDER).iterdir())
        self.assertEqual(sorted(p.name for p in folder.iterdir()), ['FAILED.txt'])

    def test_an_archive_without_the_users_data_is_not_a_backup(self):
        import shutil
        shutil.rmtree(self.phone / 'user-data')
        with self.assertRaisesRegex(ValueError, 'holds no user-data folder'):
            self.backup()

    def test_cancel_removes_the_partial_archive(self):
        ctx = FakeCtx()
        self.tar_extra = 'head -c 3000000 /dev/zero;'
        ctx.progress = lambda *a, **k: setattr(ctx, 'cancelled', True)
        with self.assertRaises(JobCancelled):
            self.service.run(ctx, self.device(), PASSCODE)
        folder = next((self.root / fulldata.FOLDER).iterdir())
        self.assertFalse((folder / fulldata.ARCHIVE).exists())

    # --- restore ------------------------------------------------------------------------------

    def restore(self, record, device=None, passcode=PASSCODE, typed='RESTORE', ctx=None):
        return self.service.restore(ctx or FakeCtx(), device or self.device(), record, passcode, typed)

    def test_restore_writes_everything_back_and_waits_for_the_restart(self):
        record = self.backup()['record_id']
        (self.phone / 'user-data/phablet/.config/app.conf').write_text('theme=light\n')
        (self.phone / 'user-data/phablet/Pictures/a.jpg').unlink()
        (self.phone / 'user-data/phablet/new-file').write_text('kept')
        plan = self.service.restore_plan(self.device(), record)
        self.assertEqual((plan['blocked'], plan['confirm_word'], plan['same_phone']), (False, 'RESTORE', True))
        self.away = 2
        ctx = FakeCtx()
        result = self.restore(record, ctx=ctx)
        self.assertEqual(ctx.steps, list(fulldata.RESTORE_STEPS))
        self.assertTrue(result['back'])
        self.assertEqual((self.phone / 'user-data/phablet/.config/app.conf').read_text(), 'theme=dark\n')
        self.assertTrue((self.phone / 'user-data/phablet/Pictures/a.jpg').is_file())
        self.assertEqual((self.phone / 'user-data/phablet/new-file').read_text(), 'kept')

    def test_restore_refusals_write_nothing(self):
        record = self.backup()['record_id']
        before = len(self.commands)
        for kwargs, message in (({'device': self.device(serial='UT2')}, 'only to that phone'),
                                ({'device': self.device(os_label='Ubuntu Touch 1.0')}, 'another Ubuntu Touch build'),
                                ({'typed': 'restore'}, 'Type RESTORE'), ({'passcode': ''}, 'Type the passcode')):
            with self.assertRaisesRegex(NothingWritten, message):
                self.restore(record, **kwargs)
        self.assertEqual(len(self.commands), before)
        with self.assertRaisesRegex(NothingWritten, 'did not accept the passcode'):
            self.restore(record, passcode='9999')
        self.assertNotIn(fulldata.RESTORE_CMD, self.commands)
        with self.assertRaisesRegex(NothingWritten, 'Choose a full backup'):
            self.restore('../x')

    def test_another_build_of_ubuntu_touch_is_refused_before_root(self):
        record = self.backup()['record_id']
        self.build = '0.9.8-beta-20261130'
        before = len([c for c in self.commands if c == fulldata.CHECK_CMD])
        with self.assertRaisesRegex(NothingWritten, 'runs Ubuntu Touch 0.9.8-beta-20261130, the backup was made on 0.9.8-beta-20261207'):
            self.restore(record)
        self.assertEqual(len([c for c in self.commands if c == fulldata.CHECK_CMD]), before)
        self.assertNotIn(fulldata.RESTORE_CMD, self.commands)

    def test_a_changed_archive_is_not_restored(self):
        record = self.backup()['record_id']
        archive = self.root / fulldata.FOLDER / record / fulldata.ARCHIVE
        archive.chmod(0o600)
        data = bytearray(archive.read_bytes())
        data[600] ^= 1
        archive.write_bytes(bytes(data))
        with self.assertRaisesRegex(NothingWritten, 'does not match the checksum'):
            self.restore(record)
        self.assertNotIn(fulldata.RESTORE_CMD, self.commands)

    def test_a_restore_the_phone_did_not_finish_keeps_the_lock(self):
        record = self.backup()['record_id']
        self.restore_extra = 'head -c 2048 >/dev/null; echo "tar: write error" >&2; echo %s2 >&2; exit 0;' % fulldata.TAR_DONE
        try:
            self.restore(record)
        except NothingWritten:
            self.fail('a failed write must not be reported as nothing written')
        except ValueError as exc:
            self.assertIn('did not take the whole backup: tar: write error', str(exc))
        else:
            self.fail('the failed write was reported as done')

    def test_the_pc_sends_only_as_far_ahead_as_tar_has_read(self):
        (self.phone / 'user-data/phablet/big').write_bytes(b'z' * 3_000_000)
        record = self.backup()['record_id']
        (self.phone / 'user-data/phablet/big').unlink()
        with mock.patch.object(fulldata, 'WINDOW', 2 * fulldata.RECORD), mock.patch.object(fulldata, '_CHUNK', 4096):
            self.restore(record)
        self.assertEqual((self.phone / 'user-data/phablet/big').stat().st_size, 3_000_000)

    def test_a_phone_that_stops_reading_is_given_up_and_keeps_the_lock(self):
        (self.phone / 'user-data/phablet/big').write_bytes(b'z' * 300_000)
        record = self.backup()['record_id']
        self.restore_extra = 'exec sleep 30;'                     # root answered, then nothing is read
        with mock.patch.object(fulldata, 'WINDOW', fulldata.RECORD), mock.patch.object(fulldata, 'STALL', 0.3), \
                mock.patch.object(fulldata, '_CHUNK', 4096):
            try:
                self.restore(record)
            except NothingWritten:
                self.fail('a write that started must not be reported as nothing written')
            except ValueError as exc:
                self.assertIn('stopped taking the backup', str(exc))
            else:
                self.fail('the stalled restore was reported as done')

    def test_many_messages_do_not_hide_that_the_write_started(self):
        record = self.backup()['record_id']
        self.restore_extra = ('i=0; while [ $i -lt 3000 ]; do echo "tar: ./file-$i: time stamp is in the future" >&2; i=$((i+1)); done; '
                              'cat >/dev/null; echo %s2 >&2; exit 0;' % fulldata.TAR_DONE)
        with self.assertRaises(ValueError) as caught:
            self.restore(record)
        self.assertNotIsInstance(caught.exception, NothingWritten)
        self.assertIn('did not take the whole backup', str(caught.exception))

    def test_a_phone_that_does_not_come_back_is_reported(self):
        record = self.backup()['record_id']
        self.away = 10 ** 6
        self.assertFalse(self.restore(record)['back'])

    def test_job_kinds(self):
        kinds = fulldata.job_kinds(self.service, None)
        self.assertEqual({k: v[1] for k, v in kinds.items()}, {'records.full': False, 'records.full_restore': True})


if __name__ == '__main__':
    unittest.main()
