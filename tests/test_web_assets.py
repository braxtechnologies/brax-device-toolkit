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
        for name in ('screens/Backup.js', 'screens/Identity.js', 'screens/Settings.js', 'screens/Logs.js', 'screens/PCSetup.js', 'screens/Install.js', 'screens/RestorePoints.js', 'mock.js', 'store.js',
                     'components/RestartHint.js'):
            source = WEB / 'js' / name
            self.assertTrue(source.is_file(), name)
            with tempfile.TemporaryDirectory() as tmp:
                copy = Path(tmp) / (source.stem + '.mjs')
                copy.write_text(source.read_text(encoding='utf-8'), encoding='utf-8')
                done = subprocess.run([node, '--check', str(copy)], capture_output=True, text=True, timeout=60)
            self.assertEqual(done.returncode, 0, f'{name}: {done.stderr}')

    def test_logs_screen_uses_the_support_api(self):
        logs = (WEB / 'js' / 'screens' / 'Logs.js').read_text(encoding='utf-8')
        mock = (WEB / 'js' / 'mock.js').read_text(encoding='utf-8')
        for needle in ("'support.collect'", "'support_plan'", "'support_pending'", "'support_save'", "'support_discard'",
                       "'open_support'", 'Nothing was uploaded.', 'Mask IMEI and serial except the last 4 characters',
                       'Cancel — safe, nothing is saved'):
            self.assertIn(needle, logs, needle)
        self.assertNotIn('Coming in a later', logs)
        for needle in ("'support.collect'", 'support_plan', 'support_pending', 'support_save', 'support_discard',
                       'open_support'):
            self.assertIn(needle, mock, needle)

    def test_pc_setup_screen_uses_the_pcsetup_api(self):
        screen = (WEB / 'js' / 'screens' / 'PCSetup.js').read_text(encoding='utf-8')
        mock = (WEB / 'js' / 'mock.js').read_text(encoding='utf-8')
        for needle in ("'pcsetup.fix'", "'pcsetup_check'", 'Check everything', 'Fix all', 'asks for administrator rights'):
            self.assertIn(needle, screen, needle)
        for needle in ("'pcsetup.fix'", 'pcsetup_check'):
            self.assertIn(needle, mock, needle)
        self.assertIn("module: 'PCSetup.js'", (WEB / 'js' / 'routes.js').read_text(encoding='utf-8'))

    def test_install_screen_uses_the_install_api(self):
        screen = (WEB / 'js' / 'screens' / 'Install.js').read_text(encoding='utf-8')
        mock = (WEB / 'js' / 'mock.js').read_text(encoding='utf-8')
        for needle in ("'install.download'", "'install.prepare'", "'install.run'", "'install_catalog'", "'install_review'",
                       "'pick_package'", 'review.confirm_word', 'Do not unplug the phone or close the app.',
                       'Cancel — nothing is written yet', 'The install cannot start yet.', 'It cannot be cancelled now.', 'Keep my data', 'Erase my data'):
            self.assertIn(needle, screen, needle)
        for needle in ("'install.download'", "'install.prepare'", "'install.run'", 'install_catalog', 'install_review'):
            self.assertIn(needle, mock, needle)
        self.assertIn("module: 'Install.js'", (WEB / 'js' / 'routes.js').read_text(encoding='utf-8'))
        # The step names the screen shows are the ones the service reports.
        from brax_snwriter.app.services import install
        for step in install.PREPARE_STEPS + install.INSTALL_STEPS:
            self.assertIn(f"'{step}'", screen, step)

    def test_phone_screens_and_app_icon_are_bundled(self):
        css = (WEB / 'styles' / 'chrome.css').read_text(encoding='utf-8')
        panel = (WEB / 'js' / 'components' / 'DevicePanel.js').read_text(encoding='utf-8')
        for family in ('iodeos', 'ubuntu-touch'):
            image = WEB / 'img' / f'phone-{family}.webp'
            self.assertTrue(image.is_file() and image.stat().st_size < 20000, image)
            self.assertIn(f'.phone.os-{family}:not(.offp)::before', css)
            self.assertIn(f"'{family}'", panel)
        assets = WEB.parents[1] / 'assets'
        for name in ('app-icon.svg', 'app-icon.png', 'app-icon.ico'):
            self.assertTrue((assets / name).is_file(), name)

    def test_restore_points_use_the_rollback_api(self):
        screen = (WEB / 'js' / 'screens' / 'RestorePoints.js').read_text(encoding='utf-8')
        mock = (WEB / 'js' / 'mock.js').read_text(encoding='utf-8')
        for needle in ("'restore_points'", "'data_restore_plan'", "'records.data_restore'", 'Go back to a backup',
                       'Restore my files', 'Open Install OS'):
            self.assertIn(needle, screen, needle)
        for needle in ('restore_points', 'data_restore_plan', "'records.data_restore'"):
            self.assertIn(needle, mock, needle)
        self.assertIn('<${RestorePoints}', (WEB / 'js' / 'screens' / 'Backup.js').read_text(encoding='utf-8'))
        from brax_snwriter.app.services import userdata
        for step in userdata.RESTORE_STEPS:
            self.assertIn(f"'{step}'", screen, step)

    def test_backup_screen_uses_the_dump_api(self):
        backup = (WEB / 'js' / 'screens' / 'Backup.js').read_text(encoding='utf-8')
        for needle in ("'records.dump'", "'pick_package'", "'dump_inspect_package'", "'dump_support'",
                       'awaiting_restart', "'not_available'", 'Use an SP Flash package instead…', 'Use the built-in files',
                       "'records.image'", "'records.data'", 'Device image backup', 'Full backup',
                       'Writing this backup back to a phone is not in this build.',
                       'Factory partitions backup', 'Factory partitions',
                       'Reads the identity over USB debugging; the phone does not restart.',
                       'Nothing was saved as a verified backup. Partial files are in the dump folder.',
                       'job.restart_requested', 'job.record_dir', 'identity_check', "'bt_mac_matched'",
                       "'single_phone'", 'Only this phone may be connected.'):
            self.assertIn(needle, backup, needle)
        # A My data backup is no longer started from this screen; saved ones still show and restore.
        for gone in ('DataCard', "'data_support'", "start('records.data'"):
            self.assertNotIn(gone, backup, gone)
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

    def test_restore_screen_restores_the_identity_on_its_own(self):
        points = (WEB / 'js' / 'screens' / 'RestorePoints.js').read_text(encoding='utf-8')
        backup = (WEB / 'js' / 'screens' / 'Backup.js').read_text()
        self.assertIn("main.scrollTo({ top: 0", backup)
        # The full backup (Ubuntu Touch): the passcode travels only as a job parameter from a password field.
        dialog = (WEB / 'js' / 'components' / 'ConfirmDialog.js').read_text()
        self.assertIn('type="password"', dialog)
        self.assertIn('onConfirm(secret ? hidden : undefined)', dialog)
        for needle in ("'records.full'", "'full_support'", 'FullCard', "start('records.full', { passcode })", 'secret=${PASSCODE}'):
            self.assertIn(needle, backup, needle)
        mock_js = (WEB / 'js' / 'mock.js').read_text()
        for needle in ("'records.full_restore'", "'full_restore_plan'", 'Restore everything…', 'FULL_STEPS', 'passcode, typed: chosen.confirm_word'):
            self.assertIn(needle, points, needle)
        for needle in ("'records.full': full", "'records.full_restore': fullRestore", 'full_support:', 'full_restore_plan:'):
            self.assertIn(needle, mock_js, needle)
        from brax_snwriter.app.services import fulldata
        for step in (*fulldata.STEPS, *fulldata.RESTORE_STEPS):
            self.assertIn(f"'{step}'", backup + points, step)
        for needle in ("const IDENTITY = 'restore.identity'", 'Restore the identity…', "bridge.call('identity_restore_review'",
                       'typed: review.confirm_word', 'IdentityJob', 'Open Write Identity', 'works=${false}'):
            self.assertIn(needle, points, needle)
        steps = re.search(r"const IDENTITY_STEPS = \[([^\]]*)\]", points).group(1)
        from brax_snwriter.app.services.install import IDENTITY_STEPS
        self.assertEqual([s.strip().strip("'") for s in steps.split(',')], list(IDENTITY_STEPS))
        mock_js = (WEB / 'js' / 'mock.js').read_text(encoding='utf-8')
        self.assertIn("'restore.identity': identityRestore", mock_js)
        self.assertIn('identity_restore_review:', mock_js)

    def test_restore_screen_hands_a_device_image_to_install(self):
        points = (WEB / 'js' / 'screens' / 'RestorePoints.js').read_text(encoding='utf-8')
        self.assertIn('Restore the device image…', points)
        self.assertIn('install_restore: { record: point.image.id', points)
        self.assertNotIn('writing an image back is not in this build', points)
        install = (WEB / 'js' / 'screens' / 'Install.js').read_text(encoding='utf-8')
        for needle in ('s.install_restore', "restore ? restore.record : null", 'backup: review.restore ? review.restore.id : null',
                       'From your backup', 'Leave restore', 'Built into the app', '`backup:${restore.record}`'):
            self.assertIn(needle, install, needle)
        mock = (WEB / 'js' / 'mock.js').read_text(encoding='utf-8')
        self.assertIn('function restoreReview', mock)
        self.assertIn("confirm_word: 'RESTORE'", mock)

    def test_iodeos_identity_page_says_how_to_restore_or_change_it(self):
        identity = (WEB / 'js' / 'screens' / 'Identity.js').read_text(encoding='utf-8')
        for needle in ('If the identity must be restored or changed', 'Install Ubuntu Touch on this phone',
                       'restore your identity backup in Backup & Restore', 'Install iodéOS again',
                       '<${RouteLink} to="install"'):
            self.assertIn(needle, identity, needle)

    def test_a_restart_into_service_mode_is_confirmed_first(self):
        identity = (WEB / 'js' / 'screens' / 'Identity.js').read_text(encoding='utf-8')
        self.assertIn('onPrepare=${() => setConfirmPrepare(true)}', identity)
        self.assertIn('Restart this phone into service mode?', identity)
        backup = (WEB / 'js' / 'screens' / 'Backup.js').read_text(encoding='utf-8')
        self.assertIn("support.method === 'meta' ? setConfirmIdentity(true)", backup)
        self.assertIn('Restart this phone to back up its identity?', backup)

    def test_settings_screen_and_banner_show_toolkit_updates(self):
        settings = (WEB / 'js' / 'screens' / 'Settings.js').read_text(encoding='utf-8')
        for needle in ('Toolkit updates', 'update_check', 'update_restart', 'auto_update', 'Nothing is sent.',
                       'cannot replace itself'):
            self.assertIn(needle, settings, needle)
        app = (WEB / 'js' / 'app.js').read_text(encoding='utf-8')
        self.assertIn('UpdateBanner', app)
        self.assertIn("update.status !== 'installed'", app)
        mock = (WEB / 'js' / 'mock.js').read_text(encoding='utf-8')
        for method in ('update_state', 'update_check', 'update_restart'):
            self.assertIn(method, mock, method)
        self.assertIn("bridge.on('update'", (WEB / 'js' / 'store.js').read_text(encoding='utf-8'))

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
