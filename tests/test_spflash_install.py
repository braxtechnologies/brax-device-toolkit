import hashlib
import subprocess
import sys
import tempfile
import textwrap
import unittest
from unittest import mock
import zipfile
from pathlib import Path
from xml.etree import ElementTree

from brax_snwriter import spflash_dump, spflash_install
from brax_snwriter.spflash_dump import FACTORY_PARTITIONS
from brax_snwriter.spflash_install import InstallCancelled, InstallError

FLASH_XML = ('<?xml version="1.0" encoding="UTF-8" ?>\n<flash-mode><dagent>DA_BR.bin</dagent>'
             '<scatter>../MT6835_Android_scatter.xml</scatter></flash-mode>\n')
# (partition, image file or None, is_download)
PARTS = (('preloader', 'preloader_brax3.bin', True), ('pgpt', None, False), ('proinfo', None, False),
         ('nvram', None, False), ('nvcfg', None, False), ('nvdata', None, False), ('protect1', None, False),
         ('protect2', None, False), ('persist', None, False), ('boot_a', 'boot.img', True), ('boot_b', None, False),
         ('super', 'super.img', True), ('userdata', 'userdata.img', True))
NAME = 'iode-7.10-20261127-brax3-spflash'


def scatter_xml(parts=PARTS, platform='MT6835', storage='EMMC'):
    body = ''.join(
        f'<partition_index name="SYS{n}"><partition_name>{name}</partition_name>'
        f'<file_name>{file or "NONE"}</file_name><is_download>{"true" if download else "false"}</is_download>'
        f'<partition_size>0x100000</partition_size><region>EMMC_USER</region>'
        f'<operation_type>{(part[3:] or (None,))[0] or ("PROTECTED" if part[0] in FACTORY_PARTITIONS else "UPDATE")}</operation_type>'
        f'</partition_index>'
        for n, part in enumerate(parts) for name, file, download in (part[:3],))
    return (f'<?xml version="1.0" encoding="utf-8"?>\n<root><general><config_version><platform>{platform}</platform>'
            f'<project>brax3</project></config_version></general><storage_type name="{storage}">{body}</storage_type></root>\n')


def make_package(folder, parts=PARTS, name=NAME, **scatter):
    """An extracted package folder: flash.xml, scatter and a small image per downloaded partition."""
    package = Path(folder) / name
    (package / 'download_agent').mkdir(parents=True)
    (package / 'download_agent' / 'flash.xml').write_text(FLASH_XML)
    (package / 'MT6835_Android_scatter.xml').write_text(scatter_xml(parts, **scatter))
    for n, part in enumerate(parts):
        file, download = part[1], part[2]
        if file and download:
            (package / file).write_bytes(bytes([n + 1]) * 1024 * (n + 1))
    return package


def make_zip(folder, parts=PARTS, name=NAME, sidecar=True, **scatter):
    """The package as a zip (with its .sha256 next to it); returns the zip path."""
    package = make_package(Path(folder) / 'src', parts, name, **scatter)
    target = Path(folder) / f'{name}.zip'
    with zipfile.ZipFile(target, 'w') as z:
        for path in sorted(package.rglob('*')):
            if path.is_file():
                z.write(path, f'{name}/{path.relative_to(package)}')
    if sidecar:
        Path(str(target) + '.sha256').write_text(f'{hashlib.sha256(target.read_bytes()).hexdigest()}  {target.name}\n')
    return target


class TmpCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)


