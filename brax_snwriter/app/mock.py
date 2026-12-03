"""Simulated services for --mock runs and tests. Matches the preview device in web/js/mock.js."""
import threading
import time
import uuid

from brax_snwriter.app.api import ApiError, Services
from brax_snwriter.app.bus import activity_event

MOCK_DEVICE = {
    'serial': 'BX3TEST000000001',
    'mode': 'normal',
    'mode_detail': 'ADB',
    'model': 'BraX3',
    'os_family': 'iodeos',
    'os_label': 'iodéOS 7.10',
    'fingerprint': None,
    'profile': 'iodeos',
    'supported': True,
    'unsupported_reason': None,
    'bootloader': 'locked',
    'battery': 82,
    'usb_location': None,
    'port': None,
    'chip': None,
}
JOB_KINDS = ('read_info', 'write_identity', 'restore', 'flash')
STEP_SECONDS = 0.3


class MockMonitor:
    def __init__(self, bus):
        self._bus = bus
        self._devices = [dict(MOCK_DEVICE)]
        self._selected = MOCK_DEVICE['serial']
        bus.emit(activity_event('Running with simulated devices - no phone is connected'))
        bus.emit(activity_event('Read device info: BraX3 - iodéOS 7.10 - bootloader locked - battery 82%'))

    def devices(self):
        return [dict(d) for d in self._devices]

    def selected(self):
        return self._selected

    def select(self, serial):
        if not any(d['serial'] == serial for d in self._devices):
            raise ApiError('unknown_device', f'No device {serial}')
        self._selected = serial
        self._bus.emit({'type': 'devices', 'devices': self.devices(), 'selected': serial})


class MockJobs:
    def __init__(self, bus):
        self._bus = bus
        self._job = None
        self._cancelled = set()
        self._lock = threading.Lock()

    def current(self):
        with self._lock:
            return dict(self._job) if self._job else None

    def recovery(self):
        return None

    def start(self, kind, params):
        if kind not in JOB_KINDS:
            raise ApiError('unknown_job', f'Unknown job "{kind}"')
        with self._lock:
            if self._job and self._job['state'] == 'running':
                raise ApiError('busy', 'Another job is already running')
            job_id = uuid.uuid4().hex[:12]
            self._job = {'id': job_id, 'kind': kind, 'state': 'running', 'progress': 0.0}
        self._publish()
        threading.Thread(target=self._run, args=(job_id, kind), daemon=True).start()
        return job_id

    def cancel(self, job_id):
        with self._lock:
            if not self._job or self._job['id'] != job_id or self._job['state'] != 'running':
                return False
            self._cancelled.add(job_id)
        return True

    def _publish(self):
        self._bus.emit({'type': 'job', **self.current()})

    def _run(self, job_id, kind):
        self._bus.emit(activity_event(f'Started {kind}'))
        for step in range(1, 5):
            time.sleep(STEP_SECONDS)
            if job_id in self._cancelled:
                self._finish('cancelled', f'Cancelled {kind}', 'warn')
                return
            with self._lock:
                self._job['progress'] = step / 4
            self._publish()
        self._finish('succeeded', f'Finished {kind}', 'info')

    def _finish(self, state, msg, level):
        with self._lock:
            self._job['state'] = state
        self._publish()
        self._bus.emit(activity_event(msg, level))


def build_services(bus):
    return Services(monitor=MockMonitor(bus), jobs=MockJobs(bus))
