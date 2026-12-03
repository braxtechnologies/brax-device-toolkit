import subprocess
import unittest

from brax_snwriter import ut_session
from brax_snwriter.platform_support import NO_WINDOW

SERIAL = 'BX3UTPHONE000001'
REPLY_TRUE = ('method return time=1764770000.1 sender=:1.12 -> destination=:1.80 serial=7 reply_serial=2\n'
              '   boolean true\n')
REPLY_FALSE = REPLY_TRUE.replace('true', 'false')
REPLY_VOID = 'method return time=1764770000.1 sender=:1.12 -> destination=:1.80 serial=8 reply_serial=2\n'
SERVICE_UNKNOWN = ('Error org.freedesktop.DBus.Error.ServiceUnknown: The name com.lomiri.Shell was not provided '
                   'by any .service files\n')


def runner(stdout='', stderr='', code=0, exc=None):
    calls = []

    def run(argv, **kwargs):
        calls.append((argv, kwargs))
        if exc:
            raise exc
        return subprocess.CompletedProcess(argv, code, stdout, stderr)
    run.calls = calls
    return run


class CommandTests(unittest.TestCase):
    def test_is_locked_runs_the_fixed_command_on_the_selected_serial(self):
        run = runner(REPLY_TRUE)
        self.assertIs(ut_session.is_locked('adb', SERIAL, runner=run), True)
        (argv, kwargs), = run.calls
        self.assertEqual(argv[:4], ['adb', '-s', SERIAL, 'shell'])
        self.assertEqual(len(argv), 5)
        self.assertEqual(argv[4], ut_session.SESSION_CALL + 'IsLocked')
        self.assertIn('dbus-send --session --print-reply --dest=com.lomiri.Shell /com/lomiri/Shell/Session '
                      'com.lomiri.Shell.Session.IsLocked', argv[4])
        self.assertIn('DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/$(id -u)/bus', argv[4])
        self.assertEqual(kwargs['timeout'], 10)
        self.assertEqual(kwargs['creationflags'], NO_WINDOW)
        self.assertNotIn('shell', kwargs)  # never shell=True on the PC

    def test_is_locked_parses_true_and_false(self):
        self.assertIs(ut_session.is_locked('adb', SERIAL, runner=runner(REPLY_TRUE)), True)
        self.assertIs(ut_session.is_locked('adb', SERIAL, runner=runner(REPLY_FALSE)), False)

    def test_is_locked_is_unknown_when_the_session_is_not_there_yet(self):
        self.assertIsNone(ut_session.is_locked('adb', SERIAL, runner=runner('', SERVICE_UNKNOWN, 1)))
        # adb may return 0 while dbus-send printed the error
        self.assertIsNone(ut_session.is_locked('adb', SERIAL, runner=runner(SERVICE_UNKNOWN)))

    def test_is_locked_is_unknown_on_adb_errors_and_unparseable_replies(self):
        self.assertIsNone(ut_session.is_locked('adb', SERIAL, runner=runner('', 'error: device not found', 1)))
        self.assertIsNone(ut_session.is_locked('adb', SERIAL, runner=runner(exc=OSError('no adb'))))
        self.assertIsNone(ut_session.is_locked('adb', SERIAL,
                                               runner=runner(exc=subprocess.TimeoutExpired('adb', 10))))
        self.assertIsNone(ut_session.is_locked('adb', SERIAL, runner=runner('something else\n')))
        self.assertIsNone(ut_session.is_locked('adb', SERIAL, runner=runner(REPLY_TRUE + REPLY_FALSE)))

    def test_request_reboot(self):
        run = runner(REPLY_VOID)
        self.assertTrue(ut_session.request_reboot('adb', SERIAL, runner=run))
        self.assertEqual(run.calls[0][0][4], ut_session.SESSION_CALL + 'Reboot')
        self.assertFalse(ut_session.request_reboot('adb', SERIAL, runner=runner('', SERVICE_UNKNOWN, 1)))
        self.assertFalse(ut_session.request_reboot('adb', SERIAL, runner=runner(SERVICE_UNKNOWN)))
        self.assertFalse(ut_session.request_reboot('adb', SERIAL, runner=runner(exc=OSError('no adb'))))
        self.assertFalse(ut_session.request_reboot('adb', SERIAL,
                                                   runner=runner(exc=subprocess.TimeoutExpired('adb', 10))))

    def test_invalid_serial_is_refused_before_adb_runs(self):
        run = runner(REPLY_TRUE)
        for bad in ('-s other', 'BX3;reboot00000', '', None, 'BX3UTPHONE00000$'):
            with self.assertRaises(ValueError):
                ut_session.is_locked('adb', bad, runner=run)
            with self.assertRaises(ValueError):
                ut_session.request_reboot('adb', bad, runner=run)
        self.assertEqual(run.calls, [])

    def test_only_allow_listed_methods(self):
        with self.assertRaises(ValueError):
            ut_session._call('adb', SERIAL, 'PowerOff', runner(REPLY_VOID))
        self.assertEqual(ut_session.METHODS, frozenset({'IsLocked', 'Reboot'}))


if __name__ == '__main__':
    unittest.main()
