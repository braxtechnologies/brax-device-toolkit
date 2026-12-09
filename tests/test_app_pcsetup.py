import base64
import hashlib
import io
import subprocess
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from brax_snwriter import minisign
from brax_snwriter.app.jobs import JobCancelled
from brax_snwriter.app.services import pcsetup
from brax_snwriter.app.services.pcsetup import Package, PcSetupService

# The real signature of sp_flash_tool_v6.2228_linux.zip from the Brax downloads page, and the
# BLAKE2b-512 of that file (the file itself is 55 MB and is not part of the tests).
REAL_SIGNATURE = ('untrusted comment: signature from minisign secret key\n'
                  'RUTQa/3i/ubrt/XP96pu3ZFDEto8zvykT3B2iLwAhunkbDYnUr0t9ATvhQh/jZB1usWFos6ETQDyX/g+yqDgSlUMBZHOFDe98QI=\n'
                  'trusted comment: timestamp:1791815922\tfile:sp_flash_tool_v6.2228_linux.zip\thashed\n'
                  's5tfFyGjS7X9pWvT21SE6tGJtArNm/i+i8CUDYbER63ftBEiC/WRtoUQCeZ6teqotkY1iITeDLaaQiR138YrBg==\n')
REAL_DIGEST = ('45f1f06e8c9bfdef827f3b1b6869fc11efa9b88788f44863031d45031b524143'
               'e6cc3cb6013f297d1cc821b126b43bc830a41e9661c0d426b98059ccdb6aaf97')


def zip_bytes(files):
    out = io.BytesIO()
    with zipfile.ZipFile(out, 'w') as archive:
        for name, data in files.items():
            archive.writestr(name, data)
    return out.getvalue()


class FakeCtx:
    cancelled = False

    def __init__(self):
        self.steps, self.logs = [], []

    def step(self, name):
        self.steps.append(name)

    def log(self, entry):
        self.logs.append(entry)

    def progress(self, done, total, log=True):
        pass


class MinisignTests(unittest.TestCase):
    def test_rfc8032_vector(self):
        public = bytes.fromhex('3d4017c3e843895a92b70aa74d1b7ebc9c982ccf2ec4968cc0cd55f12af4660c')
        signature = bytes.fromhex('92a009a9f0d4cab8720e820b5f642540a2b27b5416503f8fb3762223ebdb69da'
                                  '085ac1e43e15996e458f3613d0f11d8c387b2eaeb4302aeeb00d291612bb0c00')
        self.assertTrue(minisign.ed25519_verify(public, b'\x72', signature))
        self.assertFalse(minisign.ed25519_verify(public, b'\x73', signature))
        self.assertFalse(minisign.ed25519_verify(public, b'\x72', signature[:63] + b'\x01'))

    def test_refusals(self):
        digest = b'\x00' * 64
        with self.assertRaisesRegex(minisign.SignatureError, 'does not match the file'):
            minisign.verify(pcsetup.BRAX_KEY, REAL_SIGNATURE, digest)
        with self.assertRaisesRegex(minisign.SignatureError, 'not a minisign signature'):
            minisign.verify(pcsetup.BRAX_KEY, 'hello', digest)
        other = base64.b64encode(b'Ed' + b'\x01' * 40).decode()
        with self.assertRaisesRegex(minisign.SignatureError, 'another key'):
            minisign.verify(other, REAL_SIGNATURE, digest)
        legacy = REAL_SIGNATURE.replace('RUTQ', 'RWTQ')
        with self.assertRaisesRegex(minisign.SignatureError, 'not prehashed'):
            minisign.verify(pcsetup.BRAX_KEY, legacy, digest)


class PcSetupTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / 'data'
        self.root.mkdir()
        self.system = Path(tmp.name) / 'system'
        self.system.mkdir()
        self.rules_source = self.system / 'app-rules'
        self.rules_source.write_text('RULES v2\n')
        self.rules_target = self.system / 'etc' / '70-brax3.rules'
        self.commands, self.served, self.groups = [], {}, (False, False)
        self.pkexec_code = 0
        self.bashrc = self.system / 'home' / '.bashrc'
        self.bashrc.parent.mkdir()
        self.on_path = {'pkexec': '/usr/bin/pkexec'}

    def run_command(self, argv, **kwargs):
        self.commands.append(list(argv))
        if argv[0] == 'pkexec':
            if self.pkexec_code == 0 and argv[1] == '/bin/sh':
                self.rules_target.parent.mkdir(exist_ok=True)
                self.rules_target.write_bytes(Path(argv[5]).read_bytes())
            return subprocess.CompletedProcess(argv, self.pkexec_code, '', '')
        if argv[-1] == 'version':
            return subprocess.CompletedProcess(argv, 0, 'Android Debug Bridge version 1.0.41\nVersion 37.0.3-1\n', '')
        if argv[0] == 'pnputil':
            return subprocess.CompletedProcess(argv, 0, self.pnputil, '')
        if argv[0] == 'powershell':
            return subprocess.CompletedProcess(argv, self.pkexec_code, '', '')
        raise AssertionError(argv)

    def opener(self, url):
        if url not in self.served:
            raise OSError(f'not served: {url}')
        return io.BytesIO(self.served[url])

    def service(self, host='linux', adb=None, spflash=None):
        return PcSetupService(self.root, lambda: adb or pcsetup.installed_adb(self.root),
                              lambda: spflash or pcsetup.installed_spflash(self.root), host=host,
                              runner=self.run_command, opener=self.opener, rules_target=self.rules_target,
                              rules_source=self.rules_source, groups=lambda: self.groups,
                              which=self.on_path.get, bashrc=self.bashrc)

    def rows(self, service):
        return {row['id']: row for row in service.check()['rows']}

    def package(self, host, row_id, files, origin=None):
        """Replaces a pinned package by a small one that is served by the fake opener."""
        original = pcsetup.PACKAGES[host][row_id]
        data = zip_bytes(files)
        package = Package(original.folder, original.version, original.file, len(data),
                          hashlib.sha256(data).hexdigest(), origin or original.origin)
        patcher = mock.patch.dict(pcsetup.PACKAGES[host], {row_id: package})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.served[package.url] = data
        return package

    # --- pinned packages ----------------------------------------------------------------------

    def test_pinned_packages_come_only_from_the_two_sources(self):
        for host, packages in pcsetup.PACKAGES.items():
            for package in packages.values():
                self.assertEqual(pcsetup._allowed(package.url), package.url)
                self.assertRegex(package.sha256, r'^[0-9a-f]{64}$')
                self.assertIn(host[:3], package.file)
        self.assertTrue(pcsetup.PACKAGES['linux']['platform-tools'].url.startswith('https://dl.google.com/android/repository/'))
        self.assertTrue(pcsetup.PACKAGES['windows']['mtk-driver'].url.startswith('https://download.os-source.co/brax3/flash-tool/'))
        for url in ('http://dl.google.com/x.zip', 'https://example.com/x.zip', 'https://dl.google.com/x.zip?a=1'):
            with self.assertRaises(ValueError):
                pcsetup._allowed(url)

    def test_the_real_brax_signature_is_accepted_and_tied_to_its_file(self):
        # The digest of the real download, so the built-in key and the verifier are tested together.
        self.assertEqual(minisign.verify(pcsetup.BRAX_KEY, REAL_SIGNATURE, bytes.fromhex(REAL_DIGEST)),
                         'timestamp:1791815922\tfile:sp_flash_tool_v6.2228_linux.zip\thashed')

    # --- checks -------------------------------------------------------------------------------

    def test_a_bare_linux_pc(self):
        rows = self.rows(self.service())
        self.assertEqual({k: v['status'] for k, v in rows.items()},
                         {'platform-tools': 'missing', 'spflash': 'missing', 'udev': 'missing', 'dialout': 'optional',
                          'shell': 'optional'})
        self.assertTrue(all(rows[k]['fixable'] for k in rows))
        self.assertEqual([rows[k]['admin'] for k in ('platform-tools', 'spflash', 'udev', 'dialout', 'shell')],
                         [False, False, True, True, False])
        self.assertFalse(self.service().check()['all_ok'])

    def test_windows_rows(self):
        self.pnputil = ''
        rows = self.rows(self.service('windows'))
        self.assertEqual(list(rows), ['mtk-driver', 'platform-tools', 'spflash'])
        self.assertEqual(rows['mtk-driver']['status'], 'missing')
        self.pnputil = 'Published Name: oem7.inf\nOriginal Name: cdc-acm.inf\nDriver Version: 01/22/2016 3.0.1504.0\n'
        self.assertEqual(self.rows(self.service('windows'))['mtk-driver']['status'], 'ok')
        self.pnputil = 'Published Name: oem7.inf\nOriginal Name: cdc-acm.inf\nDriver Version: 01/01/2014 2.0.0.0\n'
        self.assertEqual(self.rows(self.service('windows'))['mtk-driver']['status'], 'wrong')

    def test_adb_of_the_pc_is_ok_only_with_fastboot(self):
        adb = self.system / 'adb'
        adb.write_text('x')
        row = self.rows(self.service(adb=str(adb)))['platform-tools']
        self.assertEqual(row['status'], 'missing')
        self.assertIn('fastboot', row['detail'])
        (self.system / 'fastboot').write_text('x')
        row = self.rows(self.service(adb=str(adb)))['platform-tools']
        self.assertEqual((row['status'], row['trust']), ('ok', 'Your own install'))
        self.assertIn('37.0.3-1', row['detail'])

    def test_udev_and_dialout_states(self):
        self.rules_target.parent.mkdir()
        self.rules_target.write_text('RULES v1\n')
        self.assertEqual(self.rows(self.service())['udev']['status'], 'wrong')
        self.rules_target.write_text('RULES v2\n')
        self.assertEqual(self.rows(self.service())['udev']['status'], 'ok')
        self.groups = (True, False)
        row = self.rows(self.service())['dialout']
        self.assertEqual((row['status'], row['fixable']), ('relogin', False))
        self.groups = (True, True)
        self.assertEqual(self.rows(self.service())['dialout']['status'], 'ok')

    def test_adb_and_fastboot_already_in_the_terminal(self):
        self.on_path.update(adb='/usr/bin/adb', fastboot='/usr/bin/fastboot')
        row = self.rows(self.service())['shell']
        self.assertEqual((row['status'], row['fixable']), ('ok', False))
        self.assertIn('/usr/bin/adb', row['detail'])

    # --- fixes --------------------------------------------------------------------------------

    def test_fix_puts_the_installed_adb_on_path_in_bashrc_once(self):
        self.package('linux', 'platform-tools', {'platform-tools/adb': b'\x7fELFadb', 'platform-tools/fastboot': b'\x7fELFfb'})
        self.bashrc.write_text('alias ll="ls -l"\n')
        self.bashrc.chmod(0o600)
        service = self.service()
        with self.assertRaisesRegex(ValueError, 'Fix them first'):
            service._fix_shell(FakeCtx())
        self.assertEqual(self.bashrc.read_text(), 'alias ll="ls -l"\n')
        result = service.fix(FakeCtx(), ['platform-tools', 'shell'])  # in one job, in checklist order
        self.assertEqual((result['fixed'], result['failed']), (['platform-tools', 'shell'], {}))
        folder = Path(pcsetup.installed_adb(self.root)).parent
        rows = {row['id']: row for row in result['rows']}
        self.assertEqual((rows['shell']['status'], rows['shell']['fixable']), ('ok', False))
        self.assertIn('Open a new terminal', rows['shell']['detail'])
        text = self.bashrc.read_text()
        self.assertTrue(text.startswith('alias ll="ls -l"\n\n' + pcsetup.PATH_BEGIN))
        self.assertIn(f"export PATH={folder}:\"$PATH\"\n", text)
        self.assertEqual(self.bashrc.stat().st_mode & 0o777, 0o600)
        service.fix(FakeCtx(), ['shell'])  # again: the block is replaced, not repeated
        self.assertEqual(self.bashrc.read_text(), text)
        done = subprocess.run(['bash', '-c', f'. {self.bashrc}; command -v adb fastboot'], capture_output=True, text=True,
                              env={'PATH': '/usr/bin:/bin', 'HOME': str(self.bashrc.parent)})
        self.assertEqual(done.stdout.split(), [str(folder / 'adb'), str(folder / 'fastboot')])

    def test_a_block_for_another_folder_is_offered_and_rewritten(self):
        self.package('linux', 'platform-tools', {'platform-tools/adb': b'\x7fELFadb', 'platform-tools/fastboot': b'\x7fELFfb'})
        self.service().fix(FakeCtx(), ['platform-tools'])
        self.bashrc.write_text(f"{pcsetup.PATH_BEGIN}\nexport PATH='/old/platform-tools':\"$PATH\"\n{pcsetup.PATH_END}\nexport X=1\n")
        row = self.rows(self.service())['shell']
        self.assertEqual((row['status'], row['fixable']), ('optional', True))
        self.assertIn('another folder', row['detail'])
        self.service().fix(FakeCtx(), ['shell'])
        text = self.bashrc.read_text()
        self.assertNotIn('/old/', text)
        self.assertEqual(text.count(pcsetup.PATH_BEGIN), 1)
        self.assertTrue(text.startswith('export X=1\n\n'))

    def test_fix_installs_platform_tools_from_google(self):
        package = self.package('linux', 'platform-tools', {'platform-tools/adb': b'\x7fELFadb', 'platform-tools/fastboot': b'\x7fELFfb',
                                                           'platform-tools/NOTICE.txt': b'text'})
        service, ctx = self.service(), FakeCtx()
        result = service.fix(ctx, ['platform-tools'])
        self.assertEqual((result['fixed'], result['failed']), (['platform-tools'], {}))
        adb = self.root / 'tools' / 'platform-tools' / package.version / 'platform-tools' / 'adb'
        self.assertEqual(pcsetup.installed_adb(self.root), str(adb))
        self.assertTrue(adb.stat().st_mode & 0o100)
        self.assertFalse((adb.parent / 'NOTICE.txt').stat().st_mode & 0o100)
        row = {r['id']: r for r in result['rows']}['platform-tools']
        self.assertEqual((row['status'], row['trust']), ('ok', 'Google · checksum'))
        self.assertEqual(list((self.root / 'tools' / 'downloads').iterdir()), [])

    def test_a_download_that_differs_is_deleted_and_not_unpacked(self):
        package = self.package('linux', 'platform-tools', {'platform-tools/adb': b'good'})
        tampered = bytearray(self.served[package.url])
        tampered[-1] ^= 1
        self.served[package.url] = bytes(tampered)
        result = self.service().fix(FakeCtx(), ['platform-tools'])
        self.assertIn('does not match the checksum', result['failed']['platform-tools'])
        self.assertFalse((self.root / 'tools' / 'platform-tools').exists())
        self.assertEqual(list((self.root / 'tools' / 'downloads').iterdir()), [])
        self.served[package.url] += b'more'
        self.assertIn('larger than expected', self.service().fix(FakeCtx(), ['platform-tools'])['failed']['platform-tools'])

    def test_a_brax_package_needs_a_valid_brax_signature(self):
        package = self.package('linux', 'spflash', {'SP_Flash_Tool/SPFlashToolV6.sh': b'#!/bin/sh\n'})
        result = self.service().fix(FakeCtx(), ['spflash'])  # no .minisig is served
        self.assertIn('could not be downloaded', result['failed']['spflash'])
        self.served[package.url + '.minisig'] = REAL_SIGNATURE.encode()  # a real signature, of another file
        result = self.service().fix(FakeCtx(), ['spflash'])
        self.assertIn('no valid Brax signature', result['failed']['spflash'])
        self.assertIsNone(pcsetup.installed_spflash(self.root))

    def test_a_signed_package_is_installed_and_found(self):
        package = self.package('linux', 'spflash', {'SP_Flash_Tool/SPFlashToolV6.sh': b'#!/bin/sh\n'})
        self.served[package.url + '.minisig'] = b'signature'
        with mock.patch.object(minisign, 'verify', return_value=f'timestamp:1\tfile:{package.file}\thashed'):
            result = self.service().fix(FakeCtx(), ['spflash'])
        self.assertEqual(result['failed'], {})
        self.assertTrue(pcsetup.installed_spflash(self.root).endswith('SPFlashToolV6.sh'))
        # A valid signature of another file name is refused.
        with mock.patch.object(minisign, 'verify', return_value='timestamp:1\tfile:other.zip\thashed'):
            result = self.service().fix(FakeCtx(), ['spflash'])
        self.assertIn('is for another file', result['failed']['spflash'])

    def test_an_archive_with_a_path_outside_its_folder_is_refused(self):
        self.package('linux', 'platform-tools', {'../evil': b'x'})
        result = self.service().fix(FakeCtx(), ['platform-tools'])
        self.assertIn('outside its folder', result['failed']['platform-tools'])
        self.assertFalse((self.root / 'tools' / 'evil').exists())

    def test_fix_udev_asks_once_for_administrator_rights(self):
        result = self.service().fix(FakeCtx(), ['udev'])
        self.assertEqual(result['fixed'], ['udev'])
        command = self.commands[0]
        self.assertEqual(command[:3], ['pkexec', '/bin/sh', '-c'])
        self.assertEqual(command[-2:], [str(self.rules_source), str(self.rules_target)])
        self.assertEqual({r['id']: r['status'] for r in result['rows']}['udev'], 'ok')

    def test_refused_administrator_rights_change_nothing(self):
        self.pkexec_code = 126
        result = self.service().fix(FakeCtx(), ['udev', 'dialout'])
        self.assertEqual(result['fixed'], [])
        self.assertIn('were not given', result['failed']['udev'])
        self.assertFalse(self.rules_target.exists())

    def test_windows_driver_fix_runs_pnputil_elevated(self):
        self.pnputil = ''
        package = self.package('windows', 'mtk-driver', {'drivers/mediatek/cdc-acm.inf': b'inf', 'README.txt': b'r'})
        self.served[package.url + '.minisig'] = b'signature'
        with mock.patch.object(minisign, 'verify', return_value=f'timestamp:1\tfile:{package.file}\thashed'):
            result = self.service('windows').fix(FakeCtx(), ['mtk-driver'])
        self.assertEqual(result['failed'], {})
        script = next(c for c in self.commands if c[0] == 'powershell')[-1]
        self.assertIn('-Verb RunAs', script)
        self.assertIn('/add-driver', script)
        self.assertIn('*.inf', script)

    def test_fix_refuses_unknown_rows_and_stops_on_cancel(self):
        for ids in (None, [], ['nope'], ['mtk-driver'], 'udev'):
            with self.assertRaises(ValueError):
                self.service().fix(FakeCtx(), ids)
        ctx = FakeCtx()
        ctx.cancelled = True
        with self.assertRaises(JobCancelled):
            self.service().fix(ctx, ['udev'])
        self.assertEqual(self.commands, [])

    def test_job_kind_does_not_lock_recovery(self):
        kinds = pcsetup.job_kinds(self.service())
        self.assertEqual({k: mutating for k, (_, mutating) in kinds.items()}, {'pcsetup.fix': False})


if __name__ == '__main__':
    unittest.main()
