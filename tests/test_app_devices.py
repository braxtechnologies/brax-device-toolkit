import json
import subprocess
import tempfile
import unittest
from dataclasses import asdict
from pathlib import Path
from types import SimpleNamespace

from brax_snwriter.app.api import ApiError
from brax_snwriter.app.devices import DeviceMonitor, DeviceSnapshot, classify
from brax_snwriter.profiles import BASEOS

FIXTURES = Path(__file__).parent / 'fixtures' / 'devices'
IODE = json.loads((FIXTURES / 'iodeos.json').read_text(encoding='utf-8'))
UT = json.loads((FIXTURES / 'ubuntu-touch.json').read_text(encoding='utf-8'))


class Bus:
    def __init__(self):
        self.events = []

    def emit(self, event):
        self.events.append(event)


def fake_runner(listing, props_by_serial=None, battery=82, fail=()):
    def run(args, **kwargs):
        def done(out='', code=0):
            return subprocess.CompletedProcess(args, code, out, '')
        if args[1:] == ['devices', '-l']:
            return done(listing)
        serial = args[2]
        if serial in fail:
            return done('', 1)
        if args[-1] == 'getprop':
            return done(''.join(f'[{k}]: [{v}]\n' for k, v in props_by_serial[serial].items()))
        return done(f'Current Battery Service state:\n  level: {battery}\n')
    return run


def monitor(runner=None, ports=lambda: [], adb='/usr/bin/adb', root=None):
    bus = Bus()
    root = root or tempfile.mkdtemp()
    mon = DeviceMonitor(bus, lambda: adb, runner=runner or fake_runner(''), ports=ports,
                        usb_root=root, location_fn=lambda serial, root=None: '1-2')
    return mon, bus


def port(pid, device='/dev/ttyACM0', serial=None):
    return SimpleNamespace(vid=0x0e8d, pid=pid, device=device, serial_number=serial, location='1-2:1.1')


class ClassifyTests(unittest.TestCase):
    def test_classify_iodeos_fixture(self):
        self.assertEqual(classify(IODE['props']), ('iodeos', 'iodéOS 7.10', True, None))

    def test_iodeos_any_build_number(self):
        props = {'ro.build.fingerprint': 'BraX/lineage_brax3/brax3:16/BP4A.260101.001/140:user/release-keys'}
        self.assertEqual(classify(props)[0], 'iodeos')

    def test_classify_ubuntu_touch_fixture(self):
        family, label, supported, reason = classify(UT['props'])
        self.assertEqual((family, supported, reason), ('ubuntu-touch', True, None))
        self.assertIn('Ubuntu Touch', label)

    def test_classify_baseos_unsupported(self):
        props = {'ro.build.fingerprint': BASEOS.fingerprint}
        self.assertEqual(classify(props), ('baseos', BASEOS.label, False,
                                           'BaseOS is not supported in this beta'))

    def test_classify_unknown_fingerprint_unsupported(self):
        self.assertEqual(classify({'ro.build.fingerprint': 'x/y/z'}),
                         ('unknown', '', False, 'This OS build is not recognised'))
        # Looks like iodéOS (display id or a fingerprint of another build), but no profile matches.
        loose = {'ro.build.fingerprint': 'x/y/z', 'ro.build.display.id': 'iode-7.10-20261201'}
        self.assertEqual(classify(loose), ('iodeos', 'iodéOS 7.10', False, 'This iodéOS build is not recognised'))
        other = {'ro.build.fingerprint': 'BraX/lineage_brax3/brax3:16/BP4A.260101.001/140:user/release-keys'}
        self.assertEqual(classify(other)[2:], (False, 'This iodéOS build is not recognised'))

    def test_unrecognised_iodeos_build_has_no_profile(self):
        serial = IODE['props']['ro.serialno']
        props = {**IODE['props'], 'ro.build.fingerprint': 'BraX/lineage_brax3/brax3:16/BP4A.260101.001/140:user/release-keys'}
        mon, _ = monitor(fake_runner(IODE['adb_devices'], {serial: props}))
        (snap,) = mon.snapshot()
        self.assertEqual((snap.os_family, snap.profile, snap.supported), ('iodeos', None, False))
        mon, _ = monitor(fake_runner(IODE['adb_devices'], {serial: IODE['props']}))
        self.assertEqual(mon.snapshot()[0].profile, 'iodeos')