class PlanTests(TmpCase):
    def test_plan_lists_what_the_scatter_marks_for_download_in_order(self):
        plan = spflash_install.read_plan(make_package(self.tmp))
        self.assertEqual([i['partition'] for i in plan['images']], ['preloader', 'boot_a', 'super', 'userdata'])
        self.assertEqual(plan['images'][0]['file'], 'preloader_brax3.bin')
        self.assertEqual(plan['images'][1]['size'], 1024 * 10)
        self.assertEqual(plan['project'], 'brax3')
        self.assertTrue(plan['scatter'].endswith('MT6835_Android_scatter.xml'))

    def test_user_data_is_written_only_when_erasing(self):
        plan = spflash_install.read_plan(make_package(self.tmp))
        self.assertEqual([i['partition'] for i in spflash_install.selected(plan, wipe=False)],
                         ['preloader', 'boot_a', 'super'])
        self.assertEqual(len(spflash_install.selected(plan, wipe=True)), 4)

    def test_a_package_that_would_write_a_never_written_partition_is_refused(self):
        for name in sorted(FACTORY_PARTITIONS) + ['seccfg', 'pgpt', 'frp', 'efuse']:
            parts = PARTS + ((name, 'evil.img', True),) if name not in dict((p[0], 1) for p in PARTS) else tuple(
                (n, 'evil.img', True) if n == name else (n, f, d) for n, f, d in PARTS)
            with tempfile.TemporaryDirectory() as tmp, self.subTest(name):
                with self.assertRaisesRegex(ValueError, f'would overwrite {name}'):
                    spflash_install.read_plan(make_package(tmp, parts))

    def test_other_platforms_and_storage_are_refused(self):
        with self.assertRaisesRegex(ValueError, 'MT6789'):
            spflash_install.read_plan(make_package(self.tmp / 'a', platform='MT6789'))
        with self.assertRaisesRegex(ValueError, 'EMMC'):
            spflash_install.read_plan(make_package(self.tmp / 'b', storage='UFS'))

    def test_missing_image_and_path_like_file_names_are_refused(self):
        package = make_package(self.tmp / 'a')
        (package / 'super.img').unlink()
        with self.assertRaisesRegex(ValueError, 'lacks the image for super'):
            spflash_install.read_plan(package)
        parts = tuple((n, '../boot.img' if n == 'boot_a' else f, d) for n, f, d in PARTS)
        with self.assertRaisesRegex(ValueError, 'invalid image for boot_a'):
            spflash_install.read_plan(make_package(self.tmp / 'b', parts))

    def test_unclear_download_flag_is_refused(self):
        package = make_package(self.tmp)
        scatter = package / 'MT6835_Android_scatter.xml'
        scatter.write_text(scatter.read_text().replace('<is_download>true</is_download>', '<is_download>yes</is_download>', 1))
        with self.assertRaisesRegex(ValueError, 'unclear entry'):
            spflash_install.read_plan(package)

    def test_family_from_the_package_name(self):
        self.assertEqual(spflash_install.os_family('iode-7.10-20261127-brax3-spflash.zip'), 'iodeos')
        self.assertEqual(spflash_install.os_family('ubuntutouchos-0.9.8-beta-20261130-brax3-spflash.zip'), 'ubuntu-touch')
        self.assertEqual(spflash_install.os_family('baseos-1.0-20260101-brax3-spflash.zip'), 'baseos')


class DownloadCheckTests(TmpCase):
    def test_checksum_next_to_the_zip(self):
        target = make_zip(self.tmp)
        state = spflash_install.check_download(target)
        self.assertEqual(state, {'sha256': hashlib.sha256(target.read_bytes()).hexdigest(), 'checksum': True,
                                 'signature': None})

    def test_checksum_mismatch_is_refused(self):
        target = make_zip(self.tmp)
        Path(str(target) + '.sha256').write_text('0' * 64 + '\n')
        with self.assertRaisesRegex(ValueError, 'does not match its published checksum'):
            spflash_install.check_download(target)
        with self.assertRaisesRegex(ValueError, 'does not match'):
            spflash_install.check_download(target, sha256='1' * 64)

    def test_no_checksum_is_reported_not_assumed(self):
        target = make_zip(self.tmp, sidecar=False)
        self.assertIsNone(spflash_install.check_download(target)['checksum'])

    def test_a_signature_that_is_not_brax_is_refused(self):
        target = make_zip(self.tmp)
        Path(str(target) + '.minisig').write_text('untrusted comment: x\nnot-a-signature\ntrusted comment: y\nAAAA\n')
        with self.assertRaisesRegex(ValueError, 'not a valid Brax signature'):
            spflash_install.check_download(target)

    def test_extract_bounds_the_unpacked_size(self):
        import zipfile
        bomb = self.tmp / 'bomb.zip'
        with zipfile.ZipFile(bomb, 'w', zipfile.ZIP_DEFLATED) as z:
            z.writestr('big.img', b'\0' * 5_000_000)          # 5 MB that compress to a few kB
        with mock.patch.object(spflash_install, 'MAX_UNPACKED', 1_000_000):
            with self.assertRaisesRegex(ValueError, 'more than any OS package'):
                spflash_install.extract(bomb, self.tmp / 'b1')
        with mock.patch.object(spflash_install.shutil, 'disk_usage', return_value=mock.Mock(free=spflash_install.UNPACK_MARGIN + 1000)):
            with self.assertRaisesRegex(ValueError, 'Not enough free disk space to unpack'):
                spflash_install.extract(bomb, self.tmp / 'b2')
        # A zip whose header declares less than the file really unpacks to.
        data = bytearray(bomb.read_bytes())
        real, fake = (5_000_000).to_bytes(4, 'little'), (1000).to_bytes(4, 'little')
        self.assertEqual(data.count(real), 2)                    # local header and central directory
        liar = self.tmp / 'liar.zip'
        liar.write_bytes(bytes(data.replace(real, fake)))
        with self.assertRaisesRegex(ValueError, 'unpacks to more than the package declares|The package is damaged'):
            spflash_install.extract(liar, self.tmp / 'b3')
        self.assertEqual([p.name for p in self.tmp.iterdir() if p.name.startswith(('b1', 'b2', 'b3', '.extract-'))], [])

    def test_extract_unpacks_everything_and_refuses_unsafe_paths(self):
        target = make_zip(self.tmp)
        dest = self.tmp / 'out'
        spflash_install.extract(target, dest)
        self.assertEqual(len(spflash_install.read_plan(dest)['images']), 4)
        bad = self.tmp / 'bad.zip'
        with zipfile.ZipFile(bad, 'w') as z:
            z.writestr('../escape.img', b'x')
        with self.assertRaisesRegex(ValueError, 'unsafe file path'):
            spflash_install.extract(bad, self.tmp / 'out2')
        self.assertFalse((self.tmp / 'out2').exists())
        self.assertFalse((self.tmp / 'escape.img').exists())


