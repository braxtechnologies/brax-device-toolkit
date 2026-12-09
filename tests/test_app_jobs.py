import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from brax_snwriter.app.api import ApiError
from brax_snwriter.app.bus import EventBus
from brax_snwriter.app.jobs import JobBusy, JobCancelled, JobRunner, NothingWritten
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

    def test_awaiting_restart_flag_is_sent_on_job_events(self):
        gate, seen = threading.Event(), threading.Event()

        def fn(ctx):
            ctx.awaiting_restart(True)
            seen.set()
            gate.wait(5)
            return {}
        self.runner.start('records.restore', fn, mutating=False)
        self.assertTrue(seen.wait(5))
        jobs = [e for e in self.bus.history() if e['type'] == 'job']
        self.assertFalse(jobs[0]['awaiting_restart'])
        self.assertTrue(jobs[-1]['awaiting_restart'])
        self.assertTrue(self.runner.current()['awaiting_restart'])
        gate.set()
        done = wait_finished(self.runner)
        self.assertFalse(done['awaiting_restart'])  # a finished job never waits for a restart
        self.assertFalse([e for e in self.bus.history() if e['type'] == 'job'][-1]['awaiting_restart'])

    def test_awaiting_unlock_flag_is_sent_and_cleared_at_the_end(self):
        gate, seen = threading.Event(), threading.Event()

        def fn(ctx):
            ctx.awaiting_unlock(True)
            seen.set()
            gate.wait(5)
            raise RuntimeError('no restart')
        self.runner.start('records.backup', fn, mutating=False)
        self.assertTrue(seen.wait(5))
        jobs = [e for e in self.bus.history() if e['type'] == 'job']
        self.assertFalse(jobs[0]['awaiting_unlock'])
        self.assertTrue(jobs[-1]['awaiting_unlock'])
        self.assertTrue(self.runner.current()['awaiting_unlock'])
        gate.set()
        done = wait_finished(self.runner)
        self.assertEqual(done['state'], 'failed')
        self.assertFalse(done['awaiting_unlock'])  # a finished job never waits for an unlock
        self.assertFalse([e for e in self.bus.history() if e['type'] == 'job'][-1]['awaiting_unlock'])

    def test_restart_deadline_follows_the_prompts_and_is_cleared_at_the_end(self):
        gate, seen = threading.Event(), threading.Event()

        def fn(ctx):
            ctx.awaiting_unlock(True, deadline=1000.0)
            ctx.awaiting_unlock(False)
            ctx.awaiting_restart(True, deadline=1060.5)
            seen.set()
            gate.wait(5)
            return {}
        self.runner.start('records.backup', fn, mutating=False)
        self.assertTrue(seen.wait(5))
        jobs = [e for e in self.bus.history() if e['type'] == 'job']
        self.assertEqual([e['restart_deadline'] for e in jobs], [None, 1000.0, None, 1060.5])
        gate.set()
        done = wait_finished(self.runner)
        self.assertIsNone(done['restart_deadline'])
        self.assertIsNone([e for e in self.bus.history() if e['type'] == 'job'][-1]['restart_deadline'])

    def test_restart_requested_flag_is_sent_and_kept_after_the_end(self):
        gate, seen = threading.Event(), threading.Event()

        def fn(ctx):
            ctx.restart_requested()
            seen.set()
            gate.wait(5)
            raise JobCancelled()
        self.runner.start('records.dump', fn, mutating=False)
        self.assertTrue(seen.wait(5))
        jobs = [e for e in self.bus.history() if e['type'] == 'job']
        self.assertFalse(jobs[0]['restart_requested'])
        self.assertTrue(jobs[-1]['restart_requested'])
        gate.set()
        job = wait_finished(self.runner)
        self.assertEqual(job['state'], 'cancelled')
        # The screens decide on the Power hint from it, so the finished event still carries it.
        self.assertTrue([e for e in self.bus.history() if e['type'] == 'job'][-1]['restart_requested'])

    def test_failed_job_event_names_its_record_dir(self):
        folder = self.root / 'dumps' / 'r1'

        def fn(ctx):
            ctx.record_dir = folder
            raise ValueError('boom')
        self.runner.start('records.dump', fn, mutating=False)
        job = wait_finished(self.runner)
        self.assertEqual((job['state'], job['record_dir']), ('failed', str(folder)))
        failed = [e for e in self.bus.history() if e['type'] == 'job'][-1]
        self.assertEqual(failed['record_dir'], str(folder))
        self.runner.start('other', lambda ctx: {}, mutating=False)
        self.assertIsNone(wait_finished(self.runner)['record_dir'])

    def test_failure_without_a_message_names_the_exception(self):
        def fn(ctx):
            raise ValueError()
        self.runner.start('write', fn, mutating=False)
        job = wait_finished(self.runner)
        self.assertEqual(job['error'], 'ValueError')
        self.assertIn('Failed write: ValueError', [e['msg'] for e in self.bus.history() if e['type'] == 'activity'])

        def refused(ctx):
            raise NothingWritten()
        self.runner.start('write', refused, mutating=True)
        self.assertEqual(wait_finished(self.runner)['error'], 'NothingWritten')

    @unittest.skipUnless(hasattr(__import__('time'), 'tzset'), 'needs time.tzset')
    def test_job_activity_is_stamped_in_local_time_like_other_activity(self):
        import os
        import time
        old = os.environ.get('TZ')
        os.environ['TZ'] = 'IST-5:30'
        time.tzset()
        try:
            self.runner.start('read', lambda ctx: {}, mutating=False)
            wait_finished(self.runner)
            stamps = [e['ts'] for e in self.bus.history() if e['type'] == 'activity']
        finally:
            if old is None:
                os.environ.pop('TZ', None)
            else:
                os.environ['TZ'] = old
            time.tzset()
        self.assertTrue(stamps)
        self.assertTrue(all(ts.endswith('+05:30') for ts in stamps), stamps)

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
            raise JobCancelled()
        job_id = self.runner.start('read', fn, mutating=False)
        started.wait(5)
        self.assertTrue(self.runner.cancel(job_id))
        self.assertEqual(wait_finished(self.runner)['state'], 'cancelled')
        self.assertFalse(self.runner.cancel(job_id))

    def test_a_write_cancelled_before_anything_was_written_leaves_no_lock(self):
        def fn(ctx):
            exc = JobCancelled()
            exc.nothing_written = True
            raise exc
        self.runner.start('write', fn, mutating=True)
        job = wait_finished(self.runner)
        self.assertEqual(job['state'], 'cancelled')
        self.assertFalse(job.get('recovery_required'))
        self.assertTrue(job['nothing_written'])
        self.assertIsNone(self.runner.recovery())

    def test_a_write_cancelled_later_keeps_the_lock(self):
        def fn(ctx):
            raise JobCancelled()
        self.runner.start('write', fn, mutating=True)
        job = wait_finished(self.runner)
        self.assertEqual(job['state'], 'cancelled')
        self.assertTrue(job['recovery_required'])
        self.assertIsNotNone(self.runner.recovery())

    def test_clear_recovery_refused_while_job_running(self):
        self.runner.start('write', lambda ctx: 1 / 0, mutating=True)
        wait_finished(self.runner)
        gate = threading.Event()
        self.runner.start('read', lambda ctx: gate.wait(5) and {}, mutating=False)
        with self.assertRaises(JobBusy):
            self.runner.clear_recovery('x')
        self.assertTrue(self.marker.exists())
        gate.set()
        wait_finished(self.runner)

    def test_marker_unlink_failure_still_publishes_final_state(self):
        with mock.patch.object(Path, 'unlink', side_effect=PermissionError('locked')):
            self.runner.start('write', lambda ctx: {}, mutating=True)
            job = wait_finished(self.runner)
        self.assertEqual(job['state'], 'done')
        self.assertTrue(job['recovery_required'])
        self.assertTrue(self.marker.exists())

    def test_late_cancel_does_not_hide_completed_write(self):
        def fn(ctx):
            self.runner.cancel(job_id_box[0])
            return {'written': True}
        job_id_box = [None]
        started = threading.Event()
        job_id_box[0] = self.runner.start('write', lambda ctx: started.wait(5) and fn(ctx), mutating=True)
        started.set()
        job = wait_finished(self.runner)
        self.assertEqual(job['state'], 'done')
        self.assertFalse(self.marker.exists())

    def test_job_cancelled_exception_keeps_marker(self):
        def fn(ctx):
            raise JobCancelled()
        self.runner.start('write', fn, mutating=True)
        job = wait_finished(self.runner)
        self.assertEqual(job['state'], 'cancelled')
        self.assertTrue(job['recovery_required'])
        self.assertTrue(self.marker.exists())

    def test_nothing_written_fails_without_recovery_lock(self):
        def fn(ctx):
            self.assertTrue(self.marker.exists())  # still written before fn runs
            raise NothingWritten('Refused. Nothing was written.')
        self.runner.start('write', fn, mutating=True)
        job = wait_finished(self.runner)
        self.assertEqual((job['state'], job['error']), ('failed', 'Refused. Nothing was written.'))
        self.assertIs(job['recovery_required'], False)
        self.assertTrue(job['nothing_written'])
        self.assertFalse(self.marker.exists())
        self.assertIsNone(self.runner.recovery())
        self.runner.start('write', lambda ctx: {}, mutating=True)  # not locked
        self.assertEqual(wait_finished(self.runner)['state'], 'done')

    def test_nothing_written_in_read_only_job_is_a_plain_failure(self):
        self.runner.start('read', lambda ctx: (_ for _ in ()).throw(NothingWritten('no')), mutating=False)
        job = wait_finished(self.runner)
        self.assertEqual(job['state'], 'failed')
        self.assertNotIn('recovery_required', job)
        self.assertFalse(self.marker.exists())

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

    def test_progress_without_log_sends_only_the_job_event(self):
        def fn(ctx):
            ctx.progress(1, 4)
            ctx.progress(40, 100, log=False)
            return {}
        self.runner.start('read', fn, mutating=False)
        wait_finished(self.runner)
        jobs = [e for e in self.bus.history() if e['type'] == 'job']
        self.assertTrue(any((e['done'], e['total']) == (40, 100) for e in jobs))
        activity = [e['msg'] for e in self.bus.history() if e['type'] == 'activity']
        self.assertIn('1/4', activity)  # the default keeps logging, as before
        self.assertNotIn('40/100', activity)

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
