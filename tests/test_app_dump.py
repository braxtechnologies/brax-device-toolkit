import hashlib
import json
import os
import re
import subprocess
import tempfile
import threading
import time
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from brax_snwriter import profiles, spflash_dump
from brax_snwriter.app.bus import EventBus
from brax_snwriter.app.devices import DeviceSnapshot
from brax_snwriter.app.jobs import JobCancelled, JobRunner
from brax_snwriter.app.services import dump as dump_module
from brax_snwriter.app.services.dump import DUMP_STEPS, POWER_HINT, DumpService
from brax_snwriter.app.services import restart
from brax_snwriter.app.services.records import RecordsService
from brax_snwriter.app.services.restart import AutoRestart
from tests.helpers_phone import FakePhone

SERIAL = 'BX3IODEPHONE0001'
SIZES = {name: 4096 * (i + 1) for i, name in enumerate(spflash_dump.FACTORY_PARTITIONS)}
MACS = {'wifi_mac': 'D8:3E:EF:00:00:23', 'bt_mac': 'D8:3E:EF:00:00:B3'}
FLASH_XML = ('<?xml version="1.0" encoding="UTF-8" ?>\n<flash-mode><dagent>DA_BR.bin</dagent>'
             '<scatter>../MT6835_Android_scatter.xml</scatter></flash-mode>\n')


def scatter_xml(sizes):
    body = ''.join(f'<partition_index name="SYS{n}"><partition_name>{name}</partition_name>'
                   f'<partition_size>{hex(size)}</partition_size></partition_index>'
                   for n, (name, size) in enumerate(sizes.items()))
    return f'<?xml version="1.0" encoding="utf-8"?>\n<root><storage_type name="UFS">{body}</storage_type></root>\n'


def make_package(folder, sizes=SIZES, name='iode-7.10-20261127-brax3-spflash'):
    package = Path(folder) / name
    (package / 'download_agent').mkdir(parents=True)
    (package / 'download_agent' / 'flash.xml').write_text(FLASH_XML)
    (package / 'MT6835_Android_scatter.xml').write_text(scatter_xml(sizes))
    return package


def iode_device(**extra):
    device = {'serial': SERIAL, 'mode': 'normal', 'model': 'BraX3', 'os_family': 'iodeos',
              'fingerprint': profiles.IODEOS.fingerprint, 'profile': 'iodeos', 'supported': True,
              'unsupported_reason': None, 'usb_location': '1-2', 'port': None}
    device.update(extra)
    return device


def ut_device():
    return iode_device(os_family='ubuntu-touch', fingerprint=profiles.UBUNTU_TOUCH.fingerprint,
                       profile='ubuntu-touch')


class FakeCtx:
    def __init__(self):
        self.steps, self.logs, self.progress_calls, self.restart_flags = [], [], [], []
        self.record_dir, self.cancelled, self.requested = None, False, False
        self.restart_deadlines, self.unlock_flags, self.unlock_deadlines = [], [], []

    def step(self, name):
        self.steps.append(name)

    def log(self, entry):
        self.logs.append(entry)

    def progress(self, done, total, log=True):
        self.progress_calls.append((done, total))

    def awaiting_restart(self, waiting, deadline=None):
        self.restart_flags.append(waiting)
        self.restart_deadlines.append(deadline)

    def awaiting_unlock(self, waiting, deadline=None):
        self.unlock_flags.append(waiting)
        self.unlock_deadlines.append(deadline)

    def restart_requested(self):
        self.requested = True


class FakeAdb:
    """subprocess.run stand-in for adb: records calls, reports a finished start."""

    def __init__(self, boot_completed='1', reboot_code=0):
        self.calls = []
        self.bt_mac = MACS['bt_mac'].lower()   # what `settings get secure bluetooth_address` prints
        self.bt_code = 0
        self.boot_completed = boot_completed
        self.reboot_code = reboot_code
        self.rebooted = threading.Event()
        self.entered = threading.Event()   # adb reboot was started
        self.release = None                # if set: adb reboot blocks until this event

    def __call__(self, args, **kwargs):
        self.calls.append(list(args))
        if args[-1] == 'reboot':
            self.entered.set()
            if self.release is not None:
                self.release.wait(2)
            self.rebooted.set()
            return subprocess.CompletedProcess(args, self.reboot_code, '', '')
        if args[-1] == 'bluetooth_address':
            return subprocess.CompletedProcess(args, self.bt_code, self.bt_mac + '\n', '')
        out = {'sys.boot_completed': self.boot_completed, 'ro.serialno': SERIAL}.get(args[-1], '')
        return subprocess.CompletedProcess(args, 0, out + '\n', '')

    def reboots(self):
        return [c for c in self.calls if c[-1] == 'reboot']


class FakeTool:
    """run_dump stand-in: validates the config with the real checker, then acts like the tool."""

    def __init__(self, test, adb, sizes=SIZES, wait_reboot=True, cancel_after_start=None, error=None,
                 after_first_progress=None, start_error=None, before_connect=None, after_connect=None):
        self.test, self.adb, self.sizes = test, adb, sizes
        self.wait_reboot, self.cancel_after_start, self.error = wait_reboot, cancel_after_start, error
        self.after_first_progress, self.start_error = after_first_progress, start_error
        self.before_connect, self.after_connect = before_connect, after_connect
        self.events = []
        self.called = False

    def __call__(self, tool, config_path, *, out_dir, flash_xml, log_dir, on_progress, on_partition_done,
                 should_cancel, on_started=None, on_connected=None, on_line=None, **kwargs):
        self.called = True
        self.kwargs = kwargs
        if self.start_error:
            raise spflash_dump.DumpError(self.start_error)
        allowed = kwargs.get('allowed', spflash_dump.FACTORY_PARTITIONS)
        self.test.assertEqual(spflash_dump._validate_config(config_path, out_dir, flash_xml, log_dir, allowed),
                              len(allowed))
        on_started()
        self.events.append('started')
        if self.cancel_after_start:
            self.cancel_after_start()
            deadline = time.monotonic() + 2
            while not should_cancel() and time.monotonic() < deadline:
                time.sleep(0.01)
            raise spflash_dump.DumpCancelled('The backup was cancelled.')
        if self.wait_reboot:
            self.test.assertTrue(self.adb.rebooted.wait(2), 'adb reboot was not sent')
            self.events.append('rebooted')
        if self.before_connect:
            self.before_connect()
        on_line('connect brom successed.')
        on_connected()
        if self.after_connect:
            self.after_connect()
        Path(log_dir, 'SPFlash.log').write_text('tool log\n')  # written by the tool with its own umask
        if self.error:
            raise spflash_dump.DumpError(self.error)
        for index, (name, size) in enumerate(self.sizes.items()):
            for percent in (0, 50, 100):
                on_line(f'{percent}% of data readback to PC(about 0.01M)')
                on_progress(percent)
                if self.after_first_progress:
                    self.after_first_progress()
                    self.after_first_progress = None
            Path(out_dir, name + '.img').write_bytes(bytes([index]) * size)
            on_line('CMD:READ-PARTITION command execute successed.')
            on_partition_done(index)
        on_line('CMD:REBOOT command execute successed.')


