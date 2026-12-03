import threading
import time
import unittest
from unittest import mock

from brax_snwriter import profiles, ut_session
from brax_snwriter.app.services import meta, restart
from brax_snwriter.app.services.restart import AutoRestart
from tests.helpers_phone import SERIAL, FakePhone

UNLOCK_COPY = "Unlock the phone's screen and it restarts by itself, or hold Power to restart it now."


def ut_device(serial=SERIAL, **extra):
    device = {'serial': serial, 'mode': 'normal', 'os_family': 'ubuntu-touch',
              'fingerprint': profiles.UBUNTU_TOUCH.fingerprint, 'profile': 'ubuntu-touch', 'supported': True,
              'usb_location': '1-2'}
    device.update(extra)
    return device


class FakeCtx:
    def __init__(self):
        self.logs, self.unlock_flags, self.unlock_deadlines = [], [], []
        self.requested, self.cancelled = 0, False

    def log(self, entry):
        self.logs.append(entry)

    def awaiting_unlock(self, waiting, deadline=None):
        self.unlock_flags.append(waiting)
        self.unlock_deadlines.append(deadline)

    def restart_requested(self):
        self.requested += 1

    def text(self):
        return ' | '.join(e['msg'] for e in self.logs)


class FakeClock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


def make(phone, clock=None):
    clock = clock or FakeClock()

    def sleep(seconds):
        clock.now += seconds
    return AutoRestart(phone, poll=2, confirm_poll=0.5, clock=clock, sleep=sleep), clock


