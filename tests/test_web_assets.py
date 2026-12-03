import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

WEB = Path(__file__).resolve().parents[1] / 'brax_snwriter' / 'app' / 'web'
IMPORT_RE = re.compile(r"""(?:\b(?:import|export)\b[^'"]*?\bfrom\s*|\bimport\s*\(?\s*)['"]([^'"]+)['"]""")
PAGE_ASSET_RE = re.compile(r"""<(?:script[^>]*\bsrc|link[^>]*\bhref)=['"]([^'"]+)['"]""")
TEXT_SUFFIXES = {'.html', '.js', '.mjs', '.css', '.json', '.txt', '.md'}
# XML namespace identifiers Preact needs to create SVG/MathML elements; nothing is fetched from them.
NAMESPACE_URIS = (
    'http://www.w3.org/2000/svg',
    'http://www.w3.org/1998/Math/MathML',
    'http://www.w3.org/1999/xhtml',
)
ROUTE_MODULE_RE = re.compile(r"""module:\s*'([^']+)'""")


def is_licence(path):
    name = path.name.lower()
    return 'licen' in name or name.startswith('ofl')


class WebAssetsTests(unittest.TestCase):
    def test_every_import_resolves(self):
        sources = sorted(WEB.glob('js/**/*.js')) + sorted(WEB.glob('vendor/*.mjs'))
        self.assertTrue(sources, 'no JS sources found')
        checked = 0
        for source in sources:
            for spec in IMPORT_RE.findall(source.read_text(encoding='utf-8')):
                self.assertRegex(spec, r'^\.{1,2}/', f'{source.relative_to(WEB)} has a bare import {spec}')
                target = (source.parent / spec).resolve()
                self.assertTrue(target.is_file(), f'{source.relative_to(WEB)} imports missing {spec}')
                checked += 1
        index = WEB / 'index.html'
        for spec in PAGE_ASSET_RE.findall(index.read_text(encoding='utf-8')):
            self.assertTrue((WEB / spec).resolve().is_file(), f'index.html loads missing {spec}')
            checked += 1
        self.assertGreater(checked, 0)

    def test_no_remote_urls(self):
        for path in sorted(WEB.rglob('*')):
            if not path.is_file() or path.suffix not in TEXT_SUFFIXES or is_licence(path):
                continue
            text = path.read_text(encoding='utf-8')
            for uri in NAMESPACE_URIS:
                text = text.replace(uri, '')
            match = re.search(r'https?://\S{0,60}', text)
            self.assertIsNone(match, f'remote URL in {path.relative_to(WEB)}: {match and match.group()}')

    def test_every_route_has_a_screen(self):
        modules = ROUTE_MODULE_RE.findall((WEB / 'js' / 'routes.js').read_text(encoding='utf-8'))
        self.assertEqual(len(modules), 9)
        for module in modules:
            self.assertTrue((WEB / 'js' / 'screens' / module).is_file(), module)

    def test_all_routes_have_screens(self):
        # Every SideNav route (and the recovery route) renders a real screen that app.js imports,
        # and the device state screens app.js shows before a device task exist.
        app = (WEB / 'js' / 'app.js').read_text(encoding='utf-8')
        modules = ROUTE_MODULE_RE.findall((WEB / 'js' / 'routes.js').read_text(encoding='utf-8'))
        self.assertIn('states/Recovery.js', modules)
        for module in modules:
            self.assertNotEqual(module, 'Placeholder.js')
            self.assertTrue((WEB / 'js' / 'screens' / module).is_file(), module)
            self.assertIn(f"'./screens/{module}'", app, module)
        for name in ('FirstRun', 'Home', 'Logs', 'Settings'):
            self.assertTrue((WEB / 'js' / 'screens' / f'{name}.js').is_file(), name)
        for name in ('NoDevice', 'ChipOnly', 'WrongMode', 'Unsupported', 'Recovery'):
            self.assertTrue((WEB / 'js' / 'screens' / 'states' / f'{name}.js').is_file(), name)
            self.assertIn(f"'./screens/states/{name}.js'", app, name)

    def test_changed_modules_parse(self):
        # The modules changed for the iodéOS identity backup and the factory partitions backup parse
        # as ES modules (node --check), when node is installed.
        node = shutil.which('node')
        if not node:
            self.skipTest('node is not installed')
        for name in ('screens/Backup.js', 'screens/Identity.js', 'screens/Settings.js', 'mock.js', 'store.js',
                     'components/RestartHint.js'):
            source = WEB / 'js' / name
            self.assertTrue(source.is_file(), name)
            with tempfile.TemporaryDirectory() as tmp:
                copy = Path(tmp) / (source.stem + '.mjs')
                copy.write_text(source.read_text(encoding='utf-8'), encoding='utf-8')
                done = subprocess.run([node, '--check', str(copy)], capture_output=True, text=True, timeout=60)
            self.assertEqual(done.returncode, 0, f'{name}: {done.stderr}')

    def test_backup_screen_uses_the_dump_api(self):
        backup = (WEB / 'js' / 'screens' / 'Backup.js').read_text(encoding='utf-8')
        for needle in ("'records.dump'", "'pick_package'", "'dump_inspect_package'", "'dump_support'",
                       'awaiting_restart', "'not_available'", 'Choose SP Flash package…',
                       'Factory partitions backup', 'Factory partitions',
                       'Reads the identity over USB debugging; the phone does not restart.',
                       'Nothing was saved as a verified backup. Partial files are in the dump folder.',
                       'job.restart_requested', 'job.record_dir', 'identity_check', "'bt_mac_matched'",
                       "'single_phone'", 'Only this phone may be connected.'):
            self.assertIn(needle, backup, needle)
        # The Power hint after a cancel follows the restart the backend reports, not the step reached.
        self.assertNotIn("at >= 1 ? ' If the phone does not restart", backup)
        for step in ('Prepare SP Flash Tool', 'Restart to download mode', 'Read partitions', 'Verify & save',
                     'Back to normal'):
            self.assertIn(f"'{step}'", backup, step)

    def test_restart_hint_has_no_made_up_download_countdown(self):
        hint = (WEB / 'js' / 'components' / 'RestartHint.js').read_text(encoding='utf-8')
        self.assertNotIn('download: 180', hint)
        self.assertIn("mode === 'download'", hint)

    def test_restart_hint_offers_unlock_or_power_and_counts_down_to_the_deadline(self):
        hint = (WEB / 'js' / 'components' / 'RestartHint.js').read_text(encoding='utf-8')
        self.assertIn('job.awaiting_unlock', hint)
        self.assertIn("Unlock the phone's screen and it restarts by itself, or hold Power to restart it now.", hint)
        self.assertIn('job.restart_deadline', hint)
        self.assertIn("typeof job.restart_deadline === 'number'", hint)  # no deadline, no countdown
        self.assertNotIn('SERVICE_SECONDS', hint)                         # no fixed 120 s guess
        for name in ('Backup.js', 'Identity.js'):
            screen = (WEB / 'js' / 'screens' / name).read_text(encoding='utf-8')
            self.assertIn('job.awaiting_restart || job.awaiting_unlock', screen, name)

    def test_store_documents_awaiting_unlock_and_the_deadline(self):
        store = (WEB / 'js' / 'store.js').read_text(encoding='utf-8')
        self.assertIn('awaiting_unlock', store)
        self.assertIn('restart_deadline', store)

    def test_mock_scripts_the_automatic_ubuntu_touch_restart(self):
        mock = (WEB / 'js' / 'mock.js').read_text(encoding='utf-8')
        for needle in ('awaiting_unlock: false', 'restart_deadline: null', 'ctx.unlock(true, deadline(window))',
                       'ctx.unlock(false)', 'state.job.awaiting_unlock = false', 'state.job.restart_deadline = null',
                       'ctx.restart(true, deadline(META_WINDOW))', 'autoRestart(ctx, CONNECT_TIMEOUT)',
                       "Unlock the phone's screen and it restarts by itself, or hold Power to restart it now.",
                       'Restarting the phone (simulated)'):
            self.assertIn(needle, mock, needle)

    def test_store_documents_the_dump_job_fields(self):
        store = (WEB / 'js' / 'store.js').read_text(encoding='utf-8')
        for field in ('restart_requested', 'record_dir'):
            self.assertIn(field, store, field)

    def test_identity_screen_branches_on_adb(self):
        identity = (WEB / 'js' / 'screens' / 'Identity.js').read_text(encoding='utf-8')
        self.assertIn("method === 'adb'", identity)
        self.assertIn('Identity on iodéOS (read-only)', identity)
        self.assertIn('Read identity now', identity)
        self.assertIn('Writing identity is not available on iodéOS: it has no service mode. Keep this backup safe.',
                      identity)

    def test_settings_screen_sets_the_spflash_folder(self):
        settings = (WEB / 'js' / 'screens' / 'Settings.js').read_text(encoding='utf-8')
        self.assertIn('spflash', settings)
        self.assertIn('spflash_tool', settings)
        self.assertIn('SP Flash Tool folder', settings)
        self.assertIn('Detected:', settings)

    def test_mock_supports_the_dump_api(self):
        mock = (WEB / 'js' / 'mock.js').read_text(encoding='utf-8')
        for method in ('dump_support', 'dump_inspect_package', 'pick_package', 'start_job', 'cancel_job',
                       'records_list', 'records_restore_plan'):
            self.assertRegex(mock, rf'\b{method}: async', method)
        for needle in ("'records.dump'", "method: 'adb'", 'D8:3E:EF:00:00:23', 'D8:3E:EF:00:00:B3', 'spflash_tool',
                       'restart_requested', 'record_dir', 'identity_check',
                       'Unplug every other phone before this backup: SP Flash reads the first phone that enters '
                       'download mode.'):
            self.assertIn(needle, mock, needle)

    def test_fonts_are_open(self):
        css = (WEB / 'styles' / 'toolkit.css').read_text(encoding='utf-8')
        self.assertNotIn('Kinetika', css)
        self.assertNotIn('Etica', css)
        for font in ('InterTight-SemiBold.woff2', 'JetBrainsMono-Regular.woff2'):
            self.assertTrue((WEB / 'styles' / 'fonts' / font).is_file(), font)


if __name__ == '__main__':
    unittest.main()
