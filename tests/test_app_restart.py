import subprocess
import threading
import time
import unittest
from unittest import mock

from brax_snwriter import profiles, ut_session
from brax_snwriter.app.jobs import JobCancelled
from brax_snwriter.app.services import meta, restart
from brax_snwriter.app.services.restart import AutoRestart

SERIAL = 'BX3UTPHONE000001'
OTHER = 'BX3UTPHONE000002'


def ut_device(serial=SERIAL, **extra):
    device = {'serial': serial, 'mode': 'normal', 'os_family': 'ubuntu-touch',
              'fingerprint': profiles.UBUNTU_TOUCH.fingerprint, 'profile': 'ubuntu-touch', 'supported': True,
              'usb_location': '1-2'}
    device.update(extra)
    return device


class FakeCtx:
    def __init__(self):
        self.logs, self.unlock_flags, self.requested, self.cancelled = [], [], 0, False

    def log(self, entry):
        self.logs.append(entry)

    def awaiting_unlock(self, waiting):
        self.unlock_flags.append(waiting)

    def restart_requested(self):
        self.requested += 1

    def text(self):
        return ' | '.join(e['msg'] for e in self.logs)


class FakeClock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


class FakePhone:
    """subprocess.run stand-in for adb with an Ubuntu Touch phone behind it."""

    def __init__(self, locks=(False,), listed=True, reboot_works=True, gone_after=1, reboot_code=0,
                 devices_code=0, on_lock_check=None, serial=SERIAL):
        self.serial = serial
        self.locks = list(locks)        # successive IsLocked answers (True/False/None); the last one repeats
        self.listed = listed
        self.reboot_works = reboot_works
        self.gone_after = gone_after    # `adb devices` calls after Reboot before the phone leaves
        self.reboot_code = reboot_code
        self.devices_code = devices_code
        self.on_lock_check = on_lock_check
        self.calls = []
        self.rebooted = False
        self._after = 0

    def __call__(self, argv, **kwargs):
        self.calls.append(list(argv))
        assert isinstance(argv, list) and 'shell' not in kwargs
        if argv[1:] == ['devices']:
            if self.devices_code:
                return subprocess.CompletedProcess(argv, self.devices_code, '', 'adb server failed')
            if self.rebooted and self.reboot_works:
                self._after += 1
                if self._after >= self.gone_after:
                    self.listed = False
            rows = [f'{OTHER}\tdevice'] + ([f'{self.serial}\tdevice'] if self.listed else [])
            return subprocess.CompletedProcess(argv, 0, 'List of devices attached\n' + '\n'.join(rows) + '\n', '')
        assert argv[1:4] == ['-s', self.serial, 'shell'], argv
        method = argv[4].rsplit('.', 1)[-1]
        if method == 'IsLocked':
            if self.on_lock_check:
                self.on_lock_check()
            answer = self.locks[0] if len(self.locks) == 1 else self.locks.pop(0)
            if answer is None:
                return subprocess.CompletedProcess(argv, 1, '', 'Error org.freedesktop.DBus.Error.ServiceUnknown: x')
            return subprocess.CompletedProcess(argv, 0, f'method return\n   boolean {str(answer).lower()}\n', '')
        if method == 'Reboot':
            self.rebooted = True
            return subprocess.CompletedProcess(argv, self.reboot_code, 'method return\n', '')
        raise AssertionError(argv)

    def shell_methods(self):
        return [c[4].rsplit('.', 1)[-1] for c in self.calls if len(c) > 4]


def make(phone, clock=None):
    clock = clock or FakeClock()

    def sleep(seconds):
        clock.now += seconds
    return AutoRestart(phone, poll=2, confirm_poll=0.5, clock=clock, sleep=sleep), clock


