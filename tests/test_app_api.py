import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from brax_snwriter import platform_support
from brax_snwriter.app import mock, settings
from brax_snwriter.app.api import Api, ApiError, Services
from brax_snwriter.app.bus import EventBus
from brax_snwriter.app.services import dump as dump_service


def setUpModule():
    # Ubuntu Touch identity is refused up front on Windows in this beta (services/meta.platform_refusal).
    # These tests exercise the Linux flow, so they run it as on Linux on every CI platform.
    patcher = patch.object(platform_support, 'IS_WINDOWS', False)
    patcher.start()
    unittest.addModuleCleanup(patcher.stop)


def rises(jobs, flag):
    """How often a job flag went from unset to set across job events."""
    values = [bool(e.get(flag)) for e in jobs]
    return sum(1 for before, now in zip([False] + values, values) if now and not before)


class FakeWindow:
    def __init__(self):
        self.calls = []

    def evaluate_js(self, script):
        self.calls.append(script)


class AppApiTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.bus = EventBus()
        self.api = Api(mock.build_services(self.bus, self.root, step_seconds=0.01), self.bus, self.root)

    def test_emit_buffers_until_attached(self):
        bus = EventBus()
        bus.emit({'type': 'a'})
        bus.emit({'type': 'b'})
        window = FakeWindow()
        bus.attach(window)
        bus.emit({'type': 'c'})
        self.assertEqual(window.calls, ['window.__bx_event({"type": "a", "seq": 1})',
                                        'window.__bx_event({"type": "b", "seq": 2})',
                                        'window.__bx_event({"type": "c", "seq": 3})'])
        self.assertEqual([e['type'] for e in bus.history()], ['a', 'b', 'c'])

    def test_get_state_shape(self):
        state = self.api.get_state()
        self.assertEqual(set(state), {'app', 'device', 'devices', 'adb_error', 'job', 'recovery', 'pending_verify',
                                      'spflash_tool'})
        self.assertEqual(state['device']['serial'], 'BX3TEST000000001')
        self.assertEqual(state['app']['theme'], 'light')
        self.assertTrue(state['app']['simulated'])  # --mock: the UI shows the preview banner
        self.assertFalse(Api(Services(), self.bus, self.root).get_state()['app']['simulated'])

    def test_get_state_without_services(self):
        state = Api(Services(), self.bus, self.root).get_state()
        self.assertEqual((state['device'], state['devices'], state['job'], state['recovery']),
                         (None, [], None, None))

    def test_missing_service_is_not_available(self):
        with self.assertRaises(ApiError) as ctx:
            Api(Services(), self.bus, self.root).start_job('read_info', {})
        self.assertEqual(ctx.exception.code, 'not_available')

    def test_set_theme_rejects_unknown(self):
        with self.assertRaises(ApiError) as ctx:
            self.api.set_theme('blue')
        self.assertEqual(ctx.exception.code, 'invalid_theme')

    def test_set_theme_persists(self):
        self.api.set_theme('dark')
        self.assertEqual(settings.load(self.root)['theme'], 'dark')
        self.assertEqual(self.api.get_state()['app']['theme'], 'dark')

    def test_unknown_job_kind(self):
        with self.assertRaises(ApiError) as ctx:
            self.api.start_job('nope', {})
        self.assertEqual(ctx.exception.code, 'unknown_job')

    def test_activity_returns_entries(self):
        entries = self.api.activity(1)
        self.assertEqual(len(entries), 1)
        self.assertEqual(set(entries[0]) & {'ts', 'msg', 'level'}, {'ts', 'msg', 'level'})

    def test_mock_job_emits_events_and_finishes(self):
        window = FakeWindow()
        self.bus.attach(window)
        import time
        job_id = self.api.start_job('read_info', {})
        for _ in range(200):
            if self.api.get_state()['job']['state'] != 'running':
                break
            time.sleep(0.01)
        self.assertEqual(self.api.get_state()['job']['id'], job_id)
        self.assertEqual(self.api.get_state()['job']['state'], 'done')

    def test_start_job_rejects_params_that_are_not_an_object(self):
        for params in (['values'], 'WRITE', 3):
            with self.assertRaises(ApiError) as ctx:
                self.api.start_job('flash', params)  # a mutating job: no marker may be written
            self.assertEqual(ctx.exception.code, 'invalid_params')
        self.assertIsNone(self.api.get_state()['job'])
        self.assertIsNone(self.api.get_state()['recovery'])
        self.assertFalse((self.root / 'recovery-required.json').exists())

    def test_second_job_maps_to_busy(self):
        self.api.start_job('read_info', {})
        with self.assertRaises(ApiError) as ctx:
            self.api.start_job('read_info', {})
        self.assertEqual(ctx.exception.code, 'busy')

    def test_cancelled_mutating_mock_job_requires_recovery_then_clears(self):
        import time
        job_id = self.api.start_job('flash', {})
        self.api.cancel_job(job_id)
        for _ in range(200):
            if self.api.get_state()['job']['state'] != 'running':
                break
            time.sleep(0.01)
        self.assertEqual(self.api.get_state()['job']['state'], 'cancelled')
        self.assertIsNotNone(self.api.get_state()['recovery'])
        with self.assertRaises(ApiError) as ctx:
            self.api.start_job('flash', {})
        self.assertEqual(ctx.exception.code, 'recovery_required')
        self.api.clear_recovery('verified by hand')
        self.assertIsNone(self.api.get_state()['recovery'])

    def test_clear_recovery_without_jobs(self):
        with self.assertRaises(ApiError) as ctx:
            Api(Services(), self.bus, self.root).clear_recovery('x')
        self.assertEqual(ctx.exception.code, 'not_available')

    def test_api_error_serialises_with_code_prefix(self):
        # pywebview sends str(exception) as the JS error message; bridge.js parses this form.
        self.assertEqual(str(ApiError('invalid_theme', 'Unknown theme "blue"')),
                         'invalid_theme: Unknown theme "blue"')

    def wait_job(self):
        import time
        for _ in range(300):
            job = self.api.get_state()['job']
            if job['state'] != 'running':
                return job
            time.sleep(0.01)
        raise AssertionError('job did not finish')

    def test_records_support_follows_selected_device(self):
        support = self.api.records_support()
        self.assertEqual((support['supported'], support['method'], support['restore_supported']),
                         (True, 'adb', False))
        self.api.select_device('BX3TEST000000002')
        support = self.api.records_support()
        self.assertEqual((support['supported'], support['method'], support['restore_supported']),
                         (True, 'meta', True))

    def test_mock_iodeos_adb_backup(self):
        self.assertIsNone(self.api.latest_identity('BX3TEST000000001'))
        self.api.start_job('records.backup', {})
        job = self.wait_job()
        self.assertEqual(job['state'], 'done', job['error'])
        self.assertEqual((job['result']['method'], job['result']['normal_confirmed']), ('adb', True))
        steps = [e['step'] for e in self.bus.history() if e['type'] == 'job' and e['step']]
        self.assertEqual(list(dict.fromkeys(steps)), ['Read identity', 'Save backup'])
        self.assertFalse(any(e['awaiting_restart'] for e in self.bus.history() if e['type'] == 'job'))
        latest = self.api.latest_identity('BX3TEST000000001')
        self.assertEqual(latest['values']['Bluetooth MAC'], 'D8:3E:EF:00:00:B3')
        with self.assertRaises(ApiError) as ctx:
            self.api.records_restore_plan(latest['id'], False)
        self.assertIn('Identity restore is not available on iodéOS', ctx.exception.message)

    def test_mock_records_backup_and_restore(self):
        self.api.select_device('BX3TEST000000002')
        before = len(self.api.records_list())
        self.api.start_job('records.backup', {})
        self.assertEqual(self.wait_job()['state'], 'done')
        jobs = [e for e in self.bus.history() if e['type'] == 'job']
        # The simulated Ubuntu Touch phone has ADB on: a short wait for its unlock, then it restarts by itself.
        self.assertEqual(rises(jobs, 'awaiting_unlock'), 1)
        self.assertEqual(rises(jobs, 'awaiting_restart'), 0)
        self.assertFalse(jobs[-1]['awaiting_unlock'])
        self.assertTrue(jobs[-1]['restart_requested'])
        listed = self.api.records_list()
        self.assertEqual((len(listed), listed[0]['serial']), (before + 1, 'BX3TEST000000002'))
        other = next(r['id'] for r in listed if r['serial'] != 'BX3TEST000000002')
        plan = self.api.records_restore_plan(other, True)
        self.assertTrue(plan['needs_legal_ack'])
        params = {'record_id': other, 'include_identity': True, 'legal_ack': True}
        self.api.start_job('records.restore', params)
        refused = self.wait_job()
        self.assertEqual((refused['state'], refused['nothing_written']), ('failed', True))
        self.assertIn('RESTORE', refused['error'])
        mark = len(self.bus.history())
        self.api.start_job('records.restore', dict(params, confirm='RESTORE'))
        self.assertEqual(self.wait_job()['state'], 'done')
        self.assertIsNone(self.api.get_state()['recovery'])
        jobs = [e for e in self.bus.history()[mark:] if e['type'] == 'job']
        # Into service mode by itself; for the check after the write it is restarted by hand.
        self.assertEqual((rises(jobs, 'awaiting_unlock'), rises(jobs, 'awaiting_restart')), (1, 1))

    def test_records_restore_plan_refusal_is_coded(self):
        with self.assertRaises(ApiError) as ctx:
            self.api.records_restore_plan('20261130T180200Z-mock00000001', False)  # iodéOS selected
        self.assertEqual(ctx.exception.code, 'restore_refused')

    def test_identity_status_follows_selected_device(self):
        status = self.api.identity_status()
        self.assertFalse(status['supported'])
        self.assertEqual(status['reason'], 'IMEI service is not yet verified on iodéOS.')
        self.assertIsNone(status['prepared'])
        self.api.select_device('BX3TEST000000002')
        status = self.api.identity_status()
        self.assertEqual((status['supported'], status['fields'], status['restart_needed']),
                         (True, ['imei1', 'imei2'], True))

    def test_identity_review_needs_prepare(self):
        with self.assertRaises(ApiError) as ctx:
            self.api.identity_review({'imei1': '490154203237518'})
        self.assertEqual(ctx.exception.code, 'not_prepared')

    def test_mock_identity_flow_with_legal_ack(self):
        self.api.select_device('BX3TEST000000002')
        self.api.start_job('identity.prepare', {})
        self.assertEqual(self.wait_job()['state'], 'done')
        jobs = [e for e in self.bus.history() if e['type'] == 'job']
        # Ubuntu Touch with ADB on: into service mode by itself after a short wait for the unlock.
        self.assertEqual((rises(jobs, 'awaiting_unlock'), rises(jobs, 'awaiting_restart')), (1, 0))
        prepared = self.api.identity_status()['prepared']
        self.assertEqual(prepared['backup']['values']['imei1'], '490154203237518')
        values = {'imei1': '352099001761481', 'imei2': '356938035643809'}
        reviewed = self.api.identity_review(values)
        self.assertTrue(reviewed['needs_legal_ack'])
        self.assertEqual(reviewed['initialize_blank'], [1])
        self.api.start_job('identity.write', {'values': values, 'legal_ack': False, 'confirm': 'WRITE'})
        job = self.wait_job()
        self.assertEqual(job['state'], 'failed')
        self.assertTrue(job['nothing_written'])
        self.assertIn('Nothing was written', job['error'])
        self.assertIsNone(self.api.get_state()['recovery'])
        self.api.start_job('identity.write', {'values': values, 'legal_ack': True, 'confirm': 'WRITE'})
        job = self.wait_job()
        self.assertEqual((job['state'], job['result']['initialized_blank']), ('done', [1]))
        self.assertEqual(self.api.identity_status()['written']['values'], values)
        mark = len(self.bus.history())
        self.api.start_job('identity.verify', {'values': values, 'legal_ack': True, 'confirm': 'WRITE'})
        job = self.wait_job()
        self.assertEqual(job['state'], 'done')
        self.assertFalse(job['result']['normal_confirmed'])
        jobs = [e for e in self.bus.history()[mark:] if e['type'] == 'job']
        # Just out of service mode the phone is not back on ADB yet, so it is restarted by hand.
        self.assertEqual((rises(jobs, 'awaiting_unlock'), rises(jobs, 'awaiting_restart')), (0, 1))
        deadlines = [e['restart_deadline'] for e in jobs if e['awaiting_restart']]
        self.assertTrue(deadlines and all(abs(d - time.time() - 120) < 10 for d in deadlines), deadlines)
        self.assertIsNone(self.api.get_state()['recovery'])
        self.assertIsNone(self.api.get_state()['pending_verify'])
        self.assertIsNone(self.api.identity_status()['prepared'])

    def test_mock_identity_read_again_and_leave_service_mode(self):
        self.api.select_device('BX3TEST000000002')
        identity = self.api._services.identity
        self.api.start_job('identity.prepare', {})
        self.assertEqual(self.wait_job()['state'], 'done')
        self.assertIn('BX3TEST000000002', identity._in_meta)
        self.api.start_job('identity.prepare', {})  # read again: the phone is already in service mode
        job = self.wait_job()
        self.assertEqual(job['state'], 'done', job['error'])
        self.assertTrue(self.api.identity_status()['prepared']['in_meta'])
        self.api.start_job('identity.leave', {})
        self.assertEqual(self.wait_job()['state'], 'done')
        self.assertNotIn('BX3TEST000000002', identity._in_meta)
        self.assertIsNone(self.api.identity_status()['prepared'])
        with self.assertRaisesRegex(ValueError, 'already has a META'):
            identity._in_meta.add('BX3TEST000000002')
            identity._enter_meta(None, {'serial': 'BX3TEST000000002'}, None)

    def test_identity_discard(self):
        self.api.select_device('BX3TEST000000002')
        self.api.start_job('identity.prepare', {})
        self.assertEqual(self.wait_job()['state'], 'done')
        identity = self.api._services.identity
        identity._in_meta.clear()  # the phone vanished from service mode
        self.api.identity_discard()
        self.assertIsNone(self.api.identity_status()['prepared'])
        self.api.start_job('identity.prepare', {})
        self.assertEqual(self.wait_job()['state'], 'done')
        values = {'imei1': '490154203237518', 'imei2': '356938035643809'}
        self.api.start_job('identity.write', {'values': values, 'confirm': 'WRITE'})
        self.assertEqual(self.wait_job()['state'], 'done')
        with self.assertRaises(ApiError) as ctx:
            self.api.identity_discard()
        self.assertEqual(ctx.exception.code, 'discard_refused')

    def test_unverified_write_survives_a_restart_until_verified_or_forgotten(self):
        self.api.select_device('BX3TEST000000002')
        self.api.start_job('identity.prepare', {})
        self.assertEqual(self.wait_job()['state'], 'done')
        values = {'imei1': '490154203237518', 'imei2': '356938035643809'}
        self.api.start_job('identity.write', {'values': values, 'confirm': 'WRITE'})
        self.assertEqual(self.wait_job()['state'], 'done')
        self.assertEqual(self.api.get_state()['pending_verify']['values'], values)
        # The app is closed and started again on the same data root.
        bus = EventBus()
        api = Api(mock.build_services(bus, self.root, step_seconds=0.01), bus, self.root)
        pending = api.get_state()['pending_verify']
        self.assertEqual((pending['serial'], pending['earlier_run']), ('BX3TEST000000002', True))
        self.assertTrue(any(e['type'] == 'activity' and e['level'] == 'warn' and 'not verified' in e['msg']
                            for e in bus.history()))
        self.assertEqual(api.identity_status()['written']['values'], values)
        api.identity_forget_unverified('phone sold')
        self.assertIsNone(api.get_state()['pending_verify'])
        self.assertTrue(any('phone sold' in e['msg'] for e in api.activity()))
        self.assertIsNone(api.identity_status()['prepared'])

    def test_forget_unverified_refused_while_a_job_runs(self):
        self.api.start_job('read_info', {})
        with self.assertRaises(ApiError) as ctx:
            self.api.identity_forget_unverified('')
        self.assertEqual(ctx.exception.code, 'busy')
        self.wait_job()

    def test_mock_restore_refusal_leaves_no_recovery_lock(self):
        self.api.select_device('BX3TEST000000002')
        other = next(r['id'] for r in self.api.records_list() if r['serial'] != 'BX3TEST000000002')
        self.api.start_job('records.restore', {'record_id': other, 'include_identity': False})
        job = self.wait_job()
        self.assertEqual((job['state'], job['recovery_required']), ('failed', False))
        self.assertIn('Nothing was written', job['error'])
        self.assertIsNone(self.api.get_state()['recovery'])

    def test_get_state_app_settings(self):
        app = self.api.get_state()['app']
        self.assertEqual((app['first_run_done'], app['adb'], app['spflash'], app['data_dir']),
                         (False, '', '', str(self.root)))

    def test_update_settings_whitelist(self):
        self.api.update_settings({'first_run_done': True, 'adb': '  /opt/adb  '})
        stored = settings.load(self.root)
        self.assertEqual((stored['first_run_done'], stored['adb'], stored['theme']), (True, '/opt/adb', 'light'))
        for bad in ({'theme': 'dark'}, {'nope': 1}, {'first_run_done': 'yes'}, {'adb': 5}, 'x'):
            with self.assertRaises(ApiError) as ctx:
                self.api.update_settings(bad)
            self.assertEqual(ctx.exception.code, 'invalid_setting', bad)
        self.assertEqual(settings.load(self.root)['adb'], '/opt/adb')

    def test_api_update_settings_spflash(self):
        self.api.update_settings({'spflash': '  /opt/SP_Flash_Tool_v6.2228  '})
        self.assertEqual(settings.load(self.root)['spflash'], '/opt/SP_Flash_Tool_v6.2228')
        self.assertEqual(self.api.get_state()['app']['spflash'], '/opt/SP_Flash_Tool_v6.2228')
        with self.assertRaises(ApiError) as ctx:
            self.api.update_settings({'spflash': None})
        self.assertEqual(ctx.exception.code, 'invalid_setting')

    def test_spflash_tool_in_state(self):
        self.assertTrue(self.api.get_state()['spflash_tool'].endswith('SPFlashToolV6.sh'))
        self.assertIsNone(Api(Services(), self.bus, self.root).get_state()['spflash_tool'])

    def test_spflash_tool_lookup_is_cached_until_the_setting_changes(self):
        dump = self.api._services.dump
        with patch.object(dump, 'tool', return_value='/a/SPFlashToolV6.sh') as tool:
            self.api.get_state()
            self.api.get_state()
            self.assertEqual(tool.call_count, 1)
            self.api.update_settings({'adb': '/opt/adb'})
            self.api.get_state()
            self.assertEqual(tool.call_count, 1)
            tool.return_value = None
            self.api.update_settings({'spflash': '/b'})
            self.assertIsNone(self.api.get_state()['spflash_tool'])
            self.api.get_state()
            self.assertEqual(tool.call_count, 2)

    def test_dump_inspect_package_os_error_is_refused(self):
        with patch.object(self.api._services.dump, 'inspect_package',
                          side_effect=OSError(28, 'No space left on device')):
            with self.assertRaises(ApiError) as ctx:
                self.api.dump_inspect_package('/p/pkg.zip')
        self.assertEqual(ctx.exception.code, 'package_refused')
        self.assertIn('No space left on device', ctx.exception.message)

    def test_dump_api(self):
        support = self.api.dump_support()
        self.assertEqual((support['supported'], support['restart_needed']), (True, False))
        self.assertEqual(len(support['partitions']), 7)
        info = self.api.dump_inspect_package('/home/user/Downloads/iode-7.10-brax3-spflash.zip')
        self.assertEqual((info['package_verified'], len(info['partitions'])), (False, 7))
        for builtin in (self.api.dump_inspect_package(), self.api.dump_inspect_package('')):
            self.assertEqual((builtin['builtin'], builtin['path'], builtin['package_verified'],
                              len(builtin['partitions'])), (True, None, True, 7))
        with self.assertRaises(ApiError) as ctx:
            self.api.dump_inspect_package(7)
        self.assertEqual(ctx.exception.code, 'package_refused')
        with self.assertRaises(ApiError) as ctx:
            Api(Services(), self.bus, self.root).dump_support()
        self.assertEqual(ctx.exception.code, 'not_available')

    def test_pick_package(self):
        with self.assertRaises(ApiError) as ctx:
            self.api.pick_package()  # no native dialog with simulated devices
        self.assertEqual(ctx.exception.code, 'not_available')
        picked = Api(self.api._services, self.bus, self.root, pick_file=lambda: '/tmp/pkg.zip')
        self.assertEqual(picked.pick_package(), '/tmp/pkg.zip')
        self.assertIsNone(Api(self.api._services, self.bus, self.root, pick_file=lambda: None).pick_package())

    def test_pick_package_uses_webview_dialog(self):
        import sys
        import types
        window = types.SimpleNamespace(create_file_dialog=lambda kind, file_types: ['/home/u/pkg.zip'])
        fake = types.SimpleNamespace(windows=[window], OPEN_DIALOG=10)
        with patch.dict(sys.modules, {'webview': fake}):
            self.assertEqual(Api(Services(), self.bus, self.root).pick_package(), '/home/u/pkg.zip')
            window.create_file_dialog = lambda kind, file_types: None
            self.assertIsNone(Api(Services(), self.bus, self.root).pick_package())

    def test_mock_dump_job(self):
        self.api.start_job('records.dump', {'package': '/home/user/Downloads/iode-7.10-brax3-spflash.zip'})
        job = self.wait_job()
        self.assertEqual(job['state'], 'done', job['error'])
        result = job['result']
        self.assertEqual(result['macs'], {'wifi_mac': 'D8:3E:EF:00:00:23', 'bt_mac': 'D8:3E:EF:00:00:B3'})
        self.assertEqual((len(result['partitions']), result['package_verified'], result['normal_confirmed']),
                         (7, False, True))
        steps = [e['step'] for e in self.bus.history() if e['type'] == 'job' and e['step']]
        self.assertEqual(list(dict.fromkeys(steps)), ['Prepare SP Flash Tool', 'Restart to download mode',
                                                      'Read partitions', 'Verify & save', 'Back to normal'])
        self.assertIsNone(self.api.get_state()['recovery'])
        self.assertEqual(self.api.records_list()[0]['kind'], 'dump')
        self.assertEqual((result['identity_check'], job['restart_requested']), ('bt_mac_matched', True))
        # A phone restarted by hand must be the only phone connected (two are in this scenario).
        self.api.select_device('BX3TEST000000002')
        self.api.start_job('records.dump', {'package': '/p/ubuntu-touch-brax3-spflash.zip'})
        job = self.wait_job()
        self.assertEqual(job['state'], 'failed')
        self.assertEqual(job['error'], dump_service.ONLY_THIS_PHONE)
        self.assertFalse(job['restart_requested'])
        self.assertIsNone(job['record_dir'])

    def test_mock_dump_job_ubuntu_touch_alone(self):
        bus = EventBus()
        api = Api(mock.build_services(bus, self.root, step_seconds=0.01, scenario='ubuntu'), bus, self.root)
        self.assertEqual([d['profile'] for d in api.get_state()['devices']], ['ubuntu-touch'])
        api.start_job('records.dump', {'package': '/p/ubuntu-touch-brax3-spflash.zip'})
        for _ in range(300):
            job = api.get_state()['job']
            if job['state'] != 'running':
                break
            time.sleep(0.01)
        self.assertEqual(job['state'], 'done', job['error'])
        self.assertIsNone(job['result']['normal_confirmed'])
        self.assertEqual((job['result']['identity_check'], job['restart_requested']), ('single_phone', True))
        jobs = [e for e in bus.history() if e['type'] == 'job']
        self.assertEqual((rises(jobs, 'awaiting_unlock'), rises(jobs, 'awaiting_restart')), (1, 0))
        logged = ' | '.join(e['msg'] for e in bus.history() if e['type'] == 'activity')
        self.assertIn("Unlock the phone's screen and it restarts by itself, or hold Power to restart it now. "
                      "(simulated)", logged)
        # The unlock prompt carries the deadline of the tool's window, cleared with the prompt.
        deadlines = [e['restart_deadline'] for e in jobs if e['awaiting_unlock']]
        self.assertTrue(deadlines and all(abs(d - time.time() - 180) < 10 for d in deadlines), deadlines)
        self.assertIsNone(jobs[-1]['restart_deadline'])
        self.assertLess(logged.index('Unlock the phone'), logged.index('Restarting the phone (simulated)'))

    def test_mock_dump_cancel_names_the_folder(self):
        self.api = Api(mock.build_services(self.bus, self.root, step_seconds=0.2), self.bus, self.root)
        job_id = self.api.start_job('records.dump', {'package': '/p/iode-7.10-brax3-spflash.zip'})
        for _ in range(300):
            if self.api.get_state()['job']['step'] == 'Restart to download mode':
                break
            time.sleep(0.01)
        self.api.cancel_job(job_id)
        job = self.wait_job()
        self.assertEqual(job['state'], 'cancelled')
        self.assertTrue(job['restart_requested'])
        self.assertEqual(Path(job['record_dir']).parent.name, 'dumps')

    def test_latest_identity(self):
        self.assertIsNone(self.api.latest_identity('BX3TEST000000001'))
        self.assertEqual(self.api.latest_identity('BX3TEST000000002')['id'], '20261130T180200Z-mock00000001')
        self.assertIsNone(Api(Services(), self.bus, self.root).latest_identity('BX3TEST000000002'))

    def test_public_surface(self):
        public = {n for n in dir(self.api) if not n.startswith('_')}
        self.assertEqual(public, {'get_state', 'set_theme', 'select_device', 'start_job', 'cancel_job', 'clear_recovery',
                                  'identity_status', 'identity_review', 'identity_discard', 'identity_forget_unverified', 'records_list',
                                  'records_restore_plan', 'records_support', 'open_folder', 'activity',
                                  'update_settings', 'latest_identity', 'dump_support', 'dump_inspect_package', 'data_support',
                                  'pcsetup_check', 'support_plan', 'support_pending', 'support_save', 'support_discard', 'open_support',
                                  'pick_package', 'install_catalog', 'install_review', 'identity_restore_review', 'restore_points', 'data_restore_plan', 'full_support', 'full_restore_plan',
                                  'rescue_state', 'update_state', 'update_check', 'update_restart'})


