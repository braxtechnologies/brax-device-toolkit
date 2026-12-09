import hashlib
import json
import shutil
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from brax_snwriter import profiles, spflash_dump, spflash_install
from brax_snwriter.app.jobs import JobCancelled, NothingWritten
from brax_snwriter.app.services import install as install_module
from brax_snwriter.app.services.dump import DumpService
from brax_snwriter.app.services.install import INSTALL_STEPS, PREPARE_STEPS, InstallService, describe
from tests.test_app_dump import SERIAL, FakeCtx, iode_device
from tests.test_spflash_install import PARTS, make_zip

IODE = 'iode-7.10-20261127-brax3-spflash'
UT = 'ubuntutouchos-0.9.8-beta-20261130-brax3-spflash'


class FakeAdb:
    """subprocess.run stand-in for adb: slot, reboot and the first start."""

    def __init__(self):
        self.calls, self.slot, self.fingerprint = [], '_a', profiles.IODEOS.fingerprint
        self.rebooted = threading.Event()

    def __call__(self, args, **kwargs):
        self.calls.append(list(args))
        if args[-1] == 'reboot':
            self.rebooted.set()
            return subprocess.CompletedProcess(args, 0, '', '')
        out = {'ro.boot.slot_suffix': self.slot, 'sys.boot_completed': '1',
               'ro.build.fingerprint': self.fingerprint}.get(args[-1], '')
        return subprocess.CompletedProcess(args, 0, out + '\n', '')


class FakeTool:
    """run_install stand-in: checks the config with the real checker, then acts like the tool."""

    def __init__(self, test, adb, error=None, connect=True, wait_reboot=True):
        self.test, self.adb, self.error, self.connect = test, adb, error, connect
        self.wait_reboot, self.written, self.called = wait_reboot, None, False

    def __call__(self, tool, config_path, *, plan, images, log_dir, on_progress, should_cancel, on_started,
                 on_connected, on_line, **kwargs):
        self.kwargs, self.called = kwargs, True
        spflash_install.validate_config(config_path, plan, images, log_dir, method=kwargs['method'],
                                        backup_dir=kwargs['backup_dir'])
        on_started()
        if self.wait_reboot:
            self.test.assertTrue(self.adb.rebooted.wait(2), 'adb reboot was not sent')
        if not self.connect:
            raise spflash_install.InstallError(self.error or 'The phone did not appear in download mode.')
        on_line('connect brom successed.')
        on_connected()
        if self.error:
            raise spflash_install.InstallError(self.error)
        for image in images:
            on_progress(image['partition'], 100)
        self.written = [image['partition'] for image in images]
        return {'connected': True}


class InstallTestBase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.root = self.tmp / 'data'
        self.tool_path = self.tmp / 'tool' / 'SPFlashToolV6.sh'
        self.tool_path.parent.mkdir()
        self.tool_path.write_text('#!/bin/sh\n')
        self.adb = FakeAdb()
        self.backups = [{'id': 'b1', 'kind': 'dump', 'serial': SERIAL, 'verified': True}]
        self.records = mock.Mock()
        self.records.list.side_effect = lambda: list(self.backups)
        self.rows = []            # what the Brax catalog lists
        self.fetched = {}
        self.spflash = str(self.tool_path)
        self.dump = DumpService(self.root, adb_path=lambda: '/opt/adb', spflash_path=lambda: self.spflash,
                                runner=self.adb, reboot_delay=0.01, boot_timeout=1, boot_poll=0)
        self.service = InstallService(
            self.root, adb_path=lambda: '/opt/adb', spflash_path=lambda: self.spflash, dump=self.dump,
            records=self.records, runner=self.adb, catalog=lambda: list(self.rows), downloader=self.download,
            fetch=lambda url, limit: self.fetched[url], boot_timeout=1, boot_poll=0)
        self.zip = make_zip(self.tmp / 'dl', name=IODE)

    def download(self, row, dest, progress):
        progress(50, 100)
        (Path(dest) / row['name']).write_bytes(b'zip')

    def device(self, **extra):
        return iode_device(**{'battery': 80, 'os_label': 'iodéOS 7.10', **extra})

    def prepared(self, path=None):
        path = str(path or self.zip)
        self.service.prepare(FakeCtx(), path, official=True)   # as from the Brax downloads list
        return path

    def fake_tool(self, **kwargs):
        tool = FakeTool(self, self.adb, **kwargs)
        patcher = mock.patch.object(install_module.spflash_install, 'run_install', side_effect=tool)
        patcher.start()
        self.addCleanup(patcher.stop)
        return tool

    def blocks(self, review):
        return [c['text'] for c in review['checks'] if c['level'] == 'block']