class AutoRestartTests(unittest.TestCase):
    def test_unlocked_phone_restarts_and_leaves(self):
        phone = FakePhone(locks=(False,), gone_after=2)
        auto, _ = make(phone)
        ctx = FakeCtx()
        self.assertTrue(auto.auto_restart(ctx, ut_device(), 'adb', unlock_timeout=120, confirm_timeout=12))
        self.assertEqual(phone.shell_methods(), ['IsLocked', 'Reboot'])
        self.assertEqual(ctx.requested, 1)
        self.assertEqual(ctx.unlock_flags, [])
        self.assertIn('Restarting the phone', ctx.text())
        self.assertNotIn('did not restart', ctx.text())
        # every phone-facing call names the selected serial; only `adb devices` lists them all
        for call in phone.calls:
            self.assertTrue(call[1:] == ['devices'] or call[1:3] == ['-s', SERIAL], call)

    def test_locked_phone_waits_for_the_unlock_then_restarts(self):
        phone = FakePhone(locks=(True, True, False))
        auto, clock = make(phone)
        ctx = FakeCtx()
        self.assertTrue(auto.auto_restart(ctx, ut_device(), 'adb', unlock_timeout=120, confirm_timeout=12))
        self.assertEqual(phone.shell_methods(), ['IsLocked', 'IsLocked', 'IsLocked', 'Reboot'])
        self.assertEqual(ctx.unlock_flags, [True, False])
        self.assertIn("Unlock the phone's screen; it will restart automatically.", ctx.text())
        self.assertLess(ctx.text().index('Unlock'), ctx.text().index('Restarting the phone'))
        self.assertEqual(clock.now, 4 + 0.5)  # two 2 s polls, then one confirm poll

    def test_locked_phone_times_out_without_a_reboot(self):
        phone = FakePhone(locks=(True,))
        auto, clock = make(phone)
        ctx = FakeCtx()
        self.assertFalse(auto.auto_restart(ctx, ut_device(), 'adb', unlock_timeout=120, confirm_timeout=12))
        self.assertNotIn('Reboot', phone.shell_methods())
        self.assertEqual(ctx.unlock_flags, [True, False])
        self.assertEqual(ctx.requested, 0)
        self.assertGreaterEqual(clock.now, 120)
        self.assertLess(clock.now, 125)

    def test_cancel_during_the_unlock_wait_sends_no_reboot(self):
        ctx = FakeCtx()
        checks = []

        def cancel_on_second_check():
            checks.append(1)
            if len(checks) == 2:
                ctx.cancelled = True
        phone = FakePhone(locks=(True, True, False), on_lock_check=cancel_on_second_check)
        auto, _ = make(phone)
        self.assertFalse(auto.auto_restart(ctx, ut_device(), 'adb', unlock_timeout=120, confirm_timeout=12))
        self.assertNotIn('Reboot', phone.shell_methods())
        self.assertEqual(ctx.unlock_flags, [True, False])
        self.assertEqual(ctx.requested, 0)

    def test_stop_during_the_unlock_wait_sends_no_reboot(self):
        stop = threading.Event()
        phone = FakePhone(locks=(True, False), on_lock_check=stop.set)
        auto, _ = make(phone)
        ctx = FakeCtx()
        self.assertFalse(auto.auto_restart(ctx, ut_device(), 'adb', unlock_timeout=120, confirm_timeout=12,
                                           stop=stop))
        self.assertNotIn('Reboot', phone.shell_methods())

    def test_reboot_sent_but_phone_stays_falls_back(self):
        phone = FakePhone(locks=(False,), reboot_works=False)  # a locked phone ignores Reboot like this
        auto, clock = make(phone)
        ctx = FakeCtx()
        self.assertFalse(auto.auto_restart(ctx, ut_device(), 'adb', unlock_timeout=120, confirm_timeout=12))
        self.assertEqual(phone.shell_methods(), ['IsLocked', 'Reboot'])
        self.assertEqual(ctx.requested, 1)
        self.assertEqual(ctx.logs[-1], {'msg': 'The phone did not restart by itself', 'level': 'warn'})
        self.assertGreaterEqual(clock.now, 12)
        self.assertLess(clock.now, 13)

    def test_rejected_reboot_call_still_counts_only_a_confirmed_restart(self):
        phone = FakePhone(locks=(False,), reboot_works=False, reboot_code=1)
        auto, _ = make(phone)
        ctx = FakeCtx()
        self.assertFalse(auto.auto_restart(ctx, ut_device(), 'adb', unlock_timeout=120, confirm_timeout=12))
        self.assertIn('The phone did not restart by itself', ctx.text())

    def test_custom_gone_confirms_the_restart(self):
        phone = FakePhone(locks=(False,), reboot_works=False)
        seen = []
        auto, _ = make(phone)
        ctx = FakeCtx()
        self.assertTrue(auto.auto_restart(ctx, ut_device(), 'adb', unlock_timeout=120, confirm_timeout=12,
                                          gone=lambda: bool(seen.append(1)) or len(seen) > 2))

    def test_unknown_lock_state_falls_back_quietly(self):
        phone = FakePhone(locks=(None,))
        auto, _ = make(phone)
        ctx = FakeCtx()
        self.assertFalse(auto.auto_restart(ctx, ut_device(), 'adb', unlock_timeout=120, confirm_timeout=12))
        self.assertNotIn('Reboot', phone.shell_methods())
        self.assertFalse([e for e in ctx.logs if e.get('level') in ('warn', 'error')])
        self.assertEqual(ctx.unlock_flags, [])

    def test_session_gone_during_the_unlock_wait_falls_back(self):
        phone = FakePhone(locks=(True, None))
        auto, _ = make(phone)
        ctx = FakeCtx()
        self.assertFalse(auto.auto_restart(ctx, ut_device(), 'adb', unlock_timeout=120, confirm_timeout=12))
        self.assertNotIn('Reboot', phone.shell_methods())
        self.assertEqual(ctx.unlock_flags, [True, False])

    def test_no_adb_or_not_listed_returns_without_dbus(self):
        for device, adb, phone in ((ut_device(), None, FakePhone()),
                                   (ut_device(), 'adb', FakePhone(listed=False)),
                                   (ut_device(), 'adb', FakePhone(devices_code=1))):
            auto, _ = make(phone)
            ctx = FakeCtx()
            self.assertFalse(auto.auto_restart(ctx, device, adb, unlock_timeout=120, confirm_timeout=12))
            self.assertEqual(phone.shell_methods(), [])
            self.assertEqual(ctx.logs, [])
            self.assertEqual(ctx.requested, 0)

    def test_other_profiles_and_unknown_phones_never_use_it(self):
        iode = ut_device(fingerprint=profiles.IODEOS.fingerprint, profile='iodeos')
        for device in (iode, ut_device(fingerprint=None, profile=None), None, ut_device(serial='bad serial')):
            phone = FakePhone()
            auto, _ = make(phone)
            self.assertFalse(auto.auto_restart(FakeCtx(), device, 'adb', unlock_timeout=120, confirm_timeout=12))
            self.assertEqual(phone.shell_methods(), [])

    def test_may_reboot_refusal_sends_nothing(self):
        phone = FakePhone(locks=(False,))
        auto, _ = make(phone)
        ctx = FakeCtx()
        self.assertFalse(auto.auto_restart(ctx, ut_device(), 'adb', unlock_timeout=120, confirm_timeout=12,
                                           may_reboot=lambda: False))
        self.assertNotIn('Reboot', phone.shell_methods())
        self.assertEqual(ctx.requested, 0)

    def test_cancel_after_the_unlock_sends_no_reboot(self):
        ctx = FakeCtx()
        phone = FakePhone(locks=(False,), on_lock_check=lambda: setattr(ctx, 'cancelled', True))
        auto, _ = make(phone)
        self.assertFalse(auto.auto_restart(ctx, ut_device(), 'adb', unlock_timeout=120, confirm_timeout=12))
        self.assertNotIn('Reboot', phone.shell_methods())

    def test_module_function_uses_defaults(self):
        phone = FakePhone(locks=(False,))
        ctx = FakeCtx()
        clock = FakeClock()
        self.assertTrue(restart.auto_restart(ctx, ut_device(), 'adb', runner=phone, clock=clock,
                                             sleep=lambda s: setattr(clock, 'now', clock.now + s)))
        self.assertEqual(restart.UNLOCK_TIMEOUT, 120)
        self.assertEqual(restart.CONFIRM_TIMEOUT, 12)
        self.assertIs(restart.ut_session, ut_session)


