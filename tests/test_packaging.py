"""Packaging smoke tests: the notices the Windows build ships, and that the real window stack imports."""
import importlib.util
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def load_collect_licenses():
    spec = importlib.util.spec_from_file_location('collect_licenses', ROOT / 'tools' / 'collect_licenses.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class CollectLicensesTests(unittest.TestCase):
    def test_windows_build_lists_every_bundled_dependency(self):
        tool = load_collect_licenses()
        self.assertTrue({'pyserial', 'pywebview', 'pythonnet', 'clr_loader', 'bottle', 'proxy_tools',
                         'typing_extensions', 'pyinstaller'} <= set(tool.WINDOWS_PACKAGES))
        self.assertNotIn('tk', ' '.join(tool.WINDOWS_PACKAGES).lower())

    def test_linux_build_lists_the_qt_binding_and_ships_its_notices(self):
        tool = load_collect_licenses()
        self.assertTrue({'pyserial', 'pywebview', 'qtpy', 'pyinstaller'} <= set(tool.LINUX_PACKAGES))
        self.assertEqual(set(tool.QT_PACKAGES), {'PySide6', 'shiboken6'})
        for name in tool.QT_NOTICES:
            self.assertTrue((ROOT / 'licenses' / name).is_file(), name)
        self.assertIn('LGPL', (ROOT / 'licenses' / 'pyside6-qt-NOTICE.txt').read_text(encoding='utf-8'))
        installed = [n for n in ('pyserial', 'pywebview', 'qtpy') if tool.installed(n)]
        if 'pywebview' not in installed:
            self.skipTest('pywebview is not installed')
        with tempfile.TemporaryDirectory() as tmp:
            tool.collect(Path(tmp), installed, tool.QT_NOTICES)
            names = {p.name for p in Path(tmp).iterdir()}
        self.assertTrue(set(tool.QT_NOTICES) <= names)
        self.assertNotIn('webview2-NOTICE.txt', names)

    def test_windows_downloads_verify_through_the_windows_certificate_store(self):
        text = (ROOT / 'requirements.txt').read_text(encoding='utf-8')
        self.assertIn('truststore==0.10.5; sys_platform == "win32"', text)
        self.assertIn('truststore', load_collect_licenses().WINDOWS_PACKAGES)
        self.assertIn('truststore.inject_into_ssl()',
                      (ROOT / 'brax_snwriter' / 'app' / 'window.py').read_text(encoding='utf-8'))

    def test_jenkins_pipeline_builds_signs_and_publishes_only_on_request(self):
        text = (ROOT / 'jenkins' / 'build.pipeline').read_text(encoding='utf-8')
        for needle in ("name: 'PUBLISH_ARTIFACTS',\n            defaultValue: false", './linux/build-appimage.sh dist',
                       "credentialsId: 'brax_minisign_key'", "credentialsId: 'download-server-ssh'",
                       'when { expression { params.PUBLISH_ARTIFACTS } }', 'unittest discover -s tests',
                       'the published package differs from the built one'):
            self.assertIn(needle, text, needle)
        self.assertIn('docker build -t brax-toolkit-build:ci jenkins', text)
        self.assertIn('FROM python:3.12-bookworm', (ROOT / 'jenkins' / 'Dockerfile').read_text(encoding='utf-8'))
        self.assertNotIn('sshpass -p', text)       # the password is never put on a command line

    def test_linux_requirements_use_the_lgpl_binding(self):
        text = (ROOT / 'requirements.txt').read_text(encoding='utf-8')
        self.assertIn('PySide6', text)
        self.assertNotIn('PyQt', text)

    def test_collects_notices_and_fallbacks_without_tk(self):
        tool = load_collect_licenses()
        installed = [name for name in ('pyserial', 'pywebview', 'bottle', 'proxy_tools', 'typing_extensions')
                     if tool.installed(name)]
        if 'pywebview' not in installed:
            self.skipTest('pywebview is not installed')
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            tool.collect(out, installed)
            names = {p.relative_to(out).as_posix() for p in out.rglob('*') if p.is_file()}
        self.assertIn('Python-LICENSE.txt', names)
        self.assertIn('webview2-NOTICE.txt', names)
        self.assertTrue(any(n.startswith('pywebview/') for n in names), names)
        if 'proxy_tools' in installed:
            self.assertTrue(any(n.startswith('proxy_tools') for n in names), names)
        self.assertFalse(any('tcl' in n.lower() or n.lower().startswith('tk') for n in names), names)

    def test_missing_notice_fails_the_build(self):
        tool = load_collect_licenses()
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(RuntimeError, 'not installed'):
                tool.collect(Path(tmp), ['no-such-package-brax'])


class RealWindowStackTests(unittest.TestCase):
    """Imports pywebview and builds the real services and Api, as a packaged app start does."""

    def test_webview_imports_and_real_api_builds(self):
        try:
            import webview  # noqa: F401
        except Exception as exc:  # noqa: BLE001 - any import failure means the GUI stack is absent here
            self.skipTest(f'pywebview is not importable: {exc}')
        if sys.platform.startswith('linux'):
            if not (os.environ.get('DISPLAY') or os.environ.get('WAYLAND_DISPLAY')):
                self.skipTest('no display for Qt')
            try:
                import webview.platforms.qt  # noqa: F401 - the backend window.main uses on Linux
            except Exception as exc:  # noqa: BLE001
                self.skipTest(f'Qt backend not available: {exc}')
        from brax_snwriter.app import window
        from brax_snwriter.app.api import Api
        from brax_snwriter.app.bus import EventBus
        from brax_snwriter.app.services_factory import build_real
        self.assertTrue(window.INDEX.is_file())
        with tempfile.TemporaryDirectory() as tmp:
            bus = EventBus()
            api = Api(build_real(bus, Path(tmp)), bus, Path(tmp))
            state = api.get_state()
        self.assertFalse(state['app']['simulated'])
        self.assertEqual(state['job'], None)


if __name__ == '__main__':
    unittest.main()