class CatalogTests(InstallTestBase):
    def row(self, name, **extra):
        base = 'https://download.os-source.co/brax3/x/'
        return {'name': name, 'format': 'spflash', 'size': 1000, 'url': base + name, 'sha256_url': base + name + '.sha256',
                'signature_available': True, **extra}

    def test_names(self):
        self.assertEqual(describe(IODE + '.zip'), {'family': 'iodeos', 'os_label': 'iodéOS', 'version': '7.10',
                                                   'date': '2026-11-27'})
        self.assertEqual(describe(UT + '.zip')['version'], '0.9.8-beta')
        self.assertEqual(describe(UT + '.zip')['family'], 'ubuntu-touch')
        for name in ('baseos-1.0-20260101-brax3-spflash.zip', 'iode-7.10-20261127-brax3-fastboot.zip',
                     'iode-7.10-20261127-brax3-spflash.zip.sha256', 'x.zip'):
            self.assertIsNone(describe(name), name)

    def test_only_the_latest_installable_package_of_each_os_is_listed(self):
        self.rows = [self.row('iode-7.9-20261020-brax3-spflash.zip'), self.row(UT + '.zip'),
                     self.row('ubuntutouchos-0.9.7-beta-20261101-brax3-spflash.zip'),
                     self.row('iode-7.10-20261127-brax3-fastboot.zip', format='fastboot'),
                     self.row('baseos-1.0-20260101-brax3-spflash.zip'),
                     self.row(IODE + '.zip', signature_available=False)]
        listed = self.service.catalog()
        self.assertEqual([r['name'] for r in listed], [UT + '.zip', IODE + '.zip'])
        self.assertEqual([r['signed'] for r in listed], [True, False])
        self.assertTrue(all(r['path'] is None and 'url' not in r for r in listed))

    def test_catalog_failure_is_explained(self):
        def boom():
            raise OSError('no route to host')
        self.service._catalog = boom
        with self.assertRaisesRegex(ValueError, 'could not be read: no route to host.*package file you already have'):
            self.service.catalog()

    def test_download_keeps_checksum_and_signature_next_to_the_package(self):
        row = self.row(IODE + '.zip')
        self.rows = [row]
        self.fetched = {row['sha256_url']: b'abc  x\n', row['url'] + '.minisig': b'sig'}
        ctx = FakeCtx()
        result = self.service.download(ctx, row['name'])
        target = self.root / 'packages' / row['name']
        self.assertEqual(result, {'path': str(target), 'name': row['name']})
        self.assertEqual(Path(str(target) + '.sha256').read_bytes(), b'abc  x\n')
        self.assertEqual(Path(str(target) + '.minisig').read_bytes(), b'sig')
        self.assertEqual(ctx.progress_calls, [(50, 100)])
        self.assertEqual(self.service.catalog()[0]['path'], str(target))

    def test_download_refuses_names_outside_the_catalog_and_cleans_up_a_failure(self):
        with self.assertRaisesRegex(ValueError, 'not in the Brax catalog'):
            self.service.download(FakeCtx(), 'evil.zip')
        row = self.row(IODE + '.zip')
        self.rows = [row]      # the checksum cannot be fetched: self.fetched is empty
        self.service._fetch = mock.Mock(side_effect=OSError('timed out'))
        with self.assertRaisesRegex(ValueError, 'could not be downloaded: timed out'):
            self.service.download(FakeCtx(), row['name'])
        self.assertFalse((self.root / 'packages' / row['name']).exists())

    def test_a_cancelled_download_leaves_no_partial_file(self):
        row = self.row(IODE + '.zip')
        self.rows = [row]
        ctx = FakeCtx()
        ctx.cancelled = True
        with self.assertRaises(JobCancelled):
            self.service.download(ctx, row['name'])
        self.assertEqual([p.name for p in (self.root / 'packages').iterdir()], [])


class PrepareTests(InstallTestBase):
    def test_prepare_checks_unpacks_and_reads_the_plan(self):
        ctx = FakeCtx()
        prepared = self.service.prepare(ctx, str(self.zip))
        self.assertEqual(ctx.steps, list(PREPARE_STEPS))
        self.assertEqual([i['partition'] for i in prepared['images']], ['preloader', 'boot_a', 'super', 'userdata'])
        self.assertEqual((prepared['family'], prepared['version'], prepared['trust'], prepared['signature']),
                         ('iodeos', '7.10', 'Checksum matched', False))
        self.assertTrue(prepared['has_userdata'])
        self.assertTrue((self.root / 'packages' / 'extracted' / prepared['sha256'][:16]).is_dir())

    def test_a_package_without_a_checksum_is_refused(self):
        Path(str(self.zip) + '.sha256').unlink()
        with self.assertRaisesRegex(ValueError, 'has no checksum'):
            self.service.prepare(FakeCtx(), str(self.zip))

    def test_the_published_checksum_is_used_when_none_is_next_to_the_file(self):
        Path(str(self.zip) + '.sha256').unlink()
        url = 'https://download.os-source.co/brax3/x/' + self.zip.name
        self.rows = [{'name': self.zip.name, 'format': 'spflash', 'size': 1, 'url': url, 'sha256_url': url + '.sha256'}]
        self.fetched = {url + '.sha256': (hashlib.sha256(self.zip.read_bytes()).hexdigest() + '  x\n').encode()}
        self.assertEqual(self.service.prepare(FakeCtx(), str(self.zip))['trust'], 'Checksum matched')
        self.fetched = {url + '.sha256': b'0' * 64 + b'  x\n'}
        with self.assertRaisesRegex(ValueError, 'does not match its published checksum'):
            self.service.prepare(FakeCtx(), str(self.zip))

    def test_other_files_are_refused(self):
        other = self.tmp / 'baseos-1.0-20260101-brax3-spflash.zip'
        other.write_bytes(self.zip.read_bytes())
        with self.assertRaisesRegex(ValueError, 'not an iodéOS or Ubuntu Touch SP Flash package'):
            self.service.prepare(FakeCtx(), str(other))
        with self.assertRaisesRegex(ValueError, 'was not found'):
            self.service.prepare(FakeCtx(), str(self.tmp / (IODE + '-x.zip')))
        with self.assertRaisesRegex(ValueError, 'Choose a package first'):
            self.service.prepare(FakeCtx(), None)


