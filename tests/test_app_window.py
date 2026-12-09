import sys
import tempfile
import threading
import unittest
from pathlib import Path

from brax_snwriter.app import window
from brax_snwriter.app.bus import EventBus
from brax_snwriter.app.jobs import JobRunner
from brax_snwriter.app.window import closing_guard


class ClosingGuardTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.bus = EventBus()
        self.jobs = JobRunner(self.bus, Path(tmp.name))

    def test_window_closes_without_a_running_job(self):
        self.assertTrue(closing_guard(self.jobs, self.bus)())
        self.assertTrue(closing_guard(None, self.bus)())

    def test_window_stays_open_while_a_job_runs(self):
        gate = threading.Event()
        self.jobs.start('identity.write', lambda ctx: gate.wait(5) and {}, mutating=False)
        try:
            self.assertFalse(closing_guard(self.jobs, self.bus)())
            for _ in range(500):  # the warning is sent from another thread
                warns = [e for e in self.bus.history() if e['type'] == 'activity' and e['level'] == 'warn']
                if warns:
                    break
                gate.wait(0.01)
            self.assertIn('identity.write', warns[-1]['msg'])
            self.assertIn('stays open', warns[-1]['msg'])
        finally:
            gate.set()
            self.wait_finished()

    def wait_finished(self):
        # The job writes the activity log in the data root until it reports a final state;
        # wait for that before the temporary directory is removed.
        for _ in range(500):
            job = self.jobs.current()
            if job is None or job['state'] != 'running':
                return
            threading.Event().wait(0.01)
        self.fail('job did not finish')


class WindowIconTests(unittest.TestCase):
    def test_the_windows_icon_is_shipped(self):
        self.assertTrue(window.APP_ICON_WINDOWS.is_file())
        self.assertEqual(window.APP_ICON_WINDOWS.read_bytes()[:4], b'\x00\x00\x01\x00')   # an .ico file

    def test_a_window_without_a_native_handle_keeps_its_icon(self):
        class NoNative:
            @property
            def native(self):
                raise RuntimeError('no native window')
        self.assertFalse(window.window_icon_setter(NoNative())())
        self.assertFalse(window.window_icon_setter(NoNative(), Path('missing.ico'))())

    @unittest.skipUnless(sys.platform == 'win32', 'the taskbar identity is a Windows matter')
    def test_the_process_gets_its_own_taskbar_identity(self):
        self.assertTrue(window.claim_taskbar_identity())


if __name__ == '__main__':
    unittest.main()
