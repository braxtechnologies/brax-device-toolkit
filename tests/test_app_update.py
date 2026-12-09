"""Toolkit updates: finding a newer version, checking its signature and replacing the running package."""
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from brax_snwriter import minisign
from brax_snwriter.app import settings
from brax_snwriter.app.services import update

NAME = 'brax-device-toolkit-{}-linux-x86_64.AppImage'
NEW = b'\x7fELF' + b'new package' * 100


def listing(versions, files=True):
    def index(url):
        if url == update.FOLDER:
            return [{'name': v, 'path_type': 'Dir'} for v in versions] + [{'name': 'README', 'path_type': 'File'}]
        version = url[len(update.FOLDER):].strip('/')
        if not files:
            return []
        return [{'name': NAME.format(version), 'path_type': 'File', 'size': len(NEW)},
                {'name': NAME.format(version) + '.minisig', 'path_type': 'File', 'size': 300}]
    return index


class VersionTests(unittest.TestCase):
    def test_versions_sort_with_pre_releases_before_the_release(self):
        order = ['0.1.0a2', '0.1.0b1', '0.1.0b2', '0.1.0rc1', '0.1.0', '0.1.1b1', '0.2.0', '1.0.0']
        keys = [update.parse_version(v) for v in order]
        self.assertEqual(keys, sorted(keys))
        self.assertEqual(len(set(keys)), len(keys))

    def test_other_names_are_not_versions(self):
        for name in ('latest', '0.1', '0.1.0-beta', '../0.1.0', '0.1.0b', 'v0.1.0'):
            self.assertIsNone(update.parse_version(name), name)

    def test_only_a_writable_appimage_can_replace_itself(self):
        with tempfile.TemporaryDirectory() as tmp:
            package = Path(tmp) / 'toolkit.AppImage'
            package.write_bytes(b'x')
            self.assertEqual(update.running_package({'APPIMAGE': str(package)}), package)
            self.assertIsNone(update.running_package({}))
            self.assertIsNone(update.running_package({'APPIMAGE': str(Path(tmp) / 'missing')}))


class UpdateTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / 'data'
        self.root.mkdir()
        self.package = Path(tmp.name) / 'toolkit.AppImage'
        self.package.write_bytes(b'old package')
        self.package.chmod(0o755)
        self.events = []
        self.busy = []
        self.comment = 'Brax Device Toolkit 0.1.1 (abc123), signed by Brax Technologies'
        verify = mock.patch.object(minisign, 'verify', side_effect=lambda key, text, digest: self.signed(key, text))
        verify.start()
        self.addCleanup(verify.stop)

    def signed(self, key, text):
        self.assertEqual(key, update.BRAX_KEY)
        if text != 'good signature':
            raise minisign.SignatureError('The signature does not match the file.')
        return self.comment

    def service(self, versions=('0.1.0b1', '0.1.1'), *, current='0.1.0b1', package=True, content=NEW,
                signature='good signature', files=True):
        def download(url, target, size, progress):
            self.assertEqual(url, update.FOLDER + '0.1.1/' + NAME.format('0.1.1'))
            Path(target).write_bytes(content)
            progress(len(content), size)

        def sleep(seconds):
            self.busy.pop()

        return update.UpdateService(
            self.root, busy=lambda: bool(self.busy), emit=self.events.append, current=current,
            package=(lambda: self.package) if package else (lambda: None), index=listing(versions, files),
            download=download, signature=lambda url: signature, sleep=sleep)

    def statuses(self):
        seen = []
        for event in self.events:
            if not seen or seen[-1] != event['status']:
                seen.append(event['status'])
        return seen

    def test_a_newer_signed_version_replaces_the_running_package(self):
        state = self.service().run()
        self.assertEqual(state['status'], 'installed')
        self.assertEqual(state['latest'], '0.1.1')
        self.assertIn('used the next time the toolkit starts', state['message'])
        self.assertEqual(self.package.read_bytes(), NEW)
        self.assertEqual(self.package.stat().st_mode & 0o777, 0o755)
        self.assertEqual((self.root / 'updates' / 'previous-0.1.0b1.AppImage').read_bytes(), b'old package')
        self.assertEqual(self.statuses(), ['checking', 'downloading', 'installed'])
        self.assertEqual([p.name for p in self.package.parent.glob('*.new')], [])
        self.assertEqual(list((self.root / 'updates').glob('*.part')), [])

    def test_nothing_newer_changes_nothing(self):
        for versions in (('0.1.0b1',), ('0.1.0a1', 'junk'), ()):
            state = self.service(versions).run()
            self.assertEqual(state['status'], 'current', versions)
            self.assertEqual(self.package.read_bytes(), b'old package')

    def test_an_older_version_on_the_page_is_never_installed(self):
        state = self.service(('0.1.1',), current='0.2.0').run()
        self.assertEqual(state['status'], 'current')
        self.assertEqual(self.package.read_bytes(), b'old package')

    def test_a_wrong_signature_is_refused_and_the_download_removed(self):
        state = self.service(signature='forged').run()
        self.assertEqual(state['status'], 'error')
        self.assertIn('Nothing was changed', state['message'])
        self.assertEqual(self.package.read_bytes(), b'old package')
        self.assertEqual(list((self.root / 'updates').iterdir()), [])

    def test_a_brax_signature_for_another_file_or_version_is_refused(self):
        for comment in ('timestamp:1 file:iode-7.10-brax3-spflash.zip', 'Brax Device Toolkit 0.1.0b1 (abc), signed',
                        'Brax Device Toolkit 0.1.10 (abc), signed'):
            self.comment = comment
            state = self.service().run()
            self.assertEqual(state['status'], 'error', comment)
            self.assertIn('another file or version', state['message'])
            self.assertEqual(self.package.read_bytes(), b'old package')

    def test_a_download_that_is_not_a_linux_package_is_refused(self):
        state = self.service(content=b'<html>not a package</html>').run()
        self.assertEqual(state['status'], 'error')
        self.assertEqual(self.package.read_bytes(), b'old package')

    def test_automatic_updates_off_only_reports_the_new_version(self):
        settings.save(self.root, {**settings.load(self.root), 'auto_update': False})
        state = self.service().run()
        self.assertEqual(state['status'], 'available')
        self.assertFalse(state['auto'])
        self.assertEqual(self.package.read_bytes(), b'old package')

    def test_a_copy_that_cannot_replace_itself_only_reports_the_new_version(self):
        state = self.service(package=False).run()
        self.assertEqual(state['status'], 'available')
        self.assertFalse(state['can_install'])
        self.assertIn('cannot replace itself', state['message'])

    def test_a_version_without_a_package_for_this_pc_is_only_reported(self):
        state = self.service(files=False).run()
        self.assertEqual(state['status'], 'available')
        self.assertEqual(self.package.read_bytes(), b'old package')

    def test_the_package_is_not_replaced_while_an_operation_runs(self):
        self.busy = [1, 1]
        state = self.service().run()
        self.assertEqual(state['status'], 'installed')
        self.assertEqual(self.statuses(), ['checking', 'downloading', 'waiting', 'installed'])

    def test_a_toolkit_folder_that_does_not_exist_yet_means_nothing_newer(self):
        service = self.service()
        service._index = mock.Mock(side_effect=ValueError('Catalog directory unavailable'))
        self.assertEqual(service.run()['status'], 'current')

    def test_an_unreadable_downloads_page_is_reported_and_changes_nothing(self):
        service = self.service()
        service._index = mock.Mock(side_effect=OSError('no network'))
        state = service.run()
        self.assertEqual(state['status'], 'error')
        self.assertIn('could not be read', state['message'])
        self.assertEqual(self.package.read_bytes(), b'old package')

    def test_restart_is_refused_before_an_install_and_while_an_operation_runs(self):
        service = self.service()
        with self.assertRaises(update.UpdateError):
            service.restart(lambda: None)
        service.run()
        self.busy = [1]
        with self.assertRaises(update.UpdateError):
            service.restart(lambda: None)

    def test_restart_starts_the_new_package_and_closes_the_window(self):
        service = self.service()
        service.run()
        closed = []
        with mock.patch.object(update.subprocess, 'Popen') as popen, \
                mock.patch.dict(update.os.environ, {'APPIMAGE': 'x', 'APPDIR': '/tmp/.mount', 'LD_LIBRARY_PATH': '/tmp/.mount',
                                                   'LD_LIBRARY_PATH_ORIG': '/opt/lib'}):
            service.restart(lambda: closed.append(True))
        self.assertEqual(popen.call_args.args[0], [str(self.package)])
        env = popen.call_args.kwargs['env']
        self.assertNotIn('APPIMAGE', env)
        self.assertNotIn('APPDIR', env)
        self.assertEqual(env['LD_LIBRARY_PATH'], '/opt/lib')
        self.assertEqual(closed, [True])


if __name__ == '__main__':
    unittest.main()