class ConfigTests(TmpCase):
    def setUp(self):
        super().setUp()
        self.plan = spflash_install.read_plan(make_package(self.tmp))
        self.images = spflash_install.selected(self.plan, wipe=False)
        self.logs = self.tmp / 'logs'
        self.logs.mkdir()
        self.config = self.tmp / 'config.xml'

    def write(self, text=None, images=None):
        self.config.write_text(text if text is not None else spflash_install.build_config(
            self.plan, self.images if images is None else images, str(self.logs), system_os='LINUX'))

    def test_config_is_one_explicit_write_and_a_cold_reset(self):
        self.write()
        commands = ElementTree.parse(self.config).getroot().find('commands')
        self.assertEqual([c.tag for c in commands], ['WRITE-PARTITIONS', 'REBOOT'])
        self.assertEqual([p.get('name') for p in commands.iter('pt')], ['preloader', 'boot_a', 'super'])
        self.assertEqual(spflash_install.validate_config(self.config, self.plan, self.images, str(self.logs)), 3)

    def test_build_refuses_images_that_are_not_the_plans(self):
        with self.assertRaisesRegex(ValueError, 'Nothing to install'):
            spflash_install.build_config(self.plan, [], str(self.logs), system_os='LINUX')
        with self.assertRaisesRegex(ValueError, 'listed twice'):
            spflash_install.build_config(self.plan, self.images + self.images[:1], str(self.logs), system_os='LINUX')
        forged = dict(self.images[0], partition='nvram')
        with self.assertRaisesRegex(ValueError, 'nvram is not an image of this package'):
            spflash_install.build_config(self.plan, [forged], str(self.logs), system_os='LINUX')
        with self.assertRaisesRegex(ValueError, 'system_os'):
            spflash_install.build_config(self.plan, self.images, str(self.logs), system_os='MACOS')

    def test_validate_refuses_anything_but_the_reviewed_install(self):
        self.write()
        good = self.config.read_text()
        boot = self.images[1]['path']
        changed = {
            'another command': good.replace('<REBOOT', '<FORMAT-ALL version="1.0"/><REBOOT'),
            'flash all': good.replace('WRITE-PARTITIONS', 'FLASH-ALL'),
            'factory partition': good.replace('</flash_list>', f'<pt name="nvram">{boot}</pt>\n</flash_list>'),
            'extra partition': good.replace('</flash_list>', f'<pt name="userdata">{self.plan["images"][3]["path"]}</pt>\n</flash_list>'),
            'missing partition': good.replace(f'<pt name="boot_a">{boot}</pt>\n', ''),
            'image outside the package': good.replace(boot, str(self.config)),
            'another scatter': good.replace(self.plan['scatter'], str(self.config)),
            'auth file': good.replace('<auth-file></auth-file>', '<auth-file>/tmp/a.auth</auth-file>'),
            'another log folder': good.replace(str(self.logs), str(self.tmp)),
            'no reboot': good.replace('<REBOOT version="1.0" action="COLD-RESET"/>', ''),
        }
        for label, text in changed.items():
            with self.subTest(label):
                self.assertNotEqual(text, good)
                self.write(text)
                with self.assertRaises(InstallError):
                    spflash_install.validate_config(self.config, self.plan, self.images, str(self.logs))

    def test_firmware_upgrade_config(self):
        backup = self.tmp / 'tool-backup'
        backup.mkdir()
        everything = spflash_install.selected(self.plan, wipe=True)
        self.config.write_text(spflash_install.build_config(self.plan, everything, str(self.logs), system_os='LINUX',
                                                            method='upgrade', backup_dir=str(backup)))
        commands = ElementTree.parse(self.config).getroot().find('commands')
        self.assertEqual([c.tag for c in commands], ['FLASH-UPDATE', 'REBOOT'])
        self.assertEqual(commands[0].attrib, {'version': '2.0', 'path_separator': '/'})
        self.assertEqual([c.tag for c in commands[0]], ['source-file', 'backup_folder', 'flash_list'])
        check = lambda **kw: spflash_install.validate_config(self.config, self.plan, everything, str(self.logs), **kw)
        self.assertEqual(check(method='upgrade', backup_dir=str(backup)), 4)
        # A firmware upgrade is never accepted where a download was reviewed, nor with another backup folder.
        for kwargs in ({}, {'method': 'upgrade', 'backup_dir': str(self.tmp)}, {'method': 'upgrade'}, {'method': 'format'}):
            with self.subTest(kwargs), self.assertRaises(InstallError):
                check(**kwargs)
        with self.assertRaisesRegex(ValueError, 'needs a backup folder'):
            spflash_install.build_config(self.plan, everything, str(self.logs), system_os='LINUX', method='upgrade')
        with self.assertRaisesRegex(ValueError, 'Unknown install method'):
            spflash_install.build_config(self.plan, everything, str(self.logs), system_os='LINUX', method='format')

    def test_firmware_upgrade_needs_every_factory_partition_marked_as_kept(self):
        parts = tuple((n, f, d, 'INVISIBLE' if n == 'nvram' else None) for n, f, d in PARTS)
        plan = spflash_install.read_plan(make_package(self.tmp / 'weak', parts))
        self.assertEqual(spflash_install.unprotected_factory(plan), ['nvram'])
        images = spflash_install.selected(plan, wipe=True)
        with self.assertRaisesRegex(ValueError, 'nvram'):
            spflash_install.build_config(plan, images, str(self.logs), system_os='LINUX', method='upgrade',
                                         backup_dir=str(self.tmp))
        spflash_install.build_config(plan, images, str(self.logs), system_os='LINUX')      # download only is fine

    def test_a_config_for_keeping_data_is_not_valid_for_erasing_and_back(self):
        self.write()
        everything = spflash_install.selected(self.plan, wipe=True)
        with self.assertRaisesRegex(InstallError, 'differs from the reviewed one'):
            spflash_install.validate_config(self.config, self.plan, everything, str(self.logs))


