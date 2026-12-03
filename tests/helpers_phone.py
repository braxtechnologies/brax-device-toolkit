"""Shared fakes for tests of the Ubuntu Touch automatic restart (ut_session, services/restart)."""
import subprocess

SERIAL = 'BX3UTPHONE000001'
OTHER = 'BX3UTPHONE000002'


class FakePhone:
    """subprocess.run stand-in for adb with an Ubuntu Touch phone behind it."""

    def __init__(self, locks=(False,), listed=True, reboot_works=True, gone_after=1, reboot_code=0,
                 devices_code=0, on_lock_check=None, serial=SERIAL, events=None):
        self.serial = serial
        self.events = events            # if a list: shell method names are appended in call order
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
        if self.events is not None:
            self.events.append(method)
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