class ReviewTests(InstallTestBase):
    def review(self, device=None, connected=None, wipe=None, path=None):
        device = self.device() if device is None else device
        return self.service.review(device, [device] if connected is None else connected, path or self.prepared(), wipe)

    def test_ready_install_keeps_data_by_default(self):
        review = self.review()
        self.assertFalse(review['blocked'], review['checks'])
        self.assertEqual(review['data']['must_wipe'], False)
        self.assertEqual(review['data']['wipe'], False)
        self.assertEqual(review['writes'], ['preloader', 'boot_a', 'super'])
        self.assertEqual(review['never_written'], sorted(spflash_dump.FACTORY_PARTITIONS))
        self.assertEqual((review['confirm_word'], review['serial']), ('INSTALL', SERIAL))
        self.assertEqual(self.review(wipe=True)['writes'][-1], 'userdata')

    def test_review_needs_a_checked_package(self):
        with self.assertRaisesRegex(ValueError, 'Check the package first'):
            self.service.review(self.device(), [self.device()], str(self.zip))

    def test_blocks(self):
        path = self.prepared()
        cases = {
            'factory partitions backup': lambda: self.backups.clear(),
            'slot B': lambda: setattr(self.adb, 'slot', '_b'),
            'SP Flash Tool was not found': lambda: setattr(self, 'spflash', None),
        }
        for text, change in cases.items():
            with self.subTest(text):
                saved = (list(self.backups), self.adb.slot, self.spflash)
                change()
                review = self.review(path=path)
                self.assertTrue(review['blocked'])
                self.assertTrue(any(text in b for b in self.blocks(review)), self.blocks(review))
                self.backups[:], self.adb.slot, self.spflash = saved
        self.assertIn('Charge it', ' '.join(self.blocks(self.review(self.device(battery=12), path=path))))
        self.assertIn('Start the phone normally', ' '.join(self.blocks(self.review(self.device(mode='meta'), path=path))))
        self.assertIn('Connect the BraX3', ' '.join(self.blocks(self.service.review(None, [], path))))
        other = iode_device(serial='OTHER')
        self.assertIn('Unplug every other phone', ' '.join(self.blocks(self.review(connected=[self.device(), other], path=path))))

    def test_a_backup_of_another_phone_or_an_unverified_one_does_not_count(self):
        path = self.prepared()
        for backup in ({'kind': 'dump', 'serial': 'OTHER', 'verified': True},
                       {'kind': 'dump', 'serial': SERIAL, 'verified': False},
                       {'kind': 'image', 'serial': SERIAL, 'verified': True}):
            self.backups[:] = [backup]
            self.assertTrue(self.review(path=path)['blocked'], backup)

    def test_another_os_is_a_firmware_upgrade_that_erases_the_data(self):
        ut = make_zip(self.tmp / 'ut', name=UT)
        review = self.review(path=self.prepared(ut), wipe=False)
        self.assertFalse(review['blocked'], review['checks'])
        self.assertEqual((review['method'], review['method_label']), ('upgrade', 'Firmware upgrade'))
        self.assertEqual((review['data']['must_wipe'], review['data']['wipe']), (True, True))
        self.assertIn('switching from iodéOS to Ubuntu Touch', review['data']['reason'])
        self.assertEqual(review['writes'][-1], 'userdata')
        self.assertEqual(self.review()['method'], 'download')

    def test_another_os_is_refused_when_the_package_does_not_keep_a_factory_partition(self):
        parts = tuple((n, f, d, 'INVISIBLE' if n == 'nvram' else None) for n, f, d in PARTS)
        ut = make_zip(self.tmp / 'ut', parts=parts, name=UT)
        review = self.review(path=self.prepared(ut))
        self.assertIn('does not mark nvram as kept in a firmware upgrade', ' '.join(self.blocks(review)))
        # The same package is fine over its own OS: nothing but the listed partitions is touched there.
        own = make_zip(self.tmp / 'own', parts=parts, name=IODE)
        self.assertFalse(self.review(path=self.prepared(own))['blocked'])

    def test_no_older_version_from_the_downloads_list(self):
        old = make_zip(self.tmp / 'old', name='iode-7.9-20261020-brax3-spflash')
        self.service.prepare(FakeCtx(), str(old), official=True)
        review = self.review(path=str(old))
        self.assertIn('iodéOS 7.9 is older than the installed iodéOS 7.10', ' '.join(self.blocks(review)))
        self.assertTrue(review['downgrade'])
        # The same version again, and a newer one, are not downgrades.
        self.service.prepare(FakeCtx(), str(self.zip), official=True)
        self.assertFalse(self.review(path=str(self.zip))['downgrade'])
        self.assertFalse(self.review(self.device(os_label='iodéOS 7.9'), path=str(self.zip))['blocked'])
        self.assertFalse(self.review(self.device(os_label='iodéOS'), path=str(old))['downgrade'])   # version unknown

    def test_a_custom_rom_is_a_firmware_upgrade_that_erases_the_data(self):
        old = make_zip(self.tmp / 'custom-old', name='iode-7.9-20261020-brax3-spflash')
        self.service.prepare(FakeCtx(), str(old))                        # an older version is blocked for a file too
        review = self.review(path=str(old))
        self.assertIn('older version is blocked', ' '.join(self.blocks(review)))
        for device in (self.device(), self.device(os_label='iodéOS 7.9')):   # the same version, or a newer one
            path = make_zip(self.tmp / ('custom-' + device['os_label'].replace(' ', '')), name=IODE)
            self.service.prepare(FakeCtx(), str(path))                   # a file chosen by the user
            review = self.review(device, path=str(path), wipe=False)
            self.assertFalse(review['blocked'], review['checks'])
            self.assertEqual((review['method'], review['data']['must_wipe'], review['downgrade']), ('upgrade', True, False))
            self.assertIn('custom ROM', review['data']['reason'])
            self.assertNotIn('owngrade', ' '.join(c['text'] for c in review['checks']))

    def test_unreadable_slot_and_battery_are_warnings(self):
        self.adb.slot = ''
        review = self.review(self.device(battery=None))
        self.assertFalse(review['blocked'])
        self.assertEqual(sum(c['level'] == 'warn' for c in review['checks']), 3)   # no signature, slot, battery