class DumpTestBase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / 'data'
        self.tool_path = Path(tmp.name) / 'tool' / 'SPFlashToolV6.sh'
        self.tool_path.parent.mkdir()
        self.tool_path.write_text('#!/bin/sh\n')
        self.package = make_package(Path(tmp.name) / 'pkgs')
        self.adb = FakeAdb()
        self.service = self.make_service()
        decode = mock.patch.object(dump_module.nv_macs, 'decode', return_value=dict(MACS))
        self.decode = decode.start()
        self.addCleanup(decode.stop)

    def make_service(self, adb='/opt/adb'):
        return DumpService(self.root, adb_path=lambda: adb, spflash_path=lambda: str(self.tool_path),
                           runner=self.adb, reboot_delay=0.01, boot_timeout=1, boot_poll=0)

    def fake_tool(self, **kwargs):
        tool = FakeTool(self, self.adb, **kwargs)
        patcher = mock.patch.object(dump_module.spflash_dump, 'run_dump', side_effect=tool)
        patcher.start()
        self.addCleanup(patcher.stop)
        return tool

    def logged(self, ctx):
        return ' | '.join(entry['msg'] for entry in ctx.logs)


class DumpSupportTests(DumpTestBase):
    def test_support(self):
        support = self.service.support(iode_device())
        self.assertEqual(support, {'supported': True, 'reason': None, 'tool': str(self.tool_path),
                                   'partitions': list(spflash_dump.FACTORY_PARTITIONS), 'restart_needed': False})
        self.assertTrue(self.service.support(ut_device())['restart_needed'])
        self.assertFalse(self.service.support(None)['supported'])
        self.assertFalse(self.service.support(iode_device(supported=False))['supported'])
        no_tool = DumpService(self.root, adb_path=lambda: '/opt/adb', spflash_path=lambda: None)
        refused = no_tool.support(iode_device())
        self.assertEqual((refused['supported'], refused['tool']), (False, None))
        self.assertIn('SP Flash Tool not found', refused['reason'])
        self.assertIn('ADB', self.make_service(adb=None).support(iode_device())['reason'])

    def test_inspect_package_folder_is_unverified(self):
        info = self.service.inspect_package(str(self.package))
        self.assertEqual((info['package_verified'], info['verified'], info['os_hint']), (False, None, 'iodeos'))
        self.assertEqual(info['partitions'], SIZES)
        self.assertTrue(info['warning'])

    def test_inspect_without_a_path_uses_the_built_in_files(self):
        for path in (None, '', '  '):
            info = self.service.inspect_package(path)
            self.assertEqual((info['builtin'], info['path'], info['package_verified'], info['warning'],
                              info['os_hint']), (True, None, True, None, None))
            self.assertEqual(info['package_name'], spflash_dump.BUILTIN_NAME)
            self.assertEqual(list(info['partitions']), list(spflash_dump.FACTORY_PARTITIONS))
            self.assertTrue(Path(info['flash_xml']).is_file())
        self.assertIs(self.service.inspect_package(str(self.package))['builtin'], False)
        with self.assertRaisesRegex(ValueError, 'not valid'):
            self.service.inspect_package(7)

    def test_inspect_zip_with_matching_sidecar_is_verified(self):
        zip_path = self.package.parent / 'pkg.zip'
        with zipfile.ZipFile(zip_path, 'w') as z:
            for path in self.package.rglob('*'):
                if path.is_file():
                    z.write(path, path.relative_to(self.package.parent))
        digest = hashlib.sha256(zip_path.read_bytes()).hexdigest()
        Path(str(zip_path) + '.sha256').write_text(digest + '  pkg.zip\n')
        info = self.service.inspect_package(str(zip_path))
        self.assertEqual((info['package_verified'], info['warning']), (True, None))
        self.assertTrue((self.root / 'cache' / 'packages').is_dir())


class DumpWiringTests(DumpTestBase):
    def test_real_services_register_read_only_dump_job(self):
        from brax_snwriter.app import settings
        from brax_snwriter.app.services_factory import build_real
        services = build_real(EventBus(), self.root)
        self.assertIsInstance(services.dump, DumpService)
        self.assertFalse(services.registry['records.dump'][1])
        values = settings.load(self.root)
        values['spflash'] = str(self.tool_path.parent)
        settings.save(self.root, values)
        self.assertEqual(services.dump.tool(), str(self.tool_path))