class AutoRestartTests(unittest.TestCase):
    def test_copy_and_limits(self):
        self.assertEqual(restart.UNLOCK_MESSAGE, UNLOCK_COPY)
        self.assertEqual(restart.UNLOCK_TIMEOUT, 60)
        self.assertEqual(restart.CONFIRM_TIMEOUT, 12)

    def test_unlock_time_stays_inside_the_window(self):
        self.assertEqual(restart.unlock_time(120), 60)
        self.assertEqual(restart.unlock_time(50), 38)          # 50 s left, 12 s kept for the confirm
        self.assertEqual(restart.unlock_time(50, reserve=10), 28)
        self.assertEqual(restart.unlock_time(5), 0)

    def test_unlocked_phone_restarts_and_leaves(self):
        phone = FakePhone(locks=(False,), gone_after=2)
        auto, clock = make(phone)
        ctx = FakeCtx()
        self.assertTrue(auto.auto_restart(ctx, ut_device(), 'adb', unlock_timeout=60, confirm_timeout=12))
        self.assertEqual(phone.shell_methods(), ['IsLocked', 'Reboot'])
        self.assertEqual(ctx.requested, 1)
        self.assertEqual(ctx.unlock_flags, [])
        self.assertIn('Restarting the phone', ctx.text())
        self.assertNotIn('did not restart', ctx.text())
        self.assertEqual(clock.now, 0.5)
        # every phone-facing call names the selected serial; only `adb devices` lists them all
        for call in phone.calls:
            self.assertTrue(call[1:] == ['devices'] or call[1:3] == ['-s', SERIAL], call)

    def test_locked_phone_waits_for_the_unlock_then_restarts(self):
        phone = FakePhone(locks=(True, True, False))
        auto, clock = make(phone)
        ctx = FakeCtx()
        self.assertTrue(auto.auto_restart(ctx, ut_device(), 'adb', unlock_timeout=60, confirm_timeout=12,
                                          deadline=1234.5))
        self.assertEqual(phone.shell_methods(), ['IsLocked', 'IsLocked', 'IsLocked', 'Reboot'])
        self.assertEqual(ctx.unlock_flags, [True, False])
        self.assertEqual(ctx.unlock_deadlines, [1234.5, None])  # the deadline goes out with the prompt
        self.assertIn(UNLOCK_COPY, ctx.text())
        self.assertLess(ctx.text().index('Unlock'), ctx.text().index('Restarting the phone'))
        self.assertEqual(clock.now, 4)  # two 2 s polls; the phone was gone at the first check

    def test_locked_phone_times_out_without_a_reboot(self):
        phone = FakePhone(locks=(True,))
        auto, clock = make(phone)
        ctx = FakeCtx()
        self.assertFalse(auto.auto_restart(ctx, ut_device(), 'adb', unlock_timeout=60, confirm_timeout=12))
        self.assertNotIn('Reboot', phone.shell_methods())
        self.assertEqual(ctx.unlock_flags, [True, False])
        self.assertEqual(ctx.requested, 0)
        self.assertEqual(clock.now, 60)

    def test_no_time_left_for_the_unlock_shows_no_unlock_prompt(self):
        phone = FakePhone(locks=(True,))
        auto, _ = make(phone)
        ctx = FakeCtx()
        self.assertFalse(auto.wait_unlocked(ctx, 'adb', SERIAL, 0))
        self.assertEqual((ctx.unlock_flags, ctx.logs), ([], []))

    def test_cancel_during_the_unlock_wait_sends_no_reboot(self):
        ctx = FakeCtx()
        checks = []

        def cancel_on_second_check():
            checks.append(1)
            if len(checks) == 2:
                ctx.cancelled = True
        phone = FakePhone(locks=(True, True, False), on_lock_check=cancel_on_second_check)
        auto, _ = make(phone)
        self.assertFalse(auto.auto_restart(ctx, ut_device(), 'adb', unlock_timeout=60, confirm_timeout=12))
        self.assertNotIn('Reboot', phone.shell_methods())
        self.assertEqual(ctx.unlock_flags, [True, False])
        self.assertEqual(ctx.requested, 0)

    def test_stop_during_the_unlock_wait_sends_no_reboot(self):
        stop = threading.Event()
        phone = FakePhone(locks=(True, False), on_lock_check=stop.set)
        auto, _ = make(phone)
        ctx = FakeCtx()
        self.assertFalse(auto.auto_restart(ctx, ut_device(), 'adb', unlock_timeout=60, confirm_timeout=12,
                                           stop=stop))
        self.assertNotIn('Reboot', phone.shell_methods())

    def test_a_late_helper_does_nothing_after_stop_or_cancel(self):
        for stopped in ('stop', 'cancel'):
            phone = FakePhone(locks=(True,))
            auto, _ = make(phone)
            ctx = FakeCtx()
            stop = threading.Event()
            if stopped == 'stop':
                stop.set()
            else:
                ctx.cancelled = True
            self.assertFalse(auto.wait_unlocked(ctx, 'adb', SERIAL, 60, stop=stop))
            self.assertFalse(auto.ready(ctx, ut_device(), 'adb', stop=stop))
            self.assertFalse(auto.restart(ctx, ut_device(), 'adb', stop=stop, may_reboot=lambda: True))
            self.assertFalse(auto.auto_restart(ctx, ut_device(), 'adb', stop=stop))
            self.assertEqual(phone.calls, [], stopped)        # no IsLocked, no adb devices, no Reboot
            self.assertEqual((ctx.unlock_flags, ctx.logs, ctx.requested), ([], [], 0), stopped)

    def test_reboot_sent_but_phone_stays_falls_back(self):
        phone = FakePhone(locks=(False,), reboot_works=False)  # a locked phone ignores Reboot like this
        auto, clock = make(phone)
        ctx = FakeCtx()
        self.assertFalse(auto.auto_restart(ctx, ut_device(), 'adb', unlock_timeout=60, confirm_timeout=12))
        self.assertEqual(phone.shell_methods(), ['IsLocked', 'Reboot'])
        self.assertEqual(ctx.requested, 1)
        self.assertEqual(ctx.logs[-1], {'msg': 'The phone did not restart by itself', 'level': 'warn'})
        self.assertGreaterEqual(clock.now, 12)
        self.assertLess(clock.now, 13)

    def test_stop_during_the_confirm_ends_quietly(self):
        stop = threading.Event()
        phone = FakePhone(locks=(False,), reboot_works=False)
        auto, _ = make(phone)
        ctx = FakeCtx()
        calls = []

        def gone():
            calls.append(1)
            if len(calls) == 2:
                stop.set()
            return False
        self.assertFalse(auto.auto_restart(ctx, ut_device(), 'adb', unlock_timeout=60, confirm_timeout=12,
                                           gone=gone, stop=stop))
        self.assertNotIn('did not restart', ctx.text())

    def test_rejected_reboot_call_still_counts_only_a_confirmed_restart(self):
        phone = FakePhone(locks=(False,), reboot_works=False, reboot_code=1)
        auto, _ = make(phone)
        ctx = FakeCtx()
        self.assertFalse(auto.auto_restart(ctx, ut_device(), 'adb', unlock_timeout=60, confirm_timeout=12))
        self.assertIn('The phone did not restart by itself', ctx.text())

    def test_custom_gone_confirms_the_restart(self):
        phone = FakePhone(locks=(False,), reboot_works=False)
        seen = []
        auto, _ = make(phone)
        ctx = FakeCtx()
        self.assertTrue(auto.auto_restart(ctx, ut_device(), 'adb', unlock_timeout=60, confirm_timeout=12,
                                          gone=lambda: bool(seen.append(1)) or len(seen) > 2))

    def test_unknown_lock_state_falls_back_quietly(self):
        phone = FakePhone(locks=(None,))
        auto, _ = make(phone)
        ctx = FakeCtx()
        self.assertFalse(auto.auto_restart(ctx, ut_device(), 'adb', unlock_timeout=60, confirm_timeout=12))
        self.assertNotIn('Reboot', phone.shell_methods())
        self.assertFalse([e for e in ctx.logs if e.get('level') in ('warn', 'error')])
        self.assertEqual(ctx.unlock_flags, [])

    def test_session_gone_during_the_unlock_wait_falls_back(self):
        phone = FakePhone(locks=(True, None))
        auto, _ = make(phone)
        ctx = FakeCtx()
        self.assertFalse(auto.auto_restart(ctx, ut_device(), 'adb', unlock_timeout=60, confirm_timeout=12))
        self.assertNotIn('Reboot', phone.shell_methods())
        self.assertEqual(ctx.unlock_flags, [True, False])

    def test_no_adb_or_not_listed_returns_without_dbus(self):
        for device, adb, phone in ((ut_device(), None, FakePhone()),
                                   (ut_device(), 'adb', FakePhone(listed=False)),
                                   (ut_device(), 'adb', FakePhone(devices_code=1))):
            auto, _ = make(phone)
            ctx = FakeCtx()
            self.assertFalse(auto.auto_restart(ctx, device, adb, unlock_timeout=60, confirm_timeout=12))
            self.assertEqual(phone.shell_methods(), [])
            self.assertEqual(ctx.logs, [])
            self.assertEqual(ctx.requested, 0)

    def test_other_profiles_and_unknown_phones_never_use_it(self):
        iode = ut_device(fingerprint=profiles.IODEOS.fingerprint, profile='iodeos')
        for device in (iode, ut_device(fingerprint=None, profile=None), None, ut_device(serial='bad serial')):
            phone = FakePhone()
            auto, _ = make(phone)
            self.assertFalse(auto.auto_restart(FakeCtx(), device, 'adb', unlock_timeout=60, confirm_timeout=12))
            self.assertEqual(phone.shell_methods(), [])

    def test_may_reboot_refusal_sends_nothing(self):
        phone = FakePhone(locks=(False,))
        auto, _ = make(phone)
        ctx = FakeCtx()
        self.assertFalse(auto.auto_restart(ctx, ut_device(), 'adb', unlock_timeout=60, confirm_timeout=12,
                                           may_reboot=lambda: False))
        self.assertNotIn('Reboot', phone.shell_methods())
        self.assertEqual(ctx.requested, 0)

    def test_cancel_after_the_unlock_sends_no_reboot(self):
        ctx = FakeCtx()
        phone = FakePhone(locks=(False,), on_lock_check=lambda: setattr(ctx, 'cancelled', True))
        auto, _ = make(phone)
        self.assertFalse(auto.auto_restart(ctx, ut_device(), 'adb', unlock_timeout=60, confirm_timeout=12))
        self.assertNotIn('Reboot', phone.shell_methods())

    def test_module_function_uses_defaults(self):
        phone = FakePhone(locks=(False,))
        ctx = FakeCtx()
        clock = FakeClock()
        self.assertTrue(restart.auto_restart(ctx, ut_device(), 'adb', runner=phone, clock=clock,
                                             sleep=lambda s: setattr(clock, 'now', clock.now + s)))
        self.assertIs(restart.ut_session, ut_session)