class RescueInstallTests(InstallTestBase):
    """Install OS for a phone that does not start: no running phone, firmware upgrade, data erased, by hand."""

    RESCUED = 'RESCUE-D83EEF0000B3'

    def setUp(self):
        super().setUp()
        self.backups.append({'id': 'r1', 'kind': 'dump', 'serial': self.RESCUED, 'verified': True})

    def test_review_needs_no_phone_but_the_backup_rescue_made(self):
        path = self.prepared()
        review = self.service.review(None, [], path, None, rescue=self.RESCUED)
        self.assertFalse(review['blocked'], review['checks'])
        self.assertEqual((review['rescue'], review['serial'], review['method'], review['data']['must_wipe'],
                          review['restart_needed']), (True, self.RESCUED, 'upgrade', True, True))
        self.assertIn('userdata', review['writes'])
        self.assertIn('slot A', ' '.join(c['text'] for c in review['checks'] if c['level'] == 'warn'))
        other = self.service.review(None, [], path, None, rescue='RESCUE-000000000001')
        self.assertIn('no verified factory partitions backup', ' '.join(self.blocks(other)))
        two = self.service.review(None, [self.device(), self.device(serial='X')], path, None, rescue=self.RESCUED)
        self.assertIn('Unplug every other phone', ' '.join(self.blocks(two)))
        with self.assertRaisesRegex(ValueError, 'Read the phone'):
            self.service.review(None, [], path, None, rescue=' ')

    def test_a_package_that_does_not_keep_the_factory_partitions_is_refused(self):
        path = self.prepared()
        self.service._prepared[path]['plan']['kept_by_upgrade'] = ['proinfo']
        review = self.service.review(None, [], path, None, rescue=self.RESCUED)
        self.assertIn('does not start', ' '.join(self.blocks(review)))

    def test_install_waits_for_a_restart_by_hand_and_uses_a_firmware_upgrade(self):
        tool, ctx = self.fake_tool(wait_reboot=False), FakeCtx()
        path = self.prepared()
        result = self.service.run(ctx, None, [], path, True, 'INSTALL', rescue=self.RESCUED)
        self.assertEqual(ctx.restart_flags, [True, False])
        self.assertNotIn('reboot', [call[-1] for call in self.adb.calls])
        self.assertEqual((result['method'], result['wiped']), ('upgrade', True))
        self.assertIn('userdata', tool.written)
        record = Path(result['path'])
        self.assertIn('<FLASH-UPDATE', (record / 'spflash-config.xml').read_text())
        plan = json.loads((record / 'plan.json').read_bytes())
        self.assertEqual((plan['serial'], plan['from']), (self.RESCUED, {'profile': 'unknown', 'fingerprint': None}))
        self.assertIs(result['first_start']['confirmed'], None)

    def test_install_without_the_rescue_backup_writes_nothing(self):
        tool = self.fake_tool(wait_reboot=False)
        with self.assertRaisesRegex(NothingWritten, 'no verified factory partitions backup'):
            self.service.run(FakeCtx(), None, [], self.prepared(), True, 'INSTALL', rescue='RESCUE-000000000001')
        self.assertFalse(tool.called)