FAKE_TOOL = textwrap.dedent('''
    import os, sys, time
    mode = sys.argv[1]
    log = None
    if mode in ('logonly', 'both'):     # the Windows tool writes its own log; its stdout ends at once
        folder = os.path.join(sys.argv[2], 'SP_FT_V6_Dump_x')
        os.makedirs(folder)
        log = open(os.path.join(folder, 'QT_FLASH_TOOL_V6.log'), 'w')
    if mode == 'logonly':
        sys.stdout.close()
        os.close(1)
        time.sleep(1.5)                 # still waiting for the phone, long after stdout ended
    def say(line):
        if log:
            log.write('12/09/2026 06:19:41.577 SPFlashToolV6[1][2][D]: ' + line + '(X.cpp,1)\\n')
            log.flush()
        if mode != 'logonly':
            print(line, flush=True)
    if mode == 'never':
        time.sleep(30)
    say('Scanning USB port...')
    say('connect brom successed.')
    if mode == 'hang':
        time.sleep(30)
    say('100% of [scatter-file] data has been sent (about 0.01M)')
    say('50% of [preloader [1/3]] data has been sent (about 0.10M)')
    say('100% of [md1img_a ] data has been sent (about 0.10M)')
    say('7% of [super [3/3]] data has been sent (about 224.00M)')
    if mode == 'fail':
        say('ERROR: S_STORAGE_WRITE_FAILED')
        sys.exit(3)
    if mode != 'silent':
        say('CMD:WRITE-PARTITIONS command execute successed.')
    say('CMD:REBOOT command execute successed.')
''')