class ImageJobTests(DumpTestBase):
    """The device image backup: the same readback of every partition except user data, into images/."""
    EXTRA = {'boot_a': 8192, 'super': 16384, 'userdata': 4096, 'pgpt': 4096, 'preloader': 4096, 'otp': 4096,
             'flashinfo': 4096, 'sgpt': 4096}

    def setUp(self):
        super().setUp()
        self.package = make_package(self.package.parent / 'full', sizes={**SIZES, **self.EXTRA})
        self.image_sizes = {**SIZES, 'boot_a': 8192, 'super': 16384}

    def test_inspect_lists_the_image_without_user_data_and_reserved_regions(self):
        info = self.service.inspect_package(str(self.package))
        self.assertEqual(info['image_partitions'], self.image_sizes)
        self.assertEqual(info['partitions'], SIZES)
        builtin = self.service.inspect_package()['image_partitions']
        self.assertFalse(set(builtin) & set(spflash_dump.IMAGE_EXCLUDED))
        self.assertTrue({'super', 'boot_a', 'boot_b', 'nvram', 'md1img_a'} <= set(builtin))
        self.assertGreater(sum(builtin.values()), 10 * 2**30)

    def test_image_job_saves_into_images_and_is_listed(self):
        tool = self.fake_tool(sizes=self.image_sizes)
        ctx = FakeCtx()
        result = self.service.run(ctx, iode_device(), str(self.package), mode=dump_module.IMAGE)
        folder = Path(result['path'])
        self.assertEqual(folder.parent, self.root / 'images')
        self.assertEqual({n: p['size'] for n, p in result['partitions'].items()}, self.image_sizes)
        self.assertFalse((folder / 'userdata.img').exists())
        self.assertEqual(tool.kwargs['total_timeout'], dump_module.IMAGE_READ_TIMEOUT)
        self.assertEqual(tool.kwargs['allowed'], tuple(self.image_sizes))
        self.assertIn('Device image backup saved', self.logged(ctx))
        self.assertFalse((self.root / 'dumps').exists())
        rows = RecordsService(self.root).list()
        self.assertEqual([(r['kind'], r['id'], r['verified'], r['serial']) for r in rows],
                         [('image', folder.name, True, SERIAL)])
        self.assertEqual(rows[0]['values']['Partitions'], str(len(self.image_sizes)))

    def test_image_job_is_registered_read_only(self):
        kinds = dump_module.job_kinds(self.service, mock.Mock())
        self.assertEqual({k: v[1] for k, v in kinds.items()},
                         {'records.dump': False, 'records.image': False, 'rescue.read': False})

    def test_not_enough_disk_space_refuses_before_the_restart(self):
        self.fake_tool(sizes=self.image_sizes)
        usage = mock.Mock(free=1024)
        with mock.patch.object(dump_module.shutil, 'disk_usage', return_value=usage):
            with self.assertRaisesRegex(ValueError, 'Not enough free disk space for the device image'):
                self.service.run(FakeCtx(), iode_device(), str(self.package), mode=dump_module.IMAGE)
        self.assertFalse(self.adb.reboots())
        self.assertFalse(list((self.root / 'images').glob('*')))