class MetaCtx(FakeCtx):
    def __init__(self):
        super().__init__()
        self.restart_flags, self.restart_deadlines, self.steps = [], [], []

    def awaiting_restart(self, waiting, deadline=None):
        self.restart_flags.append(waiting)
        self.restart_deadlines.append(deadline)

    def step(self, name):
        self.steps.append(name)


class FakeWatcher:
    """boot_meta_from_preloader stand-in: reports the watch, then waits for the phone to restart.

    The preloader is caught after the session restart (catch=True), or after power_after seconds as if
    the user held Power; otherwise the watch times out after `wait` seconds.
    """

    def __init__(self, phone, events, wait=2.0, catch=True, power_after=None):
        self.phone, self.events, self.wait, self.catch, self.power_after = phone, events, wait, catch, power_after
        self.timeouts = []

    def __call__(self, serial, location, *, report, profile, timeout=None, **kwargs):
        self.timeouts.append(timeout)
        self.events.append('watching')
        report({'state': 'waiting_for_restart', 'serial': serial})
        started = time.monotonic()
        while time.monotonic() - started < self.wait:
            power = self.power_after is not None and time.monotonic() - started >= self.power_after
            if (self.phone.rebooted and self.catch) or power:
                self.events.append('preloader')
                report({'state': 'preloader_acknowledged', 'transcript': []})
                return {'port': '/dev/ttyACM0', 'usb_location': location + ':1.0'}
            time.sleep(0.005)
        raise TimeoutError('selected phone did not expose a verified META endpoint within timeout')