class RunInstallTests(ConfigTests):
    def setUp(self):
        super().setUp()
        self.write()
        self.fake = self.tmp / 'fake_tool.py'
        self.fake.write_text(FAKE_TOOL)
        self.tool = self.tmp / 'tool' / 'SPFlashToolV6.sh'
        self.tool.parent.mkdir()
        self.progress, self.events, self.argvs = [], [], []

    def run_tool(self, mode, cancel=lambda: False, **kwargs):
        def popen(argv, **kw):
            self.argvs.append(argv)
            return subprocess.Popen([sys.executable, str(self.fake), mode, str(self.logs)], **kw)

        return spflash_install.run_install(
            str(self.tool), self.config, plan=self.plan, images=self.images, log_dir=str(self.logs),
            on_progress=lambda name, percent: self.progress.append((name, percent)), should_cancel=cancel,
            on_started=lambda: self.events.append('started'), on_connected=lambda: self.events.append('connected'),
            popen=popen, **kwargs)

    def test_success_reports_progress_by_the_tools_names(self):
        self.assertEqual(self.run_tool('ok'), {'connected': True})
        self.assertEqual(self.argvs, [['sh', str(self.tool), '-i', str(self.config)]])
        self.assertEqual(self.events, ['started', 'connected'])
        self.assertEqual(self.progress, [('scatter-file', 100), ('preloader', 50), ('md1img_a', 100), ('super', 7)])

    def test_the_tools_own_log_is_followed_when_stdout_is_silent(self):
        # As on Windows: stdout ends while the tool still waits for the phone; only its log tells the run.
        self.assertEqual(self.run_tool('logonly'), {'connected': True})
        self.assertEqual(self.events, ['started', 'connected'])
        self.assertEqual(self.progress, [('scatter-file', 100), ('preloader', 50), ('md1img_a', 100), ('super', 7)])

    def test_a_tool_that_writes_stdout_and_its_log_is_counted_once(self):
        self.assertEqual(self.run_tool('both'), {'connected': True})
        self.assertEqual(self.events, ['started', 'connected'])
        self.assertEqual(self.progress, [('scatter-file', 100), ('preloader', 50), ('md1img_a', 100), ('super', 7)])

    def test_a_tool_failure_and_a_missing_done_line_are_errors(self):
        with self.assertRaisesRegex(InstallError, 'exit code 3.*S_STORAGE_WRITE_FAILED'):
            self.run_tool('fail')
        with self.assertRaisesRegex(InstallError, 'without reporting the write as done'):
            self.run_tool('silent')

    def test_the_tool_is_not_started_for_a_config_that_is_not_the_reviewed_one(self):
        self.write(self.config.read_text().replace('<REBOOT', '<FORMAT-ALL version="1.0"/><REBOOT'))
        with self.assertRaises(InstallError):
            self.run_tool('ok')
        self.assertEqual(self.argvs, [])

    def test_cancel_before_the_phone_connects_stops_the_tool(self):
        with self.assertRaises(InstallCancelled):
            self.run_tool('never', cancel=lambda: True)
        self.assertEqual(self.events, ['started'])

    def test_no_phone_within_the_connect_timeout(self):
        with self.assertRaisesRegex(InstallError, 'did not appear in download mode.*Nothing was written'):
            self.run_tool('never', connect_timeout=0.3)

    def test_cancel_is_ignored_once_the_phone_is_connected(self):
        # Asking to cancel during the write does not stop it; only the overall timeout ends a hung tool.
        with self.assertRaisesRegex(InstallError, 'did not finish within'):
            self.run_tool('hang', cancel=lambda: 'connected' in self.events, total_timeout=0.6)
        self.assertEqual(self.events, ['started', 'connected'])


if __name__ == '__main__':
    unittest.main()


def make_backup(folder, names=('boot_a', 'super', 'nvram', 'nvdata'), size=0x100000, slot=b'_a'):
    """A device image backup folder with full-partition images, a misc image and the manifest's partitions."""
    folder = Path(folder)
    folder.mkdir(parents=True)
    partitions = {}
    for n, name in enumerate(names):
        data = bytes([0x40 + n]) * size
        (folder / f'{name}.img').write_bytes(data)
        partitions[name] = {'size': size, 'sha256': hashlib.sha256(data).hexdigest()}
    if slot is not None:
        (folder / 'misc.img').write_bytes(b'\0' * 2048 + slot + b'\0\0BCAB' + b'\x01\x02' + b'\0' * 100)
    return partitions