class MonitorTests(unittest.TestCase):
    def test_snapshot_normal_from_adb(self):
        serial = IODE['props']['ro.serialno']
        mon, bus = monitor(fake_runner(IODE['adb_devices'], {serial: IODE['props']}, IODE['battery']))
        (snap,) = mon.snapshot()
        self.assertEqual((snap.mode, snap.mode_detail, snap.serial), ('normal', 'ADB', serial))
        self.assertEqual((snap.battery, snap.bootloader, snap.os_family, snap.supported),
                         (85, 'locked', 'iodeos', True))
        self.assertEqual((snap.model, snap.usb_location), ('BraX3', '1-2'))
        self.assertEqual(snap.os_label, 'iodéOS 7.10')
        self.assertEqual(bus.events[-1]['type'], 'devices')
        self.assertEqual(bus.events[-1]['selected'], serial)

    def test_windows_location_is_looked_up_once_per_phone(self):
        serial, props = IODE['props']['ro.serialno'], IODE['props']
        lookups = []

        def lookup(found):
            lookups.append(found)
            if isinstance(found, Exception):
                raise found
            return found
        replies = iter([ValueError('not yet'), '1-4', '1-4'])
        listing = {'now': f'{serial}\tdevice usb:1-4 transport_id:5\n'}
        runner = fake_runner(None, {serial: props})

        def run(args, **kwargs):
            if args[1:] == ['devices', '-l']:
                return subprocess.CompletedProcess(args, 0, listing['now'], '')
            return runner(args, **kwargs)
        mon = DeviceMonitor(Bus(), lambda: '/usr/bin/adb', runner=run, ports=lambda: [], usb_root=None,
                            windows_location_fn=lambda s: lookup(next(replies)))
        self.assertIsNone(mon.snapshot()[0].usb_location)       # failed: not retried on every poll
        self.assertIsNone(mon.snapshot()[0].usb_location)
        self.assertEqual(len(lookups), 1)
        mon._windows_locations[serial] = (None, -1e9)          # the retry delay has passed
        self.assertEqual(mon.snapshot()[0].usb_location, '1-4')
        self.assertEqual(mon.snapshot()[0].usb_location, '1-4')  # kept while the phone is listed
        self.assertEqual(len(lookups), 2)
        listing['now'] = ''                                     # unplugged: looked up again when back
        mon.snapshot()
        listing['now'] = f'{serial}\tdevice usb:1-4 transport_id:6\n'
        self.assertEqual(mon.snapshot()[0].usb_location, '1-4')
        self.assertEqual(len(lookups), 3)

    def test_unchanged_poll_emits_once(self):
        serial = IODE['props']['ro.serialno']
        mon, bus = monitor(fake_runner(IODE['adb_devices'], {serial: IODE['props']}))
        mon.snapshot()
        mon.snapshot()
        self.assertEqual(len(bus.events), 1)

    def test_snapshot_flash_chip_only(self):
        mon, _ = monitor(ports=lambda: [port(0x0003)])
        (snap,) = mon.snapshot()
        self.assertEqual((snap.mode, snap.mode_detail, snap.serial, snap.chip, snap.port),
                         ('flash', 'BROM', None, 'MT6835', '/dev/ttyACM0'))

    def test_meta_port(self):
        mon, _ = monitor(ports=lambda: [port(0x200e)])
        (snap,) = mon.snapshot()
        self.assertEqual((snap.mode, snap.mode_detail, snap.supported), ('meta', 'META', False))
        self.assertTrue(snap.unsupported_reason)

    def test_snapshot_none_when_no_ports_or_adb(self):
        mon, bus = monitor(adb=None)
        self.assertEqual(mon.snapshot(), [])
        self.assertIsNone(mon.selected())
        self.assertIn('not found', mon.adb_error())
        mon.snapshot()
        self.assertEqual([e['level'] for e in bus.events if e['type'] == 'activity'], ['warn'])

    def test_adb_devices_failure_is_reported_once_per_change(self):
        state = {'fail': 'cannot connect to daemon'}

        def run(args, **kwargs):
            if state['fail']:
                return subprocess.CompletedProcess(args, 1, '', state['fail'])
            return subprocess.CompletedProcess(args, 0, 'List of devices attached\n', '')
        mon, bus = monitor(run)
        self.assertIsNone(mon.adb_error())
        for _ in range(3):
            self.assertEqual(mon.snapshot(), [])
        activity = [e for e in bus.events if e['type'] == 'activity']
        self.assertEqual(len(activity), 1)
        self.assertEqual(activity[0]['level'], 'warn')
        self.assertIn('cannot connect to daemon', activity[0]['msg'])
        self.assertIn('cannot connect to daemon', mon.adb_error())
        devices_events = [e for e in bus.events if e['type'] == 'devices']
        self.assertIn('cannot connect to daemon', devices_events[-1]['adb_error'])
        state['fail'] = 'protocol fault'
        mon.snapshot()
        mon.snapshot()
        self.assertEqual(len([e for e in bus.events if e['type'] == 'activity']), 2)
        state['fail'] = None
        mon.snapshot()
        self.assertIsNone(mon.adb_error())
        self.assertIsNone([e for e in bus.events if e['type'] == 'devices'][-1]['adb_error'])
        self.assertEqual([e['level'] for e in bus.events if e['type'] == 'activity'][-1], 'ok')

    def test_two_devices_listed_and_selection_kept(self):
        listing = 'List of devices attached\nAAA\tdevice\nBBB\tdevice\n'
        props = {s: {**IODE['props'], 'ro.serialno': s} for s in ('AAA', 'BBB')}
        mon, bus = monitor(fake_runner(listing, props))
        self.assertEqual([d.serial for d in mon.snapshot()], ['AAA', 'BBB'])
        mon.select('BBB')
        mon.snapshot()
        self.assertEqual(mon.selected().serial, 'BBB')
        self.assertEqual(bus.events[-1]['selected'], 'BBB')
        with self.assertRaises(ApiError) as ctx:
            mon.select('ZZZ')
        self.assertEqual(ctx.exception.code, 'unknown_device')

    def test_selection_falls_back_when_device_leaves(self):
        listing = ['List of devices attached\nAAA\tdevice\nBBB\tdevice\n']
        props = {s: {**IODE['props'], 'ro.serialno': s} for s in ('AAA', 'BBB')}
        run = lambda args, **kw: fake_runner(listing[0], props)(args, **kw)
        mon, _ = monitor(run)
        mon.snapshot()
        mon.select('BBB')
        listing[0] = 'List of devices attached\nAAA\tdevice\n'
        mon.snapshot()
        self.assertEqual(mon.selected().serial, 'AAA')

    def test_unauthorized_state(self):
        mon, _ = monitor(fake_runner('List of devices attached\nAAA\tunauthorized\n'))
        (snap,) = mon.snapshot()
        self.assertEqual((snap.mode, snap.serial, snap.supported), ('unauthorized', 'AAA', False))
        self.assertTrue(snap.unsupported_reason)

    def test_adb_failure_is_unresponsive(self):
        mon, _ = monitor(fake_runner('List of devices attached\nAAA\tdevice\n', fail=('AAA',)))
        (snap,) = mon.snapshot()
        self.assertEqual((snap.mode, snap.supported), ('unresponsive', False))
        self.assertTrue(snap.unsupported_reason)

    def test_usb_only_phone_is_unidentified(self):
        root = Path(tempfile.mkdtemp())
        dev = root / '1-2'
        dev.mkdir()
        for name, value in (('idVendor', '0e8d'), ('idProduct', '201c'), ('serial', 'UT1')):
            (dev / name).write_text(value)
        mon, _ = monitor(root=str(root), adb=None)
        (snap,) = mon.snapshot()
        self.assertEqual((snap.mode, snap.os_family, snap.supported, snap.serial), ('normal', 'unknown', False, 'UT1'))
        self.assertIn('Ubuntu Touch', snap.unsupported_reason)

    def test_pause_stops_background_polling(self):
        mon, _ = monitor(ports=lambda: [port(0x0003)])
        mon.pause()
        mon.start()
        mon._stop.wait(0.2)
        mon.stop()
        self.assertEqual(mon.devices(), [])

    def test_snapshot_dataclass_shape(self):
        self.assertEqual(set(asdict(DeviceSnapshot())), {
            'serial', 'mode', 'mode_detail', 'model', 'os_family', 'os_label', 'fingerprint', 'profile',
            'supported', 'unsupported_reason', 'bootloader', 'battery', 'usb_location', 'port', 'chip'})