class RunTests(InstallTestBase):
    def run_install(self, wipe=False, typed='INSTALL', device=None, path=None, ctx=None):
        device = device or self.device()
        return self.service.run(ctx or FakeCtx(), device, [device], path or self.prepared(), wipe, typed)

    def test_install_keeping_data(self):
        tool, ctx = self.fake_tool(), FakeCtx()
        path = self.prepared()
        extracted = Path(self.service._prepared[path]['extracted'])
        result = self.run_install(ctx=ctx, path=path)
        self.assertEqual(tool.written, ['preloader', 'boot_a', 'super'])
        self.assertEqual(ctx.steps, list(INSTALL_STEPS))
        self.assertEqual(ctx.progress_calls[-1], (100, 100))
        self.assertEqual((result['partitions'], result['wiped'], result['os_label']), (3, False, 'iodéOS'))
        self.assertIs(result['first_start']['confirmed'], True)
        record = Path(result['path'])
        self.assertEqual(record.parent, self.root / 'installs')
        manifest = json.loads((record / 'manifest.json').read_bytes())
        self.assertEqual((manifest['serial'], manifest['wipe'], manifest['package']['name']), (SERIAL, False, self.zip.name))
        self.assertEqual([i['partition'] for i in manifest['images']], tool.written)
        self.assertEqual((record / 'manifest.sha256').read_text(),
                         hashlib.sha256((record / 'manifest.json').read_bytes()).hexdigest())
        self.assertNotIn('userdata', (record / 'spflash-config.xml').read_text())
        self.assertIn('<WRITE-PARTITIONS', (record / 'spflash-config.xml').read_text())
        self.assertEqual((result['method'], tool.kwargs['backup_dir']), ('download', None))
        self.assertFalse(extracted.exists())       # the unpacked images are removed, the zip stays
        self.assertTrue(self.zip.is_file())

    def test_install_erasing_data_does_not_wait_for_a_phone_that_cannot_answer(self):
        tool = self.fake_tool()
        result = self.run_install(wipe=True)
        self.assertEqual(tool.written[-1], 'userdata')
        self.assertIs(result['first_start']['confirmed'], None)
        self.assertIn('finish the setup on the phone', result['first_start']['message'])
        self.assertIn('choose Reboot system now', result['first_start']['message'])

    def test_first_start_with_another_build_is_reported(self):
        self.fake_tool()
        device = self.device()
        self.adb.fingerprint = profiles.UBUNTU_TOUCH.fingerprint
        result = self.run_install(device=device)
        self.assertIs(result['first_start']['confirmed'], False)

    def test_refusals_write_nothing_and_never_start_the_tool(self):
        tool = self.fake_tool()
        path = self.prepared()
        with self.assertRaisesRegex(NothingWritten, 'Type INSTALL'):
            self.run_install(typed='install', path=path)
        self.backups.clear()
        with self.assertRaisesRegex(NothingWritten, 'factory partitions backup'):
            self.run_install(path=path)
        self.backups.append({'kind': 'dump', 'serial': SERIAL, 'verified': True})
        ut = self.prepared(make_zip(self.tmp / 'ut', name=UT))
        with self.assertRaisesRegex(NothingWritten, 'erases your data'):
            self.run_install(wipe=False, path=ut)
        with self.assertRaisesRegex(NothingWritten, 'Check the package first'):
            self.run_install(path=str(self.tmp / 'unknown.zip'))
        self.zip.write_bytes(self.zip.read_bytes() + b'x')
        with self.assertRaisesRegex(NothingWritten, 'changed since it was checked'):
            self.run_install(path=path)
        self.assertIsNone(tool.written)
        self.assertFalse(self.adb.rebooted.is_set())
        self.assertFalse((self.root / 'installs').exists())

    def test_a_failure_before_the_tool_has_the_phone_writes_nothing(self):
        self.fake_tool(connect=False)
        with self.assertRaisesRegex(NothingWritten, 'Nothing was written to the phone'):
            self.run_install()

    def test_a_failure_during_the_write_is_not_reported_as_nothing_written(self):
        self.fake_tool(error='S_STORAGE_WRITE_FAILED')
        with self.assertRaises(ValueError) as caught:
            self.run_install()
        self.assertNotIsInstance(caught.exception, NothingWritten)
        self.assertIn('The phone may not start', str(caught.exception))

    def test_install_of_another_os_is_a_firmware_upgrade(self):
        tool = self.fake_tool()
        result = self.run_install(wipe=True, path=self.prepared(make_zip(self.tmp / 'ut', name=UT)))
        self.assertEqual((result['method'], result['wiped'], tool.kwargs['method']), ('upgrade', True, 'upgrade'))
        record = Path(result['path'])
        config = (record / 'spflash-config.xml').read_text()
        self.assertIn('<FLASH-UPDATE', config)
        self.assertNotIn('WRITE-PARTITIONS version', config)
        self.assertIn(f'<backup_folder>{record / "tool-backup"}</backup_folder>', config)
        self.assertEqual(json.loads((record / 'manifest.json').read_bytes())['method'], 'upgrade')

    def test_a_partition_table_refusal_is_reported_as_nothing_written(self):
        self.fake_tool(error='CMD:WRITE-PARTITIONS command execute failed, return error code: -1, error msg: '
                             'GPT layout change. FW upgrade or Format all first.')
        with self.assertRaisesRegex(NothingWritten, 'another partition table.*hold Power'):
            self.run_install()

    def test_job_kinds(self):
        monitor = mock.Mock()
        kinds = install_module.job_kinds(self.service, monitor)
        self.assertEqual({k: v[1] for k, v in kinds.items()},
                         {'install.download': False, 'install.prepare': False, 'install.run': True,
                          'restore.identity': True})