class RestoreFromBackupTests(TmpCase):
    """A restore from a device image: the package's install with the system images of the backup."""

    def setUp(self):
        super().setUp()
        self.plan = spflash_install.read_plan(make_package(self.tmp))
        self.logs = self.tmp / 'logs'
        self.logs.mkdir()
        self.config = self.tmp / 'config.xml'
        self.backup = self.tmp / 'images' / 'rec'
        self.partitions = make_backup(self.backup)
        self.restore = spflash_install.overlay_backup(self.plan, self.backup, self.partitions)
        self.images = spflash_install.selected(self.restore, wipe=True)
        self.keep = self.tmp / 'tool-backup'
        self.keep.mkdir()

    def test_system_images_come_from_the_backup_and_the_rest_from_the_package(self):
        by_name = {i['partition']: i for i in self.restore['images']}
        self.assertEqual({n: i['source'] for n, i in by_name.items()},
                         {'preloader': 'package', 'boot_a': 'backup', 'super': 'backup', 'userdata': 'package'})
        self.assertEqual(by_name['boot_a']['path'], str(self.backup / 'boot_a.img'))
        self.assertEqual(by_name['boot_a']['sha256'], self.partitions['boot_a']['sha256'])
        self.assertEqual(by_name['preloader']['path'], self.plan['images'][0]['path'])

    def test_factory_partitions_of_the_backup_are_never_listed(self):
        written = {i['partition'] for i in self.restore['images']}
        self.assertFalse(written & set(FACTORY_PARTITIONS))
        forged = dict(self.images[1], partition='nvram', path=str(self.backup / 'nvram.img'))
        with self.assertRaisesRegex(ValueError, 'nvram is not an image of this package'):
            spflash_install.build_config(self.restore, [forged], str(self.logs), system_os='LINUX',
                                         method=spflash_install.UPGRADE, backup_dir=str(self.keep))

    def test_config_is_accepted_only_with_files_of_the_package_or_this_backup(self):
        text = spflash_install.build_config(self.restore, self.images, str(self.logs), system_os='LINUX',
                                            method=spflash_install.UPGRADE, backup_dir=str(self.keep))
        self.config.write_text(text)
        check = lambda plan: spflash_install.validate_config(self.config, plan, self.images, str(self.logs),
                                                             method=spflash_install.UPGRADE, backup_dir=str(self.keep))
        self.assertEqual(check(self.restore), 4)
        other = self.tmp / 'images' / 'other'
        make_backup(other)
        self.config.write_text(text.replace(str(self.backup / 'boot_a.img'), str(other / 'boot_a.img')))
        with self.assertRaises(InstallError):
            check(self.restore)
        self.config.write_text(text)
        with self.assertRaises(InstallError):       # the plain package plan does not allow backup files
            spflash_install.validate_config(self.config, dict(self.restore, backup_images=None), self.images,
                                            str(self.logs), method=spflash_install.UPGRADE, backup_dir=str(self.keep))

    def test_a_backup_with_another_partition_size_is_refused(self):
        partitions = make_backup(self.tmp / 'images' / 'small', size=0x80000)
        with self.assertRaisesRegex(ValueError, 'does not fit the partition table'):
            spflash_install.overlay_backup(self.plan, self.tmp / 'images' / 'small', partitions)

    def test_a_backup_without_a_system_image_is_refused(self):
        partitions = {k: v for k, v in self.partitions.items() if k != 'super'}
        with self.assertRaisesRegex(ValueError, 'no image of super'):
            spflash_install.overlay_backup(self.plan, self.backup, partitions)

    def test_a_backup_file_that_changed_size_is_refused(self):
        (self.backup / 'boot_a.img').write_bytes(b'short')
        with self.assertRaisesRegex(ValueError, 'missing or has another size'):
            spflash_install.overlay_backup(self.plan, self.backup, self.partitions)

    def test_the_slot_the_backup_started_from_is_read_from_misc(self):
        self.assertEqual(spflash_install.backup_slot(self.backup), '_a')
        for slot, expected, name in ((b'_b', '_b', 'b'), (b'xx', None, 'bad'), (None, None, 'none')):
            folder = self.tmp / 'images' / name
            make_backup(folder, slot=slot)
            self.assertEqual(spflash_install.backup_slot(folder), expected, name)


def mtk_image(parts):
    """A MediaTek-signed image: one 512-byte header per part, the last one marked."""
    import struct
    data = b''
    for n, (dsize, align) in enumerate(parts):
        header = bytearray(512)
        struct.pack_into('<II', header, 0, spflash_install.MTK_IMAGE_MAGIC, dsize)
        struct.pack_into('<IIIII', header, 0x34, 512, 1, 0, 1 if n == len(parts) - 1 else 0, align)
        body = bytes(header) + bytes([0x11 + n]) * dsize
        if align:
            body += b'\0' * (-len(body) % align)
        data += body
    return data