class PcSetupApiTests(unittest.TestCase):
    """Setup through the Api, with the simulated PC."""

    def test_check_fix_check(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        bus = EventBus()
        api = Api(mock.build_services(bus, Path(tmp.name), step_seconds=0.01, scenario='normal'), bus, Path(tmp.name))
        before = api.pcsetup_check()
        self.assertEqual([r['id'] for r in before['rows'] if r['fixable']], ['spflash', 'udev', 'shell'])
        self.assertFalse(before['all_ok'])
        api.start_job('pcsetup.fix', {'ids': ['spflash', 'udev']})
        for _ in range(500):
            job = api.get_state()['job']
            if job['state'] != 'running':
                break
            time.sleep(0.01)
        self.assertEqual((job['state'], job['result']['failed']), ('done', {}))
        after = api.pcsetup_check()
        self.assertTrue(after['all_ok'])  # the terminal PATH row is optional
        self.assertEqual(after['rows'][-1]['status'], 'optional')
        self.assertIsNone(api.get_state()['recovery'])


class InstallApiTests(unittest.TestCase):
    """Install OS through the Api, with the simulated phone and catalog."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        bus = EventBus()
        self.api = Api(mock.build_services(bus, Path(tmp.name), step_seconds=0.01, scenario='normal'), bus, Path(tmp.name))

    def job(self, kind, params):
        self.api.start_job(kind, params)
        for _ in range(1000):
            job = self.api.get_state()['job']
            if job['state'] != 'running':
                return job
            time.sleep(0.01)
        self.fail(f'{kind} did not finish')

    def test_download_check_review_and_the_backup_gate(self):
        listed = self.api.install_catalog()
        self.assertTrue(listed and all(r['path'] is None for r in listed))
        row = next(r for r in listed if r['family'] == 'iodeos')
        done = self.job('install.download', {'name': row['name']})
        self.assertEqual(done['state'], 'done', done['error'])
        path = done['result']['path']
        self.assertEqual(next(r for r in self.api.install_catalog() if r['name'] == row['name'])['path'], path)
        with self.assertRaises(ApiError):
            self.api.install_review(path)            # not checked yet
        self.assertEqual(self.job('install.prepare', {'path': path, 'official': True})['state'], 'done')
        review = self.api.install_review(path)
        self.assertEqual(review['confirm_word'], 'INSTALL')
        self.assertFalse(review['data']['must_wipe'])
        self.assertNotIn('userdata', review['writes'])
        self.assertIn('userdata', self.api.install_review(path, True)['writes'])
        # No factory partitions backup yet: the install is blocked and refusing it leaves no recovery lock.
        self.assertTrue(review['blocked'])
        self.assertTrue(any('factory partitions backup' in c['text'] for c in review['checks'] if c['level'] == 'block'))
        refused = self.job('install.run', {'path': path, 'wipe': False, 'typed': 'INSTALL'})
        self.assertEqual((refused['state'], refused.get('nothing_written')), ('failed', True))
        self.assertIsNone(self.api.get_state()['recovery'])



class RestoreImageApiTests(InstallApiTests):
    """Restore of a device image through the Api, with one simulated phone connected."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        bus = EventBus()
        self.api = Api(mock.build_services(bus, Path(tmp.name), step_seconds=0.01, scenario='ubuntu'), bus, Path(tmp.name))

    test_download_check_review_and_the_backup_gate = None     # covered by InstallApiTests

    def test_full_backup_and_restore_on_ubuntu_touch(self):
        self.assertTrue(self.api.full_support()['supported'])
        refused = self.job('records.full', {'passcode': '0000'})
        self.assertEqual((refused['state'], refused.get('nothing_written')), ('failed', True))
        self.assertIn('did not accept the passcode', refused['error'])
        self.assertEqual(self.job('records.full', {})['state'], 'failed')          # no passcode
        saved = self.job('records.full', {'passcode': '4321'})
        self.assertEqual(saved['state'], 'done')
        self.assertNotIn('4321', json.dumps(saved))
        (point,) = self.api.restore_points()['points']
        self.assertEqual((point['os'], point['full']['id']), ('ubuntu-touch', saved['result']['record_id']))
        row = next(r for r in self.api.records_list() if r['kind'] == 'full')
        self.assertEqual(set(row['values']), {'Files', 'Size'})
        plan = self.api.full_restore_plan(row['id'])
        self.assertEqual((plan['blocked'], plan['confirm_word']), (False, 'RESTORE'))
        for params in ({'passcode': '4321', 'typed': 'nope'}, {'passcode': '0000', 'typed': 'RESTORE'}, {'typed': 'RESTORE'}):
            stopped = self.job('records.full_restore', {'record': row['id'], **params})
            self.assertEqual((stopped['state'], stopped.get('nothing_written')), ('failed', True))
            self.assertIsNone(self.api.get_state()['recovery'])
        done = self.job('records.full_restore', {'record': row['id'], 'passcode': '4321', 'typed': 'RESTORE'})
        self.assertEqual((done['state'], done['result']['back']), ('done', True))
        self.assertIsNone(self.api.get_state()['recovery'])
        with self.assertRaises(ApiError):
            self.api.full_restore_plan('nope')

    def test_identity_restore_is_refused(self):
        self.assertEqual(self.job('records.dump', {'package': None})['state'], 'done')
        dump = next(r for r in self.api.records_list() if r['kind'] == 'dump')
        review = self.api.identity_restore_review(dump['id'])
        self.assertTrue(review['blocked'])
        self.assertIn('Use Write Identity', review['checks'][0]['text'])
        refused = self.job('restore.identity', {'backup': dump['id'], 'typed': 'IDENTITY'})
        self.assertEqual((refused['state'], refused.get('nothing_written')), ('failed', True))

    def test_identity_restore(self):
        from brax_snwriter.app.services import install as install_module
        patcher = patch.object(install_module, 'IDENTITY_RESTORE_WORKS', True)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.assertEqual(self.job('records.dump', {'package': None})['state'], 'done')
        dump = next(r for r in self.api.records_list() if r['kind'] == 'dump')
        review = self.api.identity_restore_review(dump['id'])
        self.assertFalse(review['blocked'], [c for c in review['checks'] if c['level'] == 'block'])
        self.assertEqual(review['confirm_word'], 'IDENTITY')
        self.assertEqual(len(review['writes']), 7)
        with self.assertRaises(ApiError):
            self.api.identity_restore_review('no-such-backup')
        refused = self.job('restore.identity', {'backup': dump['id'], 'typed': 'RESTORE'})
        self.assertEqual((refused['state'], refused.get('nothing_written')), ('failed', True))
        done = self.job('restore.identity', {'backup': dump['id'], 'typed': 'IDENTITY'})
        self.assertEqual(done['state'], 'done', done['error'])
        self.assertEqual(done['result']['restored_from'], dump['id'])

    def test_restore_without_a_package(self):
        self.assertEqual(self.job('records.dump', {'package': None})['state'], 'done')
        self.assertEqual(self.job('records.image', {'package': None})['state'], 'done')
        point = next(p for p in self.api.restore_points()['points'] if p['image'])
        key = f'backup:{point["image"]["id"]}'
        review = self.api.install_review(key, None, None, point['image']['id'])
        self.assertFalse(review['blocked'], [c for c in review['checks'] if c['level'] == 'block'])
        self.assertTrue(review['restore']['without_package'])
        self.assertEqual(review['confirm_word'], 'RESTORE')
        done = self.job('install.run', {'path': key, 'wipe': True, 'typed': 'RESTORE', 'backup': point['image']['id']})
        self.assertEqual(done['state'], 'done', done['error'])
        self.assertEqual(done['result']['restored_from'], point['image']['id'])

    def test_restore_a_device_image_through_install(self):
        self.assertEqual(self.job('records.dump', {'package': None})['state'], 'done')
        image = self.job('records.image', {'package': None})
        self.assertEqual(image['state'], 'done', image['error'])
        point = next(p for p in self.api.restore_points()['points'] if p['image'])
        row = next(r for r in self.api.install_catalog() if r['family'] == point['os'])
        path = self.job('install.download', {'name': row['name']})['result']['path']
        self.assertEqual(self.job('install.prepare', {'path': path, 'official': True})['state'], 'done')
        review = self.api.install_review(path, None, None, point['image']['id'])
        self.assertFalse(review['blocked'], [c for c in review['checks'] if c['level'] == 'block'])
        self.assertEqual((review['confirm_word'], review['method']), ('RESTORE', 'upgrade'))
        self.assertTrue(review['data']['must_wipe'])
        self.assertIn('super', review['restore']['from_backup'])
        self.assertEqual(review['restore']['from_package'], ['preloader', 'preloader_backup', 'userdata'])
        self.assertFalse(set(review['writes']) & set(review['never_written']))
        with self.assertRaises(ApiError):
            self.api.install_review(path, None, None, 'no-such-backup')
        params = {'path': path, 'wipe': True, 'backup': point['image']['id']}
        refused = self.job('install.run', {**params, 'typed': 'INSTALL'})
        self.assertEqual((refused['state'], refused.get('nothing_written')), ('failed', True))
        done = self.job('install.run', {**params, 'typed': 'RESTORE'})
        self.assertEqual(done['state'], 'done', done['error'])
        self.assertEqual(done['result']['restored_from'], point['image']['id'])


class RescueApiTests(unittest.TestCase):
    """Rescue through the Api with the simulated PC: read a phone that does not start, then install on it."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        bus = EventBus()
        self.api = Api(mock.build_services(bus, Path(tmp.name), step_seconds=0.01, scenario='none'), bus, Path(tmp.name))

    def job(self, kind, params):
        self.api.start_job(kind, params)
        for _ in range(1000):
            job = self.api.get_state()['job']
            if job['state'] != 'running':
                return job
            time.sleep(0.01)
        self.fail(f'{kind} did not finish')

    def test_state_read_and_install(self):
        state = self.api.rescue_state()
        self.assertEqual(state['devices'], [])
        self.assertFalse(state['setup']['ready'])                 # the simulated PC starts with rows missing
        self.assertLess(state['setup']['ok'], state['setup']['total'])
        read = self.job('rescue.read', {})
        self.assertEqual(read['state'], 'done', read['error'])
        serial = read['result']['serial']
        self.assertTrue(read['result']['known_phone'])
        self.assertIsNone(self.api.get_state()['recovery'])        # reading is not a write
        row = self.api.install_catalog()[0]
        path = self.job('install.download', {'name': row['name']})['result']['path']
        self.assertEqual(self.job('install.prepare', {'path': path, 'official': True})['state'], 'done')
        review = self.api.install_review(path, None, serial)
        self.assertEqual((review['rescue'], review['serial'], review['blocked']), (True, serial, False))
        done = self.job('install.run', {'path': path, 'wipe': True, 'typed': 'INSTALL', 'rescue': serial})
        self.assertEqual(done['state'], 'done', done['error'])
        self.assertEqual(done['result']['method'], 'upgrade')


class RestorePointsTests(unittest.TestCase):
    """Backups grouped by the OS they were made on, and the files restore, through the Api."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        bus = EventBus()
        self.api = Api(mock.build_services(bus, Path(tmp.name), step_seconds=0.01, scenario='normal'), bus, Path(tmp.name))

    def job(self, kind, params):
        self.api.start_job(kind, params)
        for _ in range(1000):
            job = self.api.get_state()['job']
            if job['state'] != 'running':
                return job
            time.sleep(0.01)
        self.fail(f'{kind} did not finish')

    def test_points_follow_the_backups_of_the_selected_phone(self):
        self.assertEqual(self.api.restore_points()['points'], [])           # no backup of this phone yet
        full = self.api.full_support()                                      # iodéOS: no full backup
        self.assertEqual((full['supported'], 'encrypts' in full['reason']), (False, True))
        self.assertEqual(self.job('records.full', {'passcode': '4321'})['state'], 'failed')
        saved = self.job('records.data', {})
        answer = self.api.restore_points()
        (point,) = answer['points']
        self.assertEqual((answer['current'], point['os'], point['current']), ('iodeos', 'iodeos', True))
        self.assertEqual(point['data']['id'], saved['result']['record_id'])
        self.assertEqual((point['image'], point['package']['version']), (None, '7.10'))
        plan = self.api.data_restore_plan(point['data']['id'])
        self.assertFalse(plan['blocked'])
        done = self.job('records.data_restore', {'record': point['data']['id']})
        self.assertEqual((done['state'], done['result']['copied']), ('done', plan['files']))
        self.assertIsNone(self.api.get_state()['recovery'])
        with self.assertRaises(ApiError):
            self.api.data_restore_plan('nope')


class DeviceLockTests(unittest.TestCase):
    """The active phone cannot be changed while a task is running; it can again once the task has ended."""

    def test_select_device_is_refused_during_a_job(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        bus = EventBus()
        api = Api(mock.build_services(bus, Path(tmp.name), step_seconds=0.2, scenario='normal'), bus, Path(tmp.name))
        serial = api.get_state()['device']['serial']
        api.start_job('install.download', {'name': api.install_catalog()[0]['name']})
        with self.assertRaises(ApiError) as caught:
            api.select_device(serial)
        self.assertEqual(caught.exception.code, 'busy')
        job = api.get_state()['job']
        api.cancel_job(job['id'])
        for _ in range(500):
            if api.get_state()['job']['state'] != 'running':
                break
            time.sleep(0.01)
        api.select_device(serial)      # unlocked when the task has ended, however it ended
        self.assertEqual(api.get_state()['device']['serial'], serial)


class InstallRecoveryTests(unittest.TestCase):
    """The lock of an unfinished install clears itself when its phone is seen started normally."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        bus = EventBus()
        self.api = Api(mock.build_services(bus, self.root, step_seconds=0.01, scenario='normal'), bus, self.root)
        self.serial = self.api.get_state()['device']['serial']

    def lock(self, kind='install.run', serial=None, folder='installs'):
        record = self.root / folder / 'r1'
        record.mkdir(parents=True, exist_ok=True)
        (record / 'plan.json').write_text(json.dumps({'serial': serial or self.serial}))
        (self.root / 'recovery-required.json').write_text(json.dumps(
            {'job_id': 'j1', 'kind': kind, 'started': '2026-12-04T13:11:41+00:00', 'record_dir': str(record)}))

    def test_cleared_when_the_phone_of_the_install_runs(self):
        self.lock()
        self.assertIsNone(self.api.get_state()['recovery'])
        self.assertFalse((self.root / 'recovery-required.json').exists())

    def test_kept_for_another_phone_another_job_or_a_foreign_record(self):
        for kwargs in ({'serial': 'OTHERPHONE'}, {'kind': 'identity.write'}, {'folder': 'elsewhere'}):
            with self.subTest(kwargs):
                self.lock(**kwargs)
                self.assertIsNotNone(self.api.get_state()['recovery'])


class SupportBundleApiTests(unittest.TestCase):
    """The support bundle through the Api, with the simulated phone."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.bus = EventBus()
        self.api = Api(mock.build_services(self.bus, self.root, step_seconds=0.01, scenario='normal'), self.bus, self.root)

    def collect(self, params=None):
        self.api.start_job('support.collect', params)
        for _ in range(500):
            job = self.api.get_state()['job']
            if job['state'] != 'running':
                return job
            time.sleep(0.01)
        self.fail('the collect job did not finish')

    def test_collect_review_save(self):
        self.assertIsNone(self.api.support_pending())
        self.assertIsNone(self.api.support_plan()['limited'])
        job = self.collect()
        self.assertEqual(job['state'], 'done')
        self.assertEqual(self.api.support_pending(), job['result'])
        saved = self.api.support_save(['info', 'session'], True)
        self.assertTrue(Path(saved['path']).is_file())
        self.assertIn('_simulated.zip', saved['name'])
        self.assertEqual(saved['os'], 'iodeos')
        self.assertIsNone(self.api.support_pending())
        self.assertIn('Nothing was uploaded', self.api.activity()[-1]['msg'])

    def test_open_support_goes_to_the_forum_of_the_os(self):
        iode, ubuntu = ('https://community.braxtech.net/tags/c/brax3/iodeos/6/bug/11',
                        'https://community.braxtech.net/c/brax3/ub-touch/7')
        with patch('webbrowser.open') as opened:
            self.api.open_support('iodeos')
            self.api.open_support('ubuntu-touch')
            self.api.open_support('https://example.invalid')  # never an address from the page
            self.api.open_support()                           # the selected phone (iodéOS in this scenario)
        self.assertEqual([c.args[0] for c in opened.call_args_list],
                         [iode, ubuntu, 'https://community.braxtech.net/', iode])

    def test_save_without_a_collection_is_refused(self):
        with self.assertRaises(ApiError) as caught:
            self.api.support_save(['info'], True)
        self.assertEqual(caught.exception.code, 'bundle_refused')

    def test_discard(self):
        self.collect({'bugreport': False})
        self.api.support_discard()
        self.assertIsNone(self.api.support_pending())
        self.assertEqual(list((self.root / 'support').glob('*.zip')), [])


class MockScenarioTests(unittest.TestCase):
    def api(self, scenario):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        bus = EventBus()
        return Api(mock.build_services(bus, self.root, step_seconds=0.01, scenario=scenario), bus, self.root)

    def test_none(self):
        state = self.api('none').get_state()
        self.assertEqual((state['device'], state['devices']), (None, []))

    def test_chip(self):
        device = self.api('chip').get_state()['device']
        self.assertEqual((device['serial'], device['mode'], device['chip'], device['supported']),
                         (None, 'flash', 'MT6835', False))

    def test_unauthorized(self):
        device = self.api('unauthorized').get_state()['device']
        self.assertEqual((device['mode'], device['supported']), ('unauthorized', False))

    def test_baseos(self):
        device = self.api('baseos').get_state()['device']
        self.assertEqual((device['os_family'], device['supported'], device['unsupported_reason']),
                         ('baseos', False, 'BaseOS is not supported in this beta'))

    def test_recovery_is_simulated_without_a_marker_file(self):
        api = self.api('recovery')
        self.assertEqual(api.get_state()['recovery']['kind'], 'identity.write')
        with self.assertRaises(ApiError) as ctx:
            api.start_job('flash', {})
        self.assertEqual(ctx.exception.code, 'recovery_required')
        self.assertFalse((self.root / 'recovery-required.json').exists())
        api.clear_recovery('checked the phone')
        self.assertIsNone(api.get_state()['recovery'])

    def test_scenario_from_environment(self):
        from unittest import mock as umock
        with umock.patch.dict('os.environ', {'BX_MOCK': 'none'}):
            self.assertEqual(self.api(None).get_state()['devices'], [])

    def test_unknown_scenario(self):
        with self.assertRaises(ValueError):
            self.api('bogus')


if __name__ == '__main__':
    unittest.main()


class UpdateApiTests(unittest.TestCase):
    """Toolkit updates through the Api with the simulated services (no downloads page is read)."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.bus = EventBus()
        self.closed = []
        self.api = Api(mock.build_services(self.bus, Path(tmp.name), step_seconds=0.01, scenario='none'), self.bus,
                       Path(tmp.name), restart=lambda: self.closed.append(True))

    def test_state_check_and_setting(self):
        state = self.api.update_state()
        self.assertEqual(state['status'], 'idle')
        self.assertTrue(state['auto'])
        self.assertFalse(state['can_install'])
        self.assertTrue(self.api.get_state()['app']['auto_update'])
        self.api.update_check()
        for _ in range(500):
            if self.api.update_state()['status'] == 'current':
                break
            time.sleep(0.01)
        self.assertEqual(self.api.update_state()['status'], 'current')
        self.assertIn('update', {e['type'] for e in self.bus.history(100)})
        self.api.update_settings({'auto_update': False})
        self.assertFalse(self.api.update_state()['auto'])
        with self.assertRaises(ApiError):
            self.api.update_settings({'auto_update': 'yes'})

    def test_restart_is_refused_when_nothing_was_installed(self):
        with self.assertRaises(ApiError) as caught:
            self.api.update_restart()
        self.assertEqual(caught.exception.code, 'update_refused')
        self.assertEqual(self.closed, [])