if __name__ == '__main__':
    unittest.main()


class RestoreImageTests(InstallTestBase):
    """Restore from a device image: the package's firmware upgrade with the backup's system images."""

    def setUp(self):
        super().setUp()
        from tests.test_spflash_install import make_backup
        self.folder = self.root / 'images' / 'img1'
        self.partitions = make_backup(self.folder)
        manifest = {'serial': SERIAL, 'profile': 'iodeos', 'fingerprint': self.device()['fingerprint'],
                    'partitions': self.partitions}
        (self.folder / 'manifest.json').write_text(json.dumps(manifest))
        self.image = {'id': 'img1', 'kind': 'image', 'serial': SERIAL, 'verified': True, 'path': str(self.folder),
                      'created': '2026-12-04T10:06:05+00:00', 'os': 'iodeos', 'os_label': 'iodéOS'}
        self.backups.append(self.image)

    def review(self, device=None, path=None, backup='img1'):
        device = device or self.device()
        return self.service.review(device, [device], path or self.prepared(), None, backup=backup)

    def run_restore(self, typed='RESTORE', ctx=None, path=None, device=None):
        device = device or self.device()
        return self.service.run(ctx or FakeCtx(), device, [device], path or self.prepared(), True, typed, backup='img1')

    def test_review_is_a_firmware_upgrade_that_erases_and_names_both_sources(self):
        review = self.review()
        self.assertFalse(review['blocked'], self.blocks(review))
        self.assertEqual((review['method'], review['confirm_word']), ('upgrade', 'RESTORE'))
        self.assertTrue(review['data']['must_wipe'])
        self.assertEqual(review['restore']['from_backup'], ['boot_a', 'super'])
        self.assertEqual(review['restore']['from_package'], ['preloader', 'userdata'])
        self.assertEqual(review['writes'], ['preloader', 'boot_a', 'super', 'userdata'])
        self.assertFalse(set(review['writes']) & set(review['never_written']))
        self.assertTrue(any('another build' in c['text'] for c in review['checks'] if c['level'] == 'warn'))

    def test_the_same_build_as_the_package_is_recognised(self):
        path = self.prepared()
        packaged = next(i for i in self.service._prepared[path]['plan']['images'] if i['partition'] == 'boot_a')
        data = (self.folder / 'boot_a.img').read_bytes()
        Path(packaged['path']).write_bytes(data)
        review = self.review(path=path)
        self.assertTrue(any('same build' in c['text'] for c in review['checks'] if c['level'] == 'pass'))

    def test_refusals(self):
        self.image['serial'] = 'BX3OTHER00000001'
        self.assertTrue(any('another phone' in b for b in self.blocks(self.review())))
        self.image['serial'] = SERIAL
        self.image['os'], self.image['os_label'] = 'ubuntu-touch', 'Ubuntu Touch'
        self.assertTrue(any('Choose the Ubuntu Touch package' in b for b in self.blocks(self.review())))
        self.image['os'], self.image['os_label'] = 'iodeos', 'iodéOS'
        self.image['verified'] = False
        self.assertTrue(any('does not match its checksum' in b for b in self.blocks(self.review())))
        self.image['verified'] = True
        (self.folder / 'misc.img').write_bytes(b'\0' * 2048 + b'_b\0\0BCAB' + b'\0' * 64)
        self.assertTrue(any('slot B' in b for b in self.blocks(self.review())))
        with self.assertRaisesRegex(ValueError, 'was not found'):
            self.review(backup='nope')

    def test_an_older_build_than_the_phone_runs_is_blocked(self):
        device = self.device(fingerprint='BraX/lineage_brax3/brax3:16/BP4A.251205.006/131:user/release-keys',
                             os_family='iodeos')
        manifest = json.loads((self.folder / 'manifest.json').read_text())
        manifest['fingerprint'] = 'BraX/lineage_brax3/brax3:16/BP4A.251205.006/130:user/release-keys'
        (self.folder / 'manifest.json').write_text(json.dumps(manifest))
        self.assertTrue(any('older build (130)' in b for b in self.blocks(self.review(device=device))))

    def test_restore_writes_the_backup_images_with_a_firmware_upgrade(self):
        tool, ctx = self.fake_tool(), FakeCtx()
        result = self.run_restore(ctx=ctx)
        self.assertEqual(tool.written, ['preloader', 'boot_a', 'super', 'userdata'])
        self.assertEqual((result['method'], result['restored_from'], result['wiped']), ('upgrade', 'img1', True))
        record = Path(result['path'])
        config = (record / 'spflash-config.xml').read_text()
        self.assertIn('<FLASH-UPDATE', config)
        self.assertIn(f'<pt name="boot_a">{self.folder / "boot_a.img"}</pt>', config)
        self.assertIn(f'<pt name="super">{self.folder / "super.img"}</pt>', config)
        for name in ('nvram', 'nvdata', 'proinfo', 'protect1', 'persist'):
            self.assertNotIn(f'name="{name}"', config)
        manifest = json.loads((record / 'manifest.json').read_bytes())
        self.assertEqual(manifest['restored_from'], 'img1')
        self.assertEqual({i['partition']: i['source'] for i in manifest['images']},
                         {'preloader': 'package', 'boot_a': 'backup', 'super': 'backup', 'userdata': 'package'})

    def test_a_signed_image_is_written_cut_to_its_real_length(self):
        from tests.test_spflash_install import mtk_image
        image = mtk_image([(3000, 16), (200, 16)])
        data = image + b'\0' * (len((self.folder / 'boot_a.img').read_bytes()) - len(image))
        (self.folder / 'boot_a.img').write_bytes(data)
        manifest = json.loads((self.folder / 'manifest.json').read_text())
        manifest['partitions']['boot_a']['sha256'] = hashlib.sha256(data).hexdigest()
        (self.folder / 'manifest.json').write_text(json.dumps(manifest))
        seen = {}
        tool = self.fake_tool()
        real = install_module.spflash_install.run_install.side_effect

        def capture(*args, images, **kwargs):
            seen.update({i['partition']: Path(i['path']).read_bytes() for i in images})
            return real(*args, images=images, **kwargs)
        install_module.spflash_install.run_install.side_effect = capture
        result = self.run_restore()
        self.assertEqual(seen['boot_a'], image)
        self.assertEqual(len(seen['super']), len((self.folder / 'super.img').read_bytes()))   # raw: whole
        self.assertFalse((Path(result['path']) / 'restore-images').exists())                 # copies removed
        self.assertTrue(tool.called)

    def test_without_a_package_the_apps_restore_files_stand_in(self):
        from tests.test_spflash_install import make_package
        made = []

        def fake_restore_package(folder, family):
            # The test scatter instead of the real one: its partitions are the backup's sizes.
            source = make_package(self.tmp / f'src{len(made)}')
            for image in ('boot.img', 'super.img'):
                (source / image).unlink()
            shutil.copytree(source, folder)
            made.append((Path(folder), family))
            return Path(folder)
        with mock.patch.object(install_module.spflash_install, 'restore_package', side_effect=fake_restore_package):
            key = 'backup:img1'
            review = self.service.review(self.device(), [self.device()], key, None, backup='img1')
            self.assertFalse(review['blocked'], self.blocks(review))
            self.assertTrue(review['restore']['without_package'])
            self.assertEqual(review['restore']['from_backup'], ['boot_a', 'super'])
            self.assertIn('No download needed', review['checks'][0]['text'])
            self.assertEqual(made[0][1], 'iodeos')
            with self.assertRaisesRegex(ValueError, 'another device image backup'):
                self.service.review(self.device(), [self.device()], 'backup:other', None, backup='img1')
            tool = self.fake_tool()
            device = self.device()
            result = self.service.run(FakeCtx(), device, [device], key, True, 'RESTORE', backup='img1')
        self.assertEqual(tool.written, ['preloader', 'boot_a', 'super', 'userdata'])
        self.assertEqual(result['restored_from'], 'img1')
        self.assertFalse(made[0][0].exists())             # the assembled files are removed after the run

    def test_a_damaged_backup_image_stops_before_the_tool_starts(self):
        tool = self.fake_tool()
        data = bytearray((self.folder / 'super.img').read_bytes())
        data[100] ^= 0xFF
        (self.folder / 'super.img').write_bytes(bytes(data))
        with self.assertRaisesRegex(NothingWritten, 'super does not match its checksum'):
            self.run_restore()
        self.assertFalse(tool.called)

    def test_the_restore_word_is_required(self):
        tool = self.fake_tool()
        with self.assertRaisesRegex(NothingWritten, 'Type RESTORE to confirm the restore'):
            self.run_restore(typed='INSTALL')
        self.assertFalse(tool.called)