class ImageLengthTests(TmpCase):
    """The real image inside a whole-partition copy: the phone refuses a signed image with padding."""

    def write(self, data, size=0x10000):
        path = self.tmp / 'part.img'
        path.write_bytes(data + b'\0' * (size - len(data)))
        return path

    def test_mediatek_signed_image_is_cut_to_its_header_chain(self):
        image = mtk_image([(1000, 16), (300, 16), (40, 0)])
        self.assertEqual(spflash_install.image_length(self.write(image), 0x10000), (len(image), 'mtk'))

    def test_a_broken_header_chain_is_refused(self):
        image = mtk_image([(1000, 16), (300, 16)])
        broken = bytearray(image)
        broken[len(image) - 816 + 0x40] = 0     # the last part (512 + 300, to 16) no longer says it is the last
        with self.assertRaisesRegex(ValueError, 'do not describe a whole image'):
            spflash_install.image_length(self.write(bytes(broken)), 0x10000)

    def test_vbmeta_is_cut_to_4_kib_and_other_images_stay_whole(self):
        import struct
        vbmeta = b'AVB0' + b'\0' * 8 + struct.pack('>QQ', 576, 2000) + b'\x01' * 2000
        self.assertEqual(spflash_install.image_length(self.write(vbmeta), 0x10000), (4096, 'avb'))
        self.assertEqual(spflash_install.image_length(self.write(b'ANDROID!' + b'\x02' * 100), 0x10000), (0x10000, 'raw'))

    def cut(self, data, length):
        path = self.write(data)
        image = {'partition': 'lk_a', 'file': 'lk.img', 'path': str(path), 'size': 0x10000, 'length': length,
                 'sha256': hashlib.sha256(path.read_bytes()).hexdigest()}
        folder = self.tmp / 'cut'
        folder.mkdir(exist_ok=True)
        return image, folder

    def test_cut_image_writes_the_real_part_and_checks_the_whole_file(self):
        data = mtk_image([(5000, 16)])
        image, folder = self.cut(data, len(data))
        out = spflash_install.cut_image(image, folder)
        self.assertEqual((Path(out['path']).read_bytes(), out['size']), (data, len(data)))
        whole = dict(image, length=image['size'])
        self.assertIs(spflash_install.cut_image(whole, folder), whole)     # a raw image is written as it is

    def test_cut_image_refuses_a_damaged_file_and_data_after_the_image(self):
        data = mtk_image([(5000, 16)])
        image, folder = self.cut(data, len(data))
        with self.assertRaisesRegex(ValueError, 'does not match its checksum'):
            spflash_install.cut_image(dict(image, sha256='0' * 64), folder)
        path = Path(image['path'])
        path.write_bytes(path.read_bytes()[:-1] + b'\x05')
        image['sha256'] = hashlib.sha256(path.read_bytes()).hexdigest()
        with self.assertRaisesRegex(ValueError, 'data after the end of its image'):
            spflash_install.cut_image(image, self.tmp / 'cut2' if (self.tmp / 'cut2').mkdir() is None else None)


class RestorePackageTests(TmpCase):
    """The files a restore from a device image needs besides the backup, built into the app."""

    def test_builds_a_package_of_each_os_from_the_pinned_files(self):
        for family in ('iodeos', 'ubuntu-touch'):
            folder = spflash_install.restore_package(self.tmp / family, family)
            self.assertEqual(hashlib.sha256((folder / 'MT6835_Android_scatter.xml').read_bytes()).hexdigest(),
                             spflash_install.RESTORE_FILES[f'{family}/MT6835_Android_scatter.xml'])
            self.assertEqual((folder / 'userdata.img').read_bytes(), b'\0' * spflash_install.EMPTY_USERDATA_SIZE)
            plan = spflash_install.read_plan(folder, missing_ok=True)
            have = {i['partition'] for i in plan['images'] if i['path']}
            self.assertEqual(have, {'preloader', 'preloader_backup', 'userdata'})
            self.assertEqual(len(plan['images']), 25)
            self.assertEqual(spflash_install.unprotected_factory(plan), [])
            with self.assertRaisesRegex(ValueError, 'lacks the image'):
                spflash_install.read_plan(folder)

    def test_the_two_partition_tables_differ_only_in_the_mrdump_of_iodeos(self):
        def layout(family):
            plan = spflash_install.read_plan(spflash_install.restore_package(self.tmp / family, family), missing_ok=True)
            text = Path(plan['scatter']).read_text()
            def place(name):
                entry = text.split(f'<partition_name>{name}</partition_name>')[1].split('</partition_index>')[0]
                return tuple(entry.split(f'<{tag}>')[1].split('<')[0] for tag in ('linear_start_addr', 'partition_size'))
            return {name: place(name) for name in plan['layout']}
        iode, ut = layout('iodeos'), layout('ubuntu-touch')
        self.assertEqual(set(iode) - set(ut), {'mrdump'})     # a reserved crash-dump area, never backed up or written
        self.assertEqual([n for n in ut if iode[n] != ut[n]], [])    # same addresses and sizes

    def test_refuses_an_unknown_os_and_damaged_files(self):
        with self.assertRaisesRegex(ValueError, 'which OS'):
            spflash_install.restore_package(self.tmp / 'x', None)
        with mock.patch.dict(spflash_install.RESTORE_FILES, {'preloader_k6835v1_64.bin': '0' * 64}):
            with self.assertRaisesRegex(ValueError, 'damaged'):
                spflash_install.restore_package(self.tmp / 'y', 'iodeos')

    def test_a_restore_without_package_needs_every_system_image_in_the_backup(self):
        plan = spflash_install.read_plan(spflash_install.restore_package(self.tmp / 'p', 'iodeos'), missing_ok=True)
        with self.assertRaisesRegex(ValueError, 'has no image of'):
            spflash_install.overlay_backup(plan, self.tmp / 'nothing', {})