class DumpJobTests(DumpTestBase):
    def test_run_without_a_package_reads_with_the_built_in_files(self):
        self.fake_tool()
        # The real files, with small partition sizes so the fake tool need not write 230 MiB.
        builtin = dict(spflash_dump.builtin_package(), partitions=dict(SIZES))
        ctx = FakeCtx()
        with mock.patch.object(spflash_dump, 'builtin_package', return_value=builtin):
            result = self.service.run(ctx, iode_device())
        self.assertIs(result['package_verified'], True)
        manifest = json.loads((Path(result['path']) / 'manifest.json').read_bytes())
        self.assertEqual(manifest['package'], {'path': None, 'name': spflash_dump.BUILTIN_NAME, 'builtin': True,
                                               'sha256_verified': True})
        config = (Path(result['path']) / 'spflash-config.xml').read_text()
        self.assertIn(str(spflash_dump.BUILTIN_DIR / 'download_agent' / 'flash.xml'), config)
        self.assertNotIn('not verified', self.logged(ctx))

    def test_dump_job_happy(self):
        tool = self.fake_tool()
        bus = EventBus()
        runner = JobRunner(bus, self.root)
        monitor = mock.Mock()
        monitor.selected.return_value = DeviceSnapshot(**{k: iode_device().get(k) for k in
                                                          DeviceSnapshot.__dataclass_fields__})
        monitor.devices.return_value = [iode_device(), ut_device()]  # other phones may stay on iodéOS
        kinds = dump_module.job_kinds(self.service, monitor)
        fn, mutating = kinds['records.dump']
        self.assertFalse(mutating)
        with mock.patch.object(JobRunner, '_write_marker') as marker:
            runner.start('records.dump', lambda ctx: fn(ctx, {'package': str(self.package)}), mutating=mutating)
            for _ in range(300):
                if runner.current()['state'] != 'running':
                    break
                time.sleep(0.01)
        job = runner.current()
        self.assertEqual(job['state'], 'done', job['error'])
        marker.assert_not_called()
        self.assertFalse((self.root / 'recovery-required.json').exists())
        monitor.pause.assert_called_once()
        monitor.resume.assert_called_once()

        result = job['result']
        self.assertEqual(set(result), {'record_id', 'path', 'partitions', 'macs', 'package_verified',
                                       'normal_confirmed', 'identity_check'})
        self.assertEqual(result['identity_check'], 'bt_mac_matched')
        self.assertTrue(job['restart_requested'])
        self.assertEqual((result['macs'], result['package_verified'], result['normal_confirmed']),
                         (MACS, False, True))
        folder = Path(result['path'])
        self.assertEqual(folder.parent, self.root / 'dumps')
        self.assertEqual(folder.stat().st_mode & 0o777, 0o700)
        payload = (folder / 'manifest.json').read_bytes()
        self.assertEqual((folder / 'manifest.sha256').read_text(), hashlib.sha256(payload).hexdigest())
        manifest = json.loads(payload)
        self.assertEqual((manifest['serial'], manifest['profile'], manifest['macs']), (SERIAL, 'iodeos', MACS))
        self.assertEqual(manifest['identity_check'], 'bt_mac_matched')
        self.assertEqual(manifest['package']['sha256_verified'], False)
        self.assertEqual(manifest['tool'], str(self.tool_path))
        for name, size in SIZES.items():
            data = (folder / f'{name}.img').read_bytes()
            self.assertEqual(manifest['partitions'][name], {'size': size, 'sha256': hashlib.sha256(data).hexdigest()})
        self.assertEqual(result['partitions'], manifest['partitions'])
        self.assertTrue({'started', 'finished', 'fingerprint'} <= set(manifest))
        self.decode.assert_called_once_with(str(folder / 'nvdata.img'))

        self.assertEqual(tool.events, ['started', 'rebooted'])
        self.assertIn(['/opt/adb', '-s', SERIAL, 'reboot'], self.adb.calls)
        self.assertLess(self.adb.calls.index(['/opt/adb', '-s', SERIAL, 'reboot']),
                        self.adb.calls.index(['/opt/adb', '-s', SERIAL, 'shell', 'getprop', 'sys.boot_completed']))
        log = (folder / 'spflash.log').read_text()
        self.assertIn('connect brom successed.', log)
        steps = [e['step'] for e in bus.history() if e['type'] == 'job' and e['step']]
        self.assertEqual(list(dict.fromkeys(steps)), list(DUMP_STEPS))
        activity = ' | '.join(e['msg'] for e in bus.history() if e['type'] == 'activity')
        self.assertNotIn('readback to PC', activity)  # tool output goes to spflash.log only
        self.assertNotIn('D8:3E:EF:00:00:B3', activity)
        self.assertIn('…:B3', activity)
        self.assertTrue(any('not verified' in e['msg'] and e['level'] == 'warn'
                            for e in bus.history() if e['type'] == 'activity'))
        listed = RecordsService(self.root).list()
        self.assertEqual([(r['kind'], r['verified'], r['id']) for r in listed], [('dump', True, folder.name)])

    def test_progress_is_weighted_and_monotonic(self):
        self.fake_tool()
        ctx = FakeCtx()
        self.service.run(ctx, iode_device(), str(self.package))
        done = [d for d, total in ctx.progress_calls]
        self.assertEqual(done, sorted(done))
        self.assertEqual(done[-1], 100)
        self.assertLess(len(done), 30)

    def test_dump_job_refuses_missing_partition_before_reboot(self):
        package = make_package(self.package.parent / 'other',
                               {k: v for k, v in SIZES.items() if k != 'persist'})
        tool = self.fake_tool()
        ctx = FakeCtx()
        with self.assertRaisesRegex(ValueError, 'lacks factory partitions: persist'):
            self.service.run(ctx, iode_device(), str(package), connected=[iode_device()])
        self.assertFalse(tool.called)
        self.assertEqual(self.adb.calls, [])
        self.assertEqual(ctx.steps, [DUMP_STEPS[0]])
        self.assertFalse((self.root / 'dumps').exists())

    def test_dump_refuses_without_tool(self):
        service = DumpService(self.root, adb_path=lambda: '/opt/adb', spflash_path=lambda: None, runner=self.adb)
        with self.assertRaisesRegex(ValueError, 'SP Flash Tool not found'):
            service.run(FakeCtx(), iode_device(), str(self.package))
        self.assertEqual(self.adb.calls, [])

    def test_os_hint_mismatch_warns(self):
        self.fake_tool(wait_reboot=False)
        package = make_package(self.package.parent / 'ut', name='ubuntu-touch-brax3-spflash')
        ctx = FakeCtx()
        self.service.run(ctx, iode_device(), str(package))
        self.assertTrue(any(e['level'] == 'warn' and 'ubuntu-touch' in e['msg'] for e in ctx.logs))

    def test_dump_job_without_adb_sets_awaiting_restart(self):
        tool = self.fake_tool(wait_reboot=False)
        ctx = FakeCtx()
        result = self.service.run(ctx, ut_device(), str(self.package), connected=[ut_device()])
        self.assertEqual(ctx.restart_flags, [True, False])
        # The prompt counts down to the end of the tool's connect timeout, which the job sets.
        self.assertEqual(tool.kwargs['connect_timeout'], dump_module.CONNECT_TIMEOUT)
        self.assertAlmostEqual(ctx.restart_deadlines[0], time.time() + dump_module.CONNECT_TIMEOUT, delta=5)
        self.assertIsNone(ctx.restart_deadlines[1])
        self.assertTrue(ctx.requested)
        self.assertEqual(result['identity_check'], 'single_phone')
        self.assertIn('Restart the phone now: hold Power until it turns off, then it starts again.', self.logged(ctx))
        # Only the automatic-restart check ran: the phone is not listed by ADB, so it is restarted by hand.
        self.assertEqual(self.adb.calls, [['/opt/adb', 'devices']])
        self.assertIsNone(result['normal_confirmed'])
        self.assertEqual(tool.events, ['started'])
        self.assertEqual(ctx.steps, list(DUMP_STEPS))

    def test_dump_cancel_raises_jobcancelled_with_hint(self):
        ctx = FakeCtx()

        def cancel():
            self.assertTrue(self.adb.rebooted.wait(2))
            ctx.cancelled = True
        self.fake_tool(cancel_after_start=cancel)
        with self.assertRaises(JobCancelled):
            self.service.run(ctx, iode_device(), str(self.package))
        self.assertIn(POWER_HINT, self.logged(ctx))
        self.assertFalse(any(p.name == 'manifest.json' for p in (self.root / 'dumps').rglob('*')))

    def test_cancel_before_reboot_does_not_reboot(self):
        ctx = FakeCtx()
        self.service = DumpService(self.root, adb_path=lambda: '/opt/adb', spflash_path=lambda: str(self.tool_path),
                                   runner=self.adb, reboot_delay=0.3, boot_timeout=1, boot_poll=0)

        def cancel():
            ctx.cancelled = True
        self.fake_tool(cancel_after_start=cancel)
        with self.assertRaises(JobCancelled):
            self.service.run(ctx, iode_device(), str(self.package))
        time.sleep(0.4)
        self.assertEqual(self.adb.reboots(), [])
        self.assertFalse(ctx.requested)

    def test_late_adb_reboot_failure_during_readback_asks_nothing(self):
        self.adb.reboot_code = 1
        self.adb.release = threading.Event()
        self.fake_tool(wait_reboot=False)
        tool = dump_module.spflash_dump.run_dump.side_effect
        # The tool waits until adb reboot has started, reads, and only then lets adb fail.
        original = tool.__call__

        def run(*args, **kwargs):
            on_started = kwargs['on_started']

            def started():
                on_started()
                self.assertTrue(self.adb.entered.wait(2))
            kwargs['on_started'] = started
            return original(*args, **kwargs)
        tool.after_first_progress = self.adb.release.set
        dump_module.spflash_dump.run_dump.side_effect = run
        ctx = FakeCtx()
        result = self.service.run(ctx, iode_device(), str(self.package))
        self.assertTrue(self.adb.rebooted.is_set())
        self.assertNotIn(True, ctx.restart_flags)
        self.assertNotIn('adb reboot failed', self.logged(ctx))
        self.assertNotIn(POWER_HINT, ' | '.join(e['msg'] for e in ctx.logs if 'did not report' not in e['msg']))
        self.assertTrue(result['normal_confirmed'])

    # --- the Power prompt follows the real restart state ----------------------------------------

    def test_connect_marks_the_read_started_and_clears_awaiting_restart(self):
        ctx = FakeCtx()
        seen = {}

        def connected():
            seen.update(flags=list(ctx.restart_flags), steps=list(ctx.steps))
        self.fake_tool(wait_reboot=False, after_connect=connected)
        self.service.run(ctx, ut_device(), str(self.package), connected=[ut_device()])
        # Cleared at the connect line, before any progress line.
        self.assertEqual(seen['flags'], [True, False])
        self.assertEqual(seen['steps'][-1], DUMP_STEPS[2])
        self.assertEqual(ctx.restart_flags, [True, False])

    def test_late_adb_reboot_failure_after_connect_asks_nothing(self):
        self.adb.reboot_code = 1
        self.adb.release = threading.Event()
        ctx = FakeCtx()
        # The tool connects while adb reboot is still running; adb fails only after the connect.
        self.fake_tool(wait_reboot=False, before_connect=lambda: self.assertTrue(self.adb.entered.wait(2)),
                       after_connect=lambda: (self.adb.release.set(), self.adb.rebooted.wait(2), time.sleep(0.05)))
        result = self.service.run(ctx, iode_device(), str(self.package))
        self.assertTrue(self.adb.rebooted.is_set())
        self.assertNotIn(True, ctx.restart_flags)
        self.assertNotIn('adb reboot failed', self.logged(ctx))
        self.assertTrue(ctx.requested)  # adb reboot was sent
        self.assertTrue(result['normal_confirmed'])

    def test_restart_requested_is_set_when_adb_reboot_is_sent(self):
        self.fake_tool()
        ctx = FakeCtx()
        self.service.run(ctx, iode_device(), str(self.package))
        self.assertTrue(ctx.requested)

    def test_reboot_delay_leaves_room_for_slow_pcs(self):
        self.assertEqual(dump_module.REBOOT_DELAY, 10)

    def test_cancel_while_waiting_for_normal_start_says_it_stopped_waiting(self):
        self.adb.boot_completed = ''
        self.fake_tool()
        ctx = FakeCtx()
        original = self.service._wait_normal

        def cancelled_wait(*args):
            ctx.cancelled = True
            return original(*args)
        self.service._wait_normal = cancelled_wait
        result = self.service.run(ctx, iode_device(), str(self.package))
        self.assertFalse(result['normal_confirmed'])
        self.assertIn('Stopped waiting for the phone to start', self.logged(ctx))
        self.assertNotIn('did not report a finished start', self.logged(ctx))

    # --- the dump belongs to the selected phone ------------------------------------------------

    def test_manual_restart_phone_refuses_with_other_phones_connected(self):
        tool = self.fake_tool(wait_reboot=False)
        ctx = FakeCtx()
        other = iode_device(serial='BX3OTHERPHONE002')
        with self.assertRaises(ValueError) as caught:
            self.service.run(ctx, ut_device(), str(self.package), connected=[ut_device(), other])
        self.assertEqual(str(caught.exception), dump_module.ONLY_THIS_PHONE)
        self.assertEqual(str(caught.exception), 'Unplug every other phone before this backup: SP Flash reads '
                                                'the first phone that enters download mode.')
        self.assertFalse(tool.called)
        self.assertEqual(ctx.restart_flags, [])
        self.assertFalse(ctx.requested)
        self.assertFalse((self.root / 'dumps').exists())
        with self.assertRaises(ValueError):  # an unknown phone list is refused as well
            self.service.run(FakeCtx(), ut_device(), str(self.package))

    def test_adb_phone_may_share_the_pc_with_other_phones(self):
        self.fake_tool()
        other = iode_device(serial='BX3OTHERPHONE002')
        result = self.service.run(FakeCtx(), iode_device(), str(self.package), connected=[iode_device(), other])
        self.assertEqual(result['identity_check'], 'bt_mac_matched')

    def test_bt_mac_is_read_before_the_reboot(self):
        self.fake_tool()
        self.service.run(FakeCtx(), iode_device(), str(self.package))
        bt = ['/opt/adb', '-s', SERIAL, 'shell', 'settings', 'get', 'secure', 'bluetooth_address']
        self.assertLess(self.adb.calls.index(bt), self.adb.calls.index(['/opt/adb', '-s', SERIAL, 'reboot']))

    def test_bt_mac_mismatch_fails_before_the_manifest(self):
        self.adb.bt_mac = 'D8:3E:EF:00:00:99'
        self.fake_tool()
        bus = EventBus()
        runner = JobRunner(bus, self.root)
        runner.start('records.dump', lambda ctx: self.service.run(ctx, iode_device(), str(self.package)),
                     mutating=False)
        for _ in range(300):
            if runner.current()['state'] != 'running':
                break
            time.sleep(0.01)
        job = runner.current()
        self.assertEqual(job['state'], 'failed')
        self.assertEqual(job['error'], 'The dump does not match the selected phone (Bluetooth MAC differs). '
                                       'Nothing was saved as a verified backup.')
        folder = Path(job['record_dir'])
        self.assertEqual(folder.parent, self.root / 'dumps')
        self.assertFalse((folder / 'manifest.json').exists())
        self.assertFalse((folder / 'manifest.sha256').exists())
        self.assertIn('Bluetooth MAC differs', (folder / 'FAILED.txt').read_text())
        self.assertEqual(RecordsService(self.root).list(), [])
        activity = ' | '.join(e['msg'] for e in bus.history() if e['type'] == 'activity')
        self.assertNotIn('D8:3E:EF:00:00:99', activity)
        self.assertNotIn('D8:3E:EF:00:00:B3', activity)

    def test_bt_mac_unavailable_on_the_phone_warns_and_records_it(self):
        for code, value in ((1, ''), (0, 'null')):
            with self.subTest(code=code, value=value):
                self.adb.bt_code, self.adb.bt_mac = code, value
                self.fake_tool()
                ctx = FakeCtx()
                result = self.service.run(ctx, iode_device(), str(self.package))
                self.assertEqual(result['identity_check'], 'unavailable')
                manifest = json.loads((Path(result['path']) / 'manifest.json').read_text())
                self.assertEqual(manifest['identity_check'], 'unavailable')
                self.assertTrue(any(e['level'] == 'warn' and 'could not be matched' in e['msg'] for e in ctx.logs))

    def test_bt_mac_unavailable_in_the_dump_warns_and_records_it(self):
        self.fake_tool()
        self.decode.side_effect = ValueError('not an ext4 image')
        ctx = FakeCtx()
        result = self.service.run(ctx, iode_device(), str(self.package))
        self.assertEqual(result['identity_check'], 'unavailable')
        self.assertTrue(any(e['level'] == 'warn' and 'could not be matched' in e['msg'] for e in ctx.logs))

    # --- failed dumps --------------------------------------------------------------------------

    def test_failed_dump_leaves_a_failed_marker_and_names_its_folder(self):
        self.fake_tool(error='SP Flash Tool stopped with exit code 3.')
        ctx = FakeCtx()
        with self.assertRaises(spflash_dump.DumpError) as caught:
            self.service.run(ctx, iode_device(), str(self.package))
        folder = ctx.record_dir
        self.assertEqual(folder.parent, self.root / 'dumps')
        marker = folder / 'FAILED.txt'
        self.assertIn(str(caught.exception), marker.read_text())
        if os.name != 'nt':
            self.assertEqual(marker.stat().st_mode & 0o777, 0o600)
        self.assertFalse((folder / 'manifest.json').exists())
        self.assertEqual(RecordsService(self.root).list(), [])

    def test_cancelled_dump_leaves_a_failed_marker(self):
        ctx = FakeCtx()

        def cancel():
            ctx.cancelled = True
        self.fake_tool(cancel_after_start=cancel)
        with self.assertRaises(JobCancelled):
            self.service.run(ctx, iode_device(), str(self.package))
        self.assertIn('cancelled', (ctx.record_dir / 'FAILED.txt').read_text())

    def test_progress_writes_no_activity_lines(self):
        self.fake_tool()
        bus = EventBus()
        runner = JobRunner(bus, self.root)
        runner.start('records.dump', lambda ctx: self.service.run(ctx, iode_device(), str(self.package)),
                     mutating=False)
        for _ in range(300):
            if runner.current()['state'] != 'running':
                break
            time.sleep(0.01)
        self.assertEqual(runner.current()['state'], 'done', runner.current()['error'])
        activity = [e['msg'] for e in bus.history() if e['type'] == 'activity']
        self.assertFalse([m for m in activity if m.endswith('/100')])
        self.assertEqual(len([m for m in activity if re.fullmatch(r'Read \w+ \(\d of 7\)', m)]), 7)
        jobs = [e for e in bus.history() if e['type'] == 'job']
        self.assertTrue(any((e['done'], e['total']) == (100, 100) for e in jobs))

    @unittest.skipIf(os.name == 'nt', 'POSIX modes')
    def test_record_folder_is_owner_only(self):
        self.fake_tool()
        result = self.service.run(FakeCtx(), iode_device(), str(self.package))
        folder = Path(result['path'])
        paths = [folder, *folder.rglob('*')]
        self.assertIn(folder / 'spflash.log', paths)
        self.assertIn(folder / 'spflash-config.xml', paths)
        self.assertIn(folder / 'manifest.json', paths)
        self.assertIn(folder / 'spflash-logs' / 'SPFlash.log', paths)
        for path in paths:
            self.assertEqual(path.stat().st_mode & 0o777, 0o700 if path.is_dir() else 0o600, path)

    def test_start_failure_before_restart_has_no_power_hint(self):
        self.fake_tool(start_error='SP Flash Tool could not start: no such file')
        with self.assertRaises(spflash_dump.DumpError) as caught:
            self.service.run(FakeCtx(), iode_device(), str(self.package))
        self.assertNotIn(POWER_HINT, str(caught.exception))
        self.assertEqual(self.adb.reboots(), [])

    def test_tool_error_gets_power_hint(self):
        self.fake_tool(error='SP Flash Tool stopped with exit code 3.')
        with self.assertRaises(spflash_dump.DumpError) as caught:
            self.service.run(FakeCtx(), iode_device(), str(self.package))
        self.assertIn('exit code 3', str(caught.exception))
        self.assertTrue(str(caught.exception).endswith(POWER_HINT))

    def test_failed_adb_reboot_asks_for_manual_restart(self):
        self.adb.reboot_code = 1
        self.fake_tool()
        ctx = FakeCtx()
        self.service.run(ctx, iode_device(), str(self.package))
        self.assertEqual(ctx.restart_flags, [True, False])
        self.assertIn('adb reboot failed', self.logged(ctx))

    def test_dump_job_size_mismatch_fails_not_listed_verified(self):
        self.fake_tool(sizes=dict(SIZES, nvram=SIZES['nvram'] - 1))
        with self.assertRaisesRegex(spflash_dump.DumpError, 'nvram'):
            self.service.run(FakeCtx(), iode_device(), str(self.package))
        self.assertEqual(RecordsService(self.root).list(), [])

    def test_mac_decode_failure_is_a_warning(self):
        self.fake_tool()
        self.decode.side_effect = ValueError('not an ext4 image')
        ctx = FakeCtx()
        result = self.service.run(ctx, iode_device(), str(self.package))
        self.assertIsNone(result['macs'])
        self.assertTrue(any(e['level'] == 'warn' and 'MAC' in e['msg'] for e in ctx.logs))
        manifest = json.loads((Path(result['path']) / 'manifest.json').read_text())
        self.assertIsNone(manifest['macs'])

    def test_phone_not_back_in_time(self):
        self.adb.boot_completed = ''
        self.fake_tool()
        self.service._boot_timeout = 0.05
        ctx = FakeCtx()
        result = self.service.run(ctx, iode_device(), str(self.package))
        self.assertFalse(result['normal_confirmed'])
        self.assertIn(POWER_HINT, self.logged(ctx))