class DedupeAndApiTests(unittest.TestCase):
    def _sysfs(self, name, pid, serial=None):
        root = Path(tempfile.mkdtemp())
        dev = root / name
        dev.mkdir()
        (dev / 'idVendor').write_text('0e8d')
        (dev / 'idProduct').write_text(pid)
        if serial:
            (dev / 'serial').write_text(serial)
        return root

    def test_sysfs_entry_with_same_location_is_not_duplicated(self):
        serial = IODE['props']['ro.serialno']
        root = self._sysfs('1-2', '201c')  # no serial file, same location as the ADB phone
        mon, _ = monitor(fake_runner(IODE['adb_devices'], {serial: IODE['props']}), root=str(root))
        self.assertEqual(len(mon.snapshot()), 1)

    def test_ut_usb_function_201d_listed(self):
        mon, _ = monitor(root=str(self._sysfs('1-3', '201d', 'UT1')), adb=None)
        (snap,) = mon.snapshot()
        self.assertEqual(snap.serial, 'UT1')

    def test_ut_fixture_with_adb(self):
        serial = UT['props']['ro.serialno']
        mon, _ = monitor(fake_runner(UT['adb_devices'], {serial: UT['props']}, battery=''))
        (snap,) = mon.snapshot()
        self.assertEqual((snap.os_family, snap.supported, snap.battery), ('ubuntu-touch', True, None))

    def test_ut_battery_comes_from_the_kernel_gauge(self):
        # Ubuntu Touch has no dumpsys; the level is read from the power supply class.
        serial = UT['props']['ro.serialno']
        base = fake_runner(UT['adb_devices'], {serial: UT['props']})

        def run(args, **kwargs):
            if args[-2:] == ['dumpsys', 'battery']:
                return subprocess.CompletedProcess(args, 127, 'bash: line 1: dumpsys: command not found\n', '')
            if args[-2:] == ['cat', '/sys/class/power_supply/battery/capacity']:
                return subprocess.CompletedProcess(args, 0, '87\n', '')
            return base(args, **kwargs)

        mon, _ = monitor(run)
        (snap,) = mon.snapshot()
        self.assertEqual((snap.os_family, snap.battery), ('ubuntu-touch', 87))

    def test_api_state_and_select_with_real_monitor(self):
        from brax_snwriter.app.api import Api, Services
        listing = 'List of devices attached\nAAA\tdevice\nBBB\tdevice\n'
        props = {s: {**IODE['props'], 'ro.serialno': s} for s in ('AAA', 'BBB')}
        mon, bus = monitor(fake_runner(listing, props))
        mon.snapshot()
        api = Api(Services(monitor=mon), bus, tempfile.mkdtemp())
        self.assertEqual(api.get_state()['device'], asdict(mon.selected()))
        self.assertEqual(len(api.get_state()['devices']), 2)
        self.assertIsNone(api.get_state()['adb_error'])
        api.select_device('BBB')
        self.assertEqual(api.get_state()['device']['serial'], 'BBB')
        with self.assertRaises(ApiError) as ctx:
            api.select_device('ZZZ')
        self.assertEqual(ctx.exception.code, 'unknown_device')