if __name__ == '__main__':
    unittest.main()


class MetaCtx(FakeCtx):
    def __init__(self):
        super().__init__()
        self.restart_flags = []
        self.steps = []

    def awaiting_restart(self, waiting):
        self.restart_flags.append(waiting)

    def step(self, name):
        self.steps.append(name)


class FakeWatcher:
    """boot_meta_from_preloader stand-in: reports the watch, then waits for a restart of the phone."""

    def __init__(self, phone, events, wait=2.0, catch=True):
        self.phone, self.events, self.wait, self.catch = phone, events, wait, catch

    def __call__(self, serial, location, *, report, profile, **kwargs):
        self.events.append('watching')
        report({'state': 'waiting_for_restart', 'serial': serial})
        deadline = time.monotonic() + self.wait
        while time.monotonic() < deadline:
            if self.phone.rebooted and self.catch:
                self.events.append('preloader')
                report({'state': 'preloader_acknowledged', 'transcript': []})
                return {'port': '/dev/ttyACM0', 'usb_location': location + ':1.0'}
            time.sleep(0.005)
        raise TimeoutError('selected phone did not expose a verified META endpoint within timeout')


def quick(phone):
    return AutoRestart(phone, poll=0.01, confirm_poll=0.005)


class EnterMetaAutoRestartTests(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.object(meta.platform_support, 'IS_WINDOWS', False)
        patcher.start()
        self.addCleanup(patcher.stop)

    def enter(self, ctx, phone, watcher, adb='adb'):
        with mock.patch.object(meta, 'boot_meta_from_preloader', side_effect=watcher) as boot:
            result = meta.enter_meta(ctx, ut_device(), profiles.UBUNTU_TOUCH, adb, restarter=quick(phone))
        return result, boot

    def test_unlocked_phone_restarts_by_itself_after_the_watch_started(self):
        events = []
        phone = FakePhone(locks=(False,))
        original = phone.__call__
        ctx = MetaCtx()

        def runner(argv, **kwargs):
            if argv[-1].endswith('.Reboot'):
                events.append('reboot')
            return original(argv, **kwargs)
        result, boot = self.enter(ctx, runner, FakeWatcher(phone, events))
        self.assertEqual(result, {'port': '/dev/ttyACM0', 'usb_location': '1-2'})
        self.assertEqual(events, ['watching', 'reboot', 'preloader'])
        self.assertEqual(boot.call_args.args, (SERIAL, '1-2'))
        self.assertEqual(ctx.restart_flags, [])  # no manual prompt
        self.assertEqual(ctx.requested, 1)
        self.assertIn('Restarting the phone', ctx.text())
        self.assertNotIn('Restart the phone now', ctx.text())

    def test_locked_phone_waits_for_the_unlock_before_watching(self):
        events = []
        phone = FakePhone(locks=(True, True, False))
        ctx = MetaCtx()
        self.enter(ctx, phone, FakeWatcher(phone, events))
        self.assertEqual(ctx.unlock_flags, [True, False])
        self.assertIn("Unlock the phone's screen; it will restart automatically.", ctx.text())
        self.assertEqual(ctx.restart_flags, [])
        self.assertTrue(phone.rebooted)

    def test_phone_that_stays_falls_back_to_the_manual_prompt_while_watching(self):
        events = []
        phone = FakePhone(locks=(False,), reboot_works=False)
        ctx = MetaCtx()
        watcher = FakeWatcher(phone, events, wait=0.15, catch=False)
        with mock.patch.object(restart, 'CONFIRM_TIMEOUT', 0.05):
            with self.assertRaises(TimeoutError):
                self.enter(ctx, phone, watcher)
        self.assertEqual(ctx.restart_flags, [True, False])
        text = ctx.text()
        self.assertLess(text.index('The phone did not restart by itself'), text.index('Restart the phone now'))

    def test_unlock_timeout_falls_back_to_the_manual_prompt(self):
        phone = FakePhone(locks=(True,))
        ctx = MetaCtx()
        with mock.patch.object(restart, 'UNLOCK_TIMEOUT', 0.05), \
                mock.patch.object(meta, 'boot_meta_from_preloader',
                                  return_value={'port': '/dev/ttyACM0', 'usb_location': '1-2:1.0'}):
            meta.enter_meta(ctx, ut_device(), profiles.UBUNTU_TOUCH, 'adb', restarter=quick(phone))
        self.assertNotIn('Reboot', phone.shell_methods())
        self.assertEqual(ctx.unlock_flags, [True, False])
        self.assertEqual(ctx.restart_flags, [True, False])
        self.assertIn('Restart the phone now', ctx.text())

    def test_cancel_during_the_unlock_wait_restarts_nothing(self):
        ctx = MetaCtx()
        phone = FakePhone(locks=(True,), on_lock_check=lambda: setattr(ctx, 'cancelled', True))
        with mock.patch.object(meta, 'boot_meta_from_preloader') as boot:
            with self.assertRaises(JobCancelled):
                meta.enter_meta(ctx, ut_device(), profiles.UBUNTU_TOUCH, 'adb', restarter=quick(phone))
        boot.assert_not_called()
        self.assertNotIn('Reboot', phone.shell_methods())
        self.assertEqual(ctx.restart_flags, [])
        self.assertEqual(ctx.requested, 0)

    def test_cancel_after_the_watch_started_sends_no_restart(self):
        ctx = MetaCtx()
        phone = FakePhone(locks=(False,))
        events = []

        class CancelFirst(FakeWatcher):
            def __call__(self, serial, location, *, report, profile, **kwargs):
                ctx.cancelled = True
                return super().__call__(serial, location, report=report, profile=profile)
        with self.assertRaises(TimeoutError):
            self.enter(ctx, phone, CancelFirst(phone, events, wait=0.1))
        self.assertFalse(phone.rebooted)
        self.assertEqual(ctx.restart_flags, [])

    def test_no_adb_keeps_the_manual_prompt_without_dbus(self):
        phone = FakePhone(listed=False)
        ctx = MetaCtx()
        with mock.patch.object(meta, 'boot_meta_from_preloader',
                               return_value={'port': '/dev/ttyACM0', 'usb_location': '1-2:1.0'}):
            meta.enter_meta(ctx, ut_device(), profiles.UBUNTU_TOUCH, 'adb', restarter=quick(phone))
        self.assertEqual(phone.shell_methods(), [])
        self.assertEqual(ctx.restart_flags, [True, False])

    def test_preloader_seen_before_the_confirm_never_prompts(self):
        # The phone leaves slower than the preloader appears (adb still lists it): no manual prompt.
        phone = FakePhone(locks=(False,), gone_after=10 ** 6)
        ctx = MetaCtx()
        self.enter(ctx, phone, FakeWatcher(phone, []))
        self.assertEqual(ctx.restart_flags, [])
        self.assertNotIn('did not restart', ctx.text())