class RescueReadTests(DumpTestBase):
    """The read-only readback of a phone that does not start: no phone, no ADB, restarted by hand."""

    def rescue(self, ctx=None, connected=()):
        builtin = dict(spflash_dump.builtin_package(), partitions=dict(SIZES))
        with mock.patch.object(spflash_dump, 'builtin_package', return_value=builtin):
            return self.service.run_rescue(ctx or FakeCtx(), connected=list(connected))

    def test_reads_by_hand_and_saves_a_verified_backup_under_a_name_from_the_mac(self):
        tool, ctx = self.fake_tool(wait_reboot=False), FakeCtx()
        result = self.rescue(ctx)
        self.assertEqual(ctx.steps, list(dump_module.RESCUE_STEPS))
        self.assertEqual(ctx.restart_flags, [True, False])
        self.assertEqual(self.adb.calls, [])                       # nothing is asked over ADB
        self.assertEqual(tool.events, ['started'])
        self.assertEqual((result['serial'], result['known_phone']), ('RESCUE-D83EEF0000B3', False))
        manifest = json.loads((Path(result['path']) / 'manifest.json').read_bytes())
        self.assertEqual((manifest['serial'], manifest['profile'], manifest['rescue']), (result['serial'], 'unknown',
                                                                                         {'known_phone': False}))
        row = next(r for r in RecordsService(self.root).list() if r['id'] == result['record_id'])
        self.assertEqual((row['kind'], row['serial'], row['verified']), ('dump', result['serial'], True))
        self.assertIn('Nothing was written', self.logged(ctx))

    def test_a_phone_backed_up_before_is_recognised_by_its_bluetooth_mac(self):
        self.fake_tool()
        earlier = self.service.run(FakeCtx(), iode_device(), str(self.package))
        self.assertEqual(earlier['identity_check'], 'bt_mac_matched')
        self.adb.rebooted.clear()
        self.fake_tool(wait_reboot=False)
        result = self.rescue()
        self.assertEqual((result['serial'], result['known_phone']), (SERIAL, True))
        self.decode.return_value = {'wifi_mac': MACS['wifi_mac'], 'bt_mac': 'D8:3E:EF:00:00:01'}
        self.assertFalse(self.rescue()['known_phone'])          # another phone

    def test_unreadable_macs_still_save_the_backup_under_a_name(self):
        self.fake_tool(wait_reboot=False)
        self.decode.side_effect = ValueError('no MAC record')
        result = self.rescue()
        self.assertIsNone(result['macs'])
        self.assertRegex(result['serial'], r'^RESCUE-[0-9A-Z]{6,12}$')

    def test_refusals_come_before_the_tool_starts(self):
        tool = self.fake_tool(wait_reboot=False)
        with self.assertRaisesRegex(ValueError, 'Unplug every other phone'):
            self.rescue(connected=[iode_device(), ut_device()])
        self.service = DumpService(self.root, adb_path=lambda: None, spflash_path=lambda: None, runner=self.adb)
        with self.assertRaisesRegex(ValueError, 'SP Flash Tool not found'):
            self.rescue()
        self.assertFalse(tool.called)
        self.assertEqual(RecordsService(self.root).list(), [])


