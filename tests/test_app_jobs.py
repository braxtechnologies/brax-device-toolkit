import json
import tempfile
import threading
import unittest
from pathlib import Path

from brax_snwriter.app.api import ApiError
from brax_snwriter.app.bus import EventBus
from brax_snwriter.app.jobs import JobBusy, JobRunner
from brax_snwriter.session import IndeterminateWrite


def wait_finished(runner, timeout=5):
    deadline = threading.Event()
    for _ in range(int(timeout / 0.01)):
        job = runner.current()
        if job and job['state'] != 'running':
            return job
        deadline.wait(0.01)
    raise AssertionError('job did not finish')


class JobRunnerTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.bus = EventBus()
        self.runner = JobRunner(self.bus, self.root)
        self.marker = self.root / 'recovery-required.json'

    def test_second_job_rejected_while_running(self):
        gate = threading.Event()
        self.runner.start('a', lambda ctx: gate.wait(5) and {}, mutating=False)
        with self.assertRaises(JobBusy):
            self.runner.start('b', lambda ctx: {}, mutating=False)
        gate.set()
        wait_finished(self.runner)

    def test_mutating_job_failure_keeps_recovery_marker(self):
        def fn(ctx):
            self.assertTrue(self.marker.exists())  # written before fn runs
            raise IndeterminateWrite('unknown')
        self.runner.start('write', fn, mutating=True)
        job = wait_finished(self.runner)
        self.assertEqual(job['state'], 'failed')
        self.assertIn('unknown', job['error'])
        self.assertTrue(self.marker.exists())
        self.assertEqual(self.runner.recovery()['kind'], 'write')
        failed = [e for e in self.bus.history() if e['type'] == 'job' and e['state'] == 'failed'][-1]
        self.assertTrue(failed['recovery_required'])

    def test_success_clears_marker(self):
        self.runner.start('write', lambda ctx: {'ok': 1}, mutating=True)
        job = wait_finished(self.runner)
        self.assertEqual((job['state'], job['result']), ('done', {'ok': 1}))
        self.assertFalse(self.marker.exists())
        self.assertIsNone(self.runner.recovery())

    def test_recovery_marker_survives_restart(self):
        self.runner.start('write', lambda ctx: 1 / 0, mutating=True)
        wait_finished(self.runner)
        again = JobRunner(EventBus(), self.root)
        self.assertIsNotNone(again.recovery())
        again.clear_recovery('checked by hand')
        self.assertIsNone(again.recovery())
        self.assertFalse(self.marker.exists())

    def test_mutating_job_blocked_while_recovery_pending(self):
        self.runner.start('write', lambda ctx: 1 / 0, mutating=True)
        wait_finished(self.runner)
        with self.assertRaises(ApiError) as ctx:
            self.runner.start('write', lambda c: {}, mutating=True)
        self.assertEqual(ctx.exception.code, 'recovery_required')

    def test_read_only_job_allowed_while_recovery_pending(self):
        self.runner.start('write', lambda ctx: 1 / 0, mutating=True)
        wait_finished(self.runner)
        self.runner.start('read', lambda c: {'v': 1}, mutating=False)
        self.assertEqual(wait_finished(self.runner)['state'], 'done')
        self.assertTrue(self.marker.exists())

    def test_cancel_sets_flag_and_reports_cancelled(self):
        started = threading.Event()

        def fn(ctx):
            started.set()
            while not ctx.cancelled:
                threading.Event().wait(0.005)
            return {}
        job_id = self.runner.start('read', fn, mutating=False)
        started.wait(5)
        self.assertTrue(self.runner.cancel(job_id))
        self.assertEqual(wait_finished(self.runner)['state'], 'cancelled')
        self.assertFalse(self.runner.cancel(job_id))

    def test_step_and_progress_events(self):
        def fn(ctx):
            ctx.step('Reading')
            ctx.progress(1, 4)
            return {}
        self.runner.start('read', fn, mutating=False)
        wait_finished(self.runner)
        jobs = [e for e in self.bus.history() if e['type'] == 'job']
        self.assertEqual(jobs[0]['state'], 'running')
        self.assertTrue(any(e['step'] == 'Reading' for e in jobs))
        self.assertTrue(any((e['done'], e['total']) == (1, 4) for e in jobs))
        self.assertEqual(jobs[-1]['state'], 'done')

    def test_events_written_to_activity_file(self):
        self.runner.start('read', lambda ctx: ctx.step('Reading') or {}, mutating=False)
        wait_finished(self.runner)
        files = list((self.root / 'activity').glob('*.txt'))
        self.assertEqual(len(files), 1)
        lines = [json.loads(line) for line in files[0].read_text(encoding='utf-8').splitlines()]
        self.assertTrue(all(e['type'] == 'activity' and e['job_id'] for e in lines))
        self.assertEqual([e['level'] for e in lines][-1], 'ok')
        self.assertTrue(any(e['msg'] == 'Reading' for e in lines))
        bus_activity = [e for e in self.bus.history() if e['type'] == 'activity']
        self.assertEqual(len(bus_activity), len(lines))


if __name__ == '__main__':
    unittest.main()