REAL_FACTORY_SIZES = {'proinfo': 0x300000, 'nvcfg': 0x2000000, 'nvdata': 0x4000000, 'nvram': 0x4000000,
                      'protect1': 0x800000, 'protect2': 0x800000, 'persist': 0x32F8000}


def make_factory_backup(folder, sizes=REAL_FACTORY_SIZES, serial='BX3IODEPHONE0001'):
    """A factory partitions backup folder: sparse whole-partition images and the manifest's partitions."""
    folder = Path(folder)
    folder.mkdir(parents=True)
    partitions = {}
    for n, (name, size) in enumerate(sizes.items()):
        with open(folder / f'{name}.img', 'wb') as f:
            f.write(bytes([n + 1]) * 16)
            f.truncate(size)
        digest = hashlib.sha256((folder / f'{name}.img').read_bytes()).hexdigest()
        partitions[name] = {'size': size, 'sha256': digest}
    return partitions


class IdentityPlanTests(TmpCase):
    """The identity restore: the factory partitions of a factory backup, and only in a plan marked so."""

    def setUp(self):
        super().setUp()
        self.backup = self.tmp / 'dump'
        self.partitions = make_factory_backup(self.backup)
        self.package = spflash_install.restore_package(self.tmp / 'pkg', 'iodeos')

    def test_the_seven_factory_partitions_are_written_with_write_partitions(self):
        plan = spflash_install.identity_plan(self.package, self.backup, self.partitions)
        self.assertEqual([i['partition'] for i in plan['images']], list(spflash_dump.FACTORY_PARTITIONS))
        logs = self.tmp / 'logs'
        logs.mkdir()
        config = spflash_install.build_config(plan, plan['images'], str(logs), system_os='LINUX')
        self.assertIn('<WRITE-PARTITIONS', config)
        self.assertNotIn('FLASH-UPDATE', config)
        path = self.tmp / 'config.xml'
        path.write_text(config)
        self.assertEqual(spflash_install.validate_config(path, plan, plan['images'], str(logs)), 7)
        with self.assertRaisesRegex(ValueError, 'WRITE-PARTITIONS'):
            spflash_install.build_config(plan, plan['images'], str(logs), system_os='LINUX',
                                         method=spflash_install.UPGRADE, backup_dir=str(self.tmp))

    def test_factory_partitions_are_refused_without_the_identity_mark(self):
        plan = spflash_install.identity_plan(self.package, self.backup, self.partitions)
        unmarked = dict(plan, identity=False)
        with self.assertRaisesRegex(ValueError, 'not an image of this package'):
            spflash_install.build_config(unmarked, plan['images'], str(self.tmp), system_os='LINUX')
        logs = self.tmp / 'logs'
        logs.mkdir()
        path = self.tmp / 'config.xml'
        path.write_text(spflash_install.build_config(plan, plan['images'], str(logs), system_os='LINUX'))
        with self.assertRaises(spflash_install.InstallError):
            spflash_install.validate_config(path, unmarked, plan['images'], str(logs))

    def test_an_identity_plan_holds_nothing_but_factory_partitions(self):
        plan = spflash_install.identity_plan(self.package, self.backup, self.partitions)
        system = {'partition': 'boot_a', 'file': 'boot.img', 'path': str(self.backup / 'proinfo.img'), 'size': 1}
        with self.assertRaisesRegex(ValueError, 'not an image of this package'):
            spflash_install.build_config(dict(plan, images=plan['images'] + [system]), plan['images'] + [system],
                                         str(self.tmp), system_os='LINUX')

    def test_an_incomplete_or_misfitting_backup_is_refused(self):
        partial = dict(self.partitions)
        del partial['nvram']
        with self.assertRaisesRegex(ValueError, 'has no nvram'):
            spflash_install.identity_plan(self.package, self.backup, partial)
        with open(self.backup / 'persist.img', 'ab') as f:
            f.write(b'x')
        bigger = dict(self.partitions, persist={'size': REAL_FACTORY_SIZES['persist'] + 1, 'sha256': '0' * 64})
        with self.assertRaisesRegex(ValueError, 'does not fit'):
            spflash_install.identity_plan(self.package, self.backup, bigger)