def wait_for(condition, seconds=2.0):
    deadline = time.monotonic() + seconds
    while not condition() and time.monotonic() < deadline:
        time.sleep(0.005)
    return condition()


class UbuntuTouchAutoRestartTests(DumpTestBase):
    """An Ubuntu Touch phone with ADB on: restarted through its session, the manual prompt as fallback.

    SP Flash Tool starts before the unlock wait, so a Power restart during that wait is caught too.
    """

    def setUp(self):
        super().setUp()
        confirm = mock.patch.object(restart, 'CONFIRM_TIMEOUT', 0.05)
        confirm.start()
        self.addCleanup(confirm.stop)

    def service_for(self, phone, reboot_delay=0.01):
        service = DumpService(self.root, adb_path=lambda: '/opt/adb', spflash_path=lambda: str(self.tool_path),
                              runner=phone, reboot_delay=reboot_delay, boot_timeout=1, boot_poll=0,
                              restarter=AutoRestart(phone, poll=0.01, confirm_poll=0.005))
        return service, FakeCtx()

    def run_ut(self, service, ctx):
        return service.run(ctx, ut_device(), str(self.package), connected=[ut_device()])

    def test_unlocked_phone_restarts_by_itself_after_the_tool_started(self):
        events = []
        phone = FakePhone(locks=(False,), serial=SERIAL, events=events)
        service, ctx = self.service_for(phone)
        tool = self.fake_tool(wait_reboot=False,
                              before_connect=lambda: self.assertTrue(wait_for(lambda: phone.rebooted)))
        result = self.run_ut(service, ctx)
        self.assertTrue(phone.rebooted)
        self.assertEqual(tool.events, ['started'])
        self.assertEqual(ctx.restart_flags, [])  # no manual prompt
        self.assertTrue(ctx.requested)
        self.assertIn('Restarting the phone', self.logged(ctx))
        self.assertNotIn('hold Power until', self.logged(ctx))
        self.assertEqual(result['identity_check'], 'single_phone')
        self.assertEqual(ctx.steps, list(DUMP_STEPS))
        for call in phone.calls:  # every phone-facing call names the selected serial
            self.assertTrue(call[1:] == ['devices'] or call[1:3] == ['-s', SERIAL], call)
        self.assertEqual(events, ['IsLocked', 'Reboot'])

    def test_tool_starts_before_the_unlock_wait(self):
        phone = FakePhone(locks=(True, True, False), serial=SERIAL)
        service, ctx = self.service_for(phone)
        tool = self.fake_tool(wait_reboot=False,
                              before_connect=lambda: self.assertTrue(wait_for(lambda: phone.rebooted)))
        record = ctx.awaiting_unlock

        def unlock(waiting, deadline=None):
            if waiting:
                self.assertTrue(tool.called, 'the unlock prompt came before SP Flash Tool started')
            record(waiting, deadline)
        ctx.awaiting_unlock = unlock
        self.run_ut(service, ctx)
        self.assertEqual(ctx.unlock_flags, [True, False])
        self.assertAlmostEqual(ctx.unlock_deadlines[0], time.time() + dump_module.CONNECT_TIMEOUT, delta=5)
        self.assertIn("Unlock the phone's screen and it restarts by itself, or hold Power to restart it now.",
                      self.logged(ctx))
        self.assertEqual(ctx.restart_flags, [])

    def test_power_restart_during_the_unlock_wait_is_caught(self):
        phone = FakePhone(locks=(True,), serial=SERIAL)
        service, ctx = self.service_for(phone)
        # The tool connects while the job still waits for the unlock: the user held Power.
        self.fake_tool(wait_reboot=False,
                       before_connect=lambda: self.assertTrue(wait_for(lambda: True in ctx.unlock_flags)))
        result = self.run_ut(service, ctx)
        self.assertEqual(len(result['partitions']), len(SIZES))
        self.assertTrue(wait_for(lambda: ctx.unlock_flags[-1] is False))
        self.assertNotIn('Reboot', phone.shell_methods())
        self.assertEqual(ctx.restart_flags, [])  # no manual prompt once the phone was caught
        self.assertFalse(ctx.requested)

    def test_phone_that_stays_gets_the_manual_prompt(self):
        phone = FakePhone(locks=(False,), reboot_works=False, serial=SERIAL)
        service, ctx = self.service_for(phone)
        self.fake_tool(wait_reboot=False,
                       before_connect=lambda: self.assertTrue(wait_for(lambda: True in ctx.restart_flags)))
        self.run_ut(service, ctx)
        self.assertEqual(ctx.restart_flags, [True, False])
        self.assertAlmostEqual(ctx.restart_deadlines[0], time.time() + dump_module.CONNECT_TIMEOUT, delta=5)
        text = self.logged(ctx)
        self.assertLess(text.index('The phone did not restart by itself'), text.index(dump_module.MANUAL_RESTART))

    def test_unlock_timeout_switches_to_the_manual_prompt(self):
        phone = FakePhone(locks=(True,), serial=SERIAL)
        service, ctx = self.service_for(phone)
        self.fake_tool(wait_reboot=False,
                       before_connect=lambda: self.assertTrue(wait_for(lambda: True in ctx.restart_flags)))
        with mock.patch.object(restart, 'UNLOCK_TIMEOUT', 0.05):
            self.run_ut(service, ctx)
        self.assertNotIn('Reboot', phone.shell_methods())
        self.assertEqual(ctx.unlock_flags, [True, False])
        self.assertEqual(ctx.restart_flags, [True, False])
        self.assertEqual(ctx.restart_deadlines[0], ctx.unlock_deadlines[0])  # the same tool window
        self.assertIn(dump_module.MANUAL_RESTART, self.logged(ctx))

    def test_cancel_during_the_unlock_wait_restarts_nothing(self):
        phone = FakePhone(locks=(True,), serial=SERIAL)
        service, ctx = self.service_for(phone)

        def cancel():
            self.assertTrue(wait_for(lambda: True in ctx.unlock_flags))
            ctx.cancelled = True
        self.fake_tool(cancel_after_start=cancel)
        with self.assertRaises(JobCancelled):
            self.run_ut(service, ctx)
        self.assertNotIn('Reboot', phone.shell_methods())
        self.assertEqual(ctx.restart_flags, [])
        self.assertFalse(ctx.requested)
        self.assertEqual(ctx.unlock_flags, [True, False])
        self.assertNotIn(POWER_HINT, self.logged(ctx))

    def test_cancel_after_the_tool_started_restarts_nothing(self):
        phone = FakePhone(locks=(False,), serial=SERIAL)
        service, ctx = self.service_for(phone, reboot_delay=0.1)

        def cancel():
            ctx.cancelled = True
        self.fake_tool(cancel_after_start=cancel)
        with self.assertRaises(JobCancelled):
            self.run_ut(service, ctx)
        time.sleep(0.15)
        self.assertNotIn('Reboot', phone.shell_methods())
        self.assertFalse(ctx.requested)
        self.assertEqual(ctx.restart_flags, [])
        self.assertNotIn(POWER_HINT, self.logged(ctx))

    def test_no_restart_or_prompt_once_the_read_started(self):
        # The phone reached download mode before the restart delay ran out (it was restarted another way).
        phone = FakePhone(locks=(False,), serial=SERIAL)
        service, ctx = self.service_for(phone, reboot_delay=0.05)
        self.fake_tool(wait_reboot=False, after_connect=lambda: time.sleep(0.1))
        self.run_ut(service, ctx)
        time.sleep(0.05)
        self.assertNotIn('Reboot', phone.shell_methods())
        self.assertEqual(ctx.restart_flags, [])
        self.assertFalse(ctx.requested)

    def test_single_phone_rule_still_comes_first(self):
        phone = FakePhone(locks=(False,), serial=SERIAL)
        service, ctx = self.service_for(phone)
        tool = self.fake_tool(wait_reboot=False)
        with self.assertRaises(ValueError):
            service.run(ctx, ut_device(), str(self.package),
                        connected=[ut_device(), iode_device(serial='BX3OTHERPHONE002')])
        self.assertFalse(tool.called)
        self.assertEqual(phone.calls, [])

if __name__ == '__main__':
    unittest.main()