def quick(phone):
    return AutoRestart(phone, poll=0.01, confirm_poll=0.005)


class EnterMetaAutoRestartTests(unittest.TestCase):
    def setUp(self):
        for patcher in (mock.patch.object(meta.platform_support, 'IS_WINDOWS', False),
                        mock.patch.object(restart, 'CONFIRM_TIMEOUT', 0.05)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def enter(self, ctx, phone, watcher, adb='adb'):
        with mock.patch.object(meta, 'boot_meta_from_preloader', side_effect=watcher) as boot:
            result = meta.enter_meta(ctx, ut_device(), profiles.UBUNTU_TOUCH, adb, restarter=quick(phone))
        return result, boot

    def test_unlocked_phone_restarts_by_itself_after_the_watch_started(self):
        events = []
        phone = FakePhone(locks=(False,), events=events)
        ctx = MetaCtx()
        watcher = FakeWatcher(phone, events)
        result, boot = self.enter(ctx, phone, watcher)
        self.assertEqual(result, {'port': '/dev/ttyACM0', 'usb_location': '1-2'})
        self.assertEqual(events, ['watching', 'IsLocked', 'Reboot', 'preloader'])
        self.assertEqual(boot.call_args.args, (SERIAL, '1-2'))
        self.assertEqual(watcher.timeouts, [meta.META_WINDOW])
        self.assertEqual(ctx.restart_flags, [])  # no manual prompt
        self.assertEqual(ctx.requested, 1)
        self.assertIn('Restarting the phone', ctx.text())
        self.assertNotIn('Restart the phone now', ctx.text())

    def test_locked_phone_is_watched_before_the_unlock_wait(self):
        events = []
        phone = FakePhone(locks=(True, True, False), events=events)
        ctx = MetaCtx()
        before = time.time()
        self.enter(ctx, phone, FakeWatcher(phone, events))
        self.assertEqual(events[:2], ['watching', 'IsLocked'])  # the watch runs before the unlock prompt
        self.assertEqual(events[-2:], ['Reboot', 'preloader'])
        self.assertEqual(ctx.unlock_flags, [True, False])
        self.assertIn(UNLOCK_COPY, ctx.text())
        # the unlock prompt counts down to the end of the watch
        self.assertAlmostEqual(ctx.unlock_deadlines[0], before + meta.META_WINDOW, delta=5)
        self.assertEqual(ctx.restart_flags, [])

    def test_power_restart_during_the_unlock_wait_is_caught_at_once(self):
        events = []
        phone = FakePhone(locks=(True,), events=events)
        ctx = MetaCtx()
        started = time.monotonic()
        result, _ = self.enter(ctx, phone, FakeWatcher(phone, events, catch=False, power_after=0.05))
        self.assertLess(time.monotonic() - started, 1)
        self.assertEqual(result['port'], '/dev/ttyACM0')
        self.assertNotIn('Reboot', phone.shell_methods())
        self.assertEqual(ctx.unlock_flags, [True, False])
        self.assertEqual(ctx.restart_flags, [])  # no manual prompt after the phone was caught
        self.assertEqual(ctx.requested, 0)

    def test_unlock_wait_ends_with_the_manual_prompt_for_the_rest_of_the_watch(self):
        events = []
        phone = FakePhone(locks=(True,), events=events)
        ctx = MetaCtx()
        with mock.patch.object(restart, 'UNLOCK_TIMEOUT', 0.05):
            result, _ = self.enter(ctx, phone, FakeWatcher(phone, events, catch=False, power_after=0.2))
        self.assertEqual(result['port'], '/dev/ttyACM0')  # the Power restart came during the manual prompt
        self.assertNotIn('Reboot', phone.shell_methods())
        self.assertEqual(ctx.unlock_flags, [True, False])
        self.assertEqual(ctx.restart_flags, [True, False])
        self.assertLess(ctx.text().index('Unlock'), ctx.text().index('Restart the phone now'))
        # one deadline for the whole watch: the manual prompt counts down to the same end
        self.assertEqual(ctx.restart_deadlines[0], ctx.unlock_deadlines[0])

    def test_unlock_wait_never_outlasts_the_watch(self):
        events = []
        phone = FakePhone(locks=(True,), events=events)
        ctx = MetaCtx()
        with mock.patch.object(meta, 'META_WINDOW', 0.3):
            started = time.monotonic()
            with self.assertRaises(TimeoutError):
                self.enter(ctx, phone, FakeWatcher(phone, events, wait=0.3, catch=False))
        self.assertLess(time.monotonic() - started, 2)
        self.assertEqual(ctx.unlock_flags, [True, False])
        self.assertEqual(ctx.restart_flags, [True, False])  # the rest of the watch is the manual prompt

    def test_phone_that_stays_falls_back_to_the_manual_prompt_while_watching(self):
        events = []
        phone = FakePhone(locks=(False,), reboot_works=False)
        ctx = MetaCtx()
        with self.assertRaises(TimeoutError):
            self.enter(ctx, phone, FakeWatcher(phone, events, wait=0.15, catch=False))
        self.assertEqual(ctx.restart_flags, [True, False])
        text = ctx.text()
        self.assertLess(text.index('The phone did not restart by itself'), text.index('Restart the phone now'))

    def test_cancel_during_the_unlock_wait_restarts_and_prompts_nothing(self):
        ctx = MetaCtx()
        checks = []

        def cancel_on_second_check():
            checks.append(1)
            if len(checks) == 2:
                ctx.cancelled = True
        phone = FakePhone(locks=(True,), on_lock_check=cancel_on_second_check)
        with self.assertRaises(TimeoutError):  # the watch itself ends as before a cancel
            self.enter(ctx, phone, FakeWatcher(phone, [], wait=0.15, catch=False))
        self.assertNotIn('Reboot', phone.shell_methods())
        self.assertEqual(ctx.unlock_flags, [True, False])
        self.assertEqual(ctx.restart_flags, [])
        self.assertEqual(ctx.requested, 0)

    def test_cancel_after_the_watch_started_sends_no_restart(self):
        ctx = MetaCtx()
        phone = FakePhone(locks=(False,))

        class CancelFirst(FakeWatcher):
            def __call__(self, serial, location, *, report, profile, **kwargs):
                ctx.cancelled = True
                return super().__call__(serial, location, report=report, profile=profile, **kwargs)
        with self.assertRaises(TimeoutError):
            self.enter(ctx, phone, CancelFirst(phone, [], wait=0.1))
        self.assertFalse(phone.rebooted)
        self.assertEqual(ctx.restart_flags, [])

    def test_no_adb_keeps_the_manual_prompt_without_dbus(self):
        phone = FakePhone(listed=False)
        ctx = MetaCtx()
        before = time.time()
        with mock.patch.object(meta, 'boot_meta_from_preloader',
                               return_value={'port': '/dev/ttyACM0', 'usb_location': '1-2:1.0'}):
            meta.enter_meta(ctx, ut_device(), profiles.UBUNTU_TOUCH, 'adb', restarter=quick(phone))
        self.assertEqual(phone.shell_methods(), [])
        self.assertEqual(ctx.restart_flags, [True, False])
        self.assertAlmostEqual(ctx.restart_deadlines[0], before + meta.META_WINDOW, delta=5)

    def test_preloader_seen_before_the_confirm_never_prompts(self):
        # The phone leaves slower than the preloader appears (adb still lists it): no manual prompt.
        phone = FakePhone(locks=(False,), gone_after=10 ** 6)
        ctx = MetaCtx()
        self.enter(ctx, phone, FakeWatcher(phone, []))
        self.assertEqual(ctx.restart_flags, [])
        self.assertNotIn('did not restart', ctx.text())


if __name__ == '__main__':
    unittest.main()