class IdentityRestoreTests(InstallTestBase):
    """The identity restore: a factory partitions backup written back to its phone, nothing else."""

    def setUp(self):
        super().setUp()
        # The machinery is kept and tested; the phone refuses the write, so it is off (IDENTITY_RESTORE_WORKS).
        patcher = mock.patch.object(install_module, 'IDENTITY_RESTORE_WORKS', True)
        patcher.start()
        self.addCleanup(patcher.stop)
        from datetime import datetime, timezone
        from tests.test_spflash_install import make_factory_backup
        self.folder = self.root / 'dumps' / 'd1'
        partitions = make_factory_backup(self.folder)
        self.manifest = {'serial': SERIAL, 'partitions': partitions,
                         'macs': {'wifi_mac': 'D8:3E:EF:00:00:23', 'bt_mac': 'D8:3E:EF:00:00:B3'}}
        (self.folder / 'manifest.json').write_text(json.dumps(self.manifest))
        self.row = {'id': 'd1', 'kind': 'dump', 'serial': SERIAL, 'verified': True, 'path': str(self.folder),
                    'created': datetime.now(timezone.utc).isoformat()}
        self.backups[:] = [self.row]

    def review(self, device=None, connected=None):
        device = device or self.device()
        return self.service.identity_review(device, connected or [device], 'd1')

    def test_refused_before_anything_is_written_while_the_phone_refuses_nvdata(self):
        tool = self.fake_tool()
        with mock.patch.object(install_module, 'IDENTITY_RESTORE_WORKS', False):
            self.assertIn(install_module.IDENTITY_REFUSED, self.blocks(self.review()))
            device = self.device()
            with self.assertRaisesRegex(NothingWritten, 'Use Write Identity'):
                self.service.identity_run(FakeCtx(), device, [device], 'd1', 'IDENTITY')
        self.assertFalse(tool.called)

    def test_review_lists_the_factory_partitions_and_asks_for_identity(self):
        review = self.review()
        self.assertFalse(review['blocked'], self.blocks(review))
        self.assertEqual(review['writes'], list(spflash_dump.FACTORY_PARTITIONS))
        self.assertEqual((review['confirm_word'], review['family']), ('IDENTITY', 'iodeos'))
        self.assertFalse(list((self.root / 'packages' / 'extracted').glob('identity-*')))   # nothing left behind

    def test_refusals(self):
        self.row['serial'] = 'BX3OTHER00000001'
        self.assertTrue(any('another phone' in b for b in self.blocks(self.review())))
        self.row['serial'] = SERIAL
        self.row['created'] = '2026-01-01T00:00:00+00:00'
        self.assertTrue(any('Make a factory partitions backup first' in b for b in self.blocks(self.review())))
        self.row['created'] = self.backups[0]['created'] = '2099-01-01T00:00:00+00:00'
        device = self.device()
        self.assertTrue(any('Unplug every other phone' in b for b in self.blocks(self.review(device, [device, device]))))
        self.assertTrue(any('Start the phone normally' in b for b in self.blocks(self.review(self.device(mode='flash')))))
        with self.assertRaisesRegex(ValueError, 'was not found'):
            self.service.identity_review(device, [device], 'nope')

    def test_differing_mac_addresses_are_pointed_out(self):
        from datetime import datetime, timezone
        newer = self.root / 'dumps' / 'd2'
        newer.mkdir(parents=True)
        (newer / 'manifest.json').write_text(json.dumps(dict(self.manifest, macs={'wifi_mac': '00:11:22:33:44:55', 'bt_mac': '00:11:22:33:44:56'})))
        self.backups.append({'id': 'd2', 'kind': 'dump', 'serial': SERIAL, 'verified': True, 'path': str(newer),
                             'created': datetime.now(timezone.utc).replace(year=2099).isoformat()})
        review = self.review()
        self.assertTrue(any('MAC addresses in this backup differ' in c['text'] for c in review['checks'] if c['level'] == 'warn'))

    def test_run_writes_only_the_factory_partitions(self):
        tool, ctx = self.fake_tool(), FakeCtx()
        device = self.device()
        result = self.service.identity_run(ctx, device, [device], 'd1', 'IDENTITY')
        self.assertEqual(tool.written, list(spflash_dump.FACTORY_PARTITIONS))
        self.assertEqual(tool.kwargs['method'], 'download')
        self.assertEqual(ctx.steps, list(install_module.IDENTITY_STEPS))
        record = Path(result['path'])
        config = (record / 'spflash-config.xml').read_text()
        self.assertIn('<WRITE-PARTITIONS', config)
        self.assertIn(f'<pt name="nvram">{self.folder / "nvram.img"}</pt>', config)
        self.assertNotIn('boot_a', config)
        manifest = json.loads((record / 'manifest.json').read_text())
        self.assertEqual((manifest['kind'], manifest['restored_from']), ('identity-restore', 'd1'))
        self.assertFalse((record / 'restore-files').exists())
        self.assertIn('*#06#', result['check'])

    def test_the_word_and_a_damaged_backup_stop_before_the_tool(self):
        tool = self.fake_tool()
        device = self.device()
        with self.assertRaisesRegex(NothingWritten, 'Type IDENTITY'):
            self.service.identity_run(FakeCtx(), device, [device], 'd1', 'RESTORE')
        with open(self.folder / 'nvdata.img', 'r+b') as f:
            f.write(b'\xff')
        with self.assertRaisesRegex(NothingWritten, 'nvdata does not match its checksum'):
            self.service.identity_run(FakeCtx(), device, [device], 'd1', 'IDENTITY')
        self.assertFalse(tool.called)
