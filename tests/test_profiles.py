import struct
import sys
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch
from brax_snwriter import profiles
from brax_snwriter.device_connection import boot_meta_from_preloader, return_normal
from brax_snwriter.framing import decode

SERIAL = 'BRAXUNIT00000001'
UT = profiles.UBUNTU_TOUCH


def fake_pyserial(ports):
    serial = ModuleType('serial')
    tools = ModuleType('serial.tools')
    tools.list_ports = ports
    serial.tools = tools
    return patch.dict(sys.modules, {'serial': serial, 'serial.tools': tools})


class ProfileTests(unittest.TestCase):
    def test_unknown_firmware_is_refused(self):
        with self.assertRaises(ValueError):
            profiles.by_fingerprint('some/other:13/build:user/release-keys')

    def test_ubuntu_touch_build_number_may_vary_but_nothing_else(self):
        newer = UT.fingerprint.replace('/1107:', '/1114:')
        self.assertIs(profiles.by_fingerprint(newer, 'imei'), UT)
        for other in (UT.fingerprint.replace('userdebug', 'user'), UT.fingerprint + 'x',
                      UT.fingerprint.replace('k6835v1_64:13', 'k6835v1_64:14'),
                      UT.fingerprint.replace('/1107:', '/:'), None):
            with self.assertRaises(ValueError):
                profiles.by_fingerprint(other)
        self.assertFalse(profiles.BASEOS.matches(profiles.BASEOS.fingerprint.replace('/58:', '/59:')))

    def test_ubuntu_touch_is_limited_to_imei_records(self):
        self.assertIs(profiles.by_fingerprint(UT.fingerprint, 'imei'), UT)
        for family in ('serial', 'mac'):
            with self.assertRaises(ValueError):
                profiles.by_fingerprint(UT.fingerprint, family)
        self.assertIs(profiles.by_fingerprint(profiles.BASEOS.fingerprint, 'serial'), profiles.BASEOS)


class IodeosProfileTests(unittest.TestCase):
    def test_iodeos_fixture_matches_profile(self):
        import json
        from pathlib import Path
        data = json.loads((Path(__file__).parent/'fixtures'/'devices'/'iodeos.json').read_text())
        iode = profiles.IODEOS
        self.assertIs(profiles.by_fingerprint(data['props']['ro.build.fingerprint']), iode)
        self.assertIs(profiles.by_fingerprint(data['meta_fingerprint']), iode)
        self.assertIs(profiles.by_name('iodeos'), iode)
        self.assertEqual((iode.meta_interface, iode.adb), (data['meta_interface'], True))
        self.assertIs(profiles.by_fingerprint(iode.fingerprint.replace('/130:', '/131:')), iode)
        for other in (iode.fingerprint.replace('user/', 'userdebug/'), iode.fingerprint.replace('BP4A.251205.006', 'BP4A.260101.001')):
            with self.assertRaises(ValueError):
                profiles.by_fingerprint(other)

    def test_iodeos_identity_stays_disabled_until_hardware_verified(self):
        self.assertEqual(profiles.IODEOS.operations, frozenset())
        with self.assertRaises(ValueError):
            profiles.by_fingerprint(profiles.IODEOS.fingerprint, 'imei')


class UbuntuTouchConnectionTests(unittest.TestCase):
    def enter(self, *, fingerprint=UT.fingerprint, meta_location='3-4:1.0'):
        ports = MagicMock()
        pre = SimpleNamespace(vid=0x0e8d, pid=0x2000, location='3-4:1.0', device='/dev/ttyACM0')
        ap = SimpleNamespace(vid=0x0e8d, pid=0x200e, location=meta_location, device='/dev/ttyACM0')
        ports.comports.side_effect = [[], [], [pre], [], [ap]] + [[ap]] * 50
        with fake_pyserial(ports), \
             patch('brax_snwriter.device_connection.subprocess.Popen') as popen, \
             patch('brax_snwriter.device_connection.subprocess.check_output') as adb, \
             patch('brax_snwriter.device_connection.open_serial') as opened, \
             patch('brax_snwriter.device_connection.enter_meta', return_value=['READY', 'ATEMATEX']), \
             patch('brax_snwriter.device_connection.MetaSession') as session, \
             patch('brax_snwriter.device_connection.time.sleep'), \
             patch('brax_snwriter.device_connection.time.monotonic', side_effect=range(1000)):
            silent = [TimeoutError('META response timed out')] if getattr(self, 'silent_first', False) else []
            session.return_value.property.side_effect = silent + [SERIAL, fingerprint]
            try:
                return boot_meta_from_preloader(SERIAL, '3-4', timeout=30)
            finally:
                popen.assert_not_called()
                adb.assert_not_called()
                self.opened = [c.args[0] for c in opened.call_args_list]

    def test_entry_uses_no_adb_and_meta_interface_zero(self):
        result = self.enter()
        self.assertEqual((result['state'], result['port'], result['fingerprint']),
                         ('meta_verified', '/dev/ttyACM0', UT.fingerprint))

    def test_entry_waits_for_meta_service_behind_an_open_port(self):
        self.silent_first = True
        result = self.enter()
        self.assertEqual(result['state'], 'meta_verified')
        self.assertEqual(self.opened, ['/dev/ttyACM0'] * 3)  # preloader, silent try, answer

    def test_entry_rejects_other_firmware(self):
        with self.assertRaises(ValueError):
            self.enter(fingerprint=profiles.BASEOS.fingerprint)

    def test_entry_ignores_baseos_meta_interface(self):
        with self.assertRaises(TimeoutError):
            self.enter(meta_location='3-4:1.1')
        self.assertEqual(self.opened, ['/dev/ttyACM0'])  # preloader only

    def test_waiting_for_the_restart_stops_when_cancelled(self):
        from brax_snwriter.device_connection import WaitCancelled
        ports = MagicMock()
        ports.comports.return_value = []
        asked = []
        with fake_pyserial(ports), patch('brax_snwriter.device_connection.open_serial') as opened, \
                patch('brax_snwriter.device_connection.time.sleep'), self.assertRaises(WaitCancelled):
            boot_meta_from_preloader(SERIAL, '3-4', timeout=30, cancelled=lambda: asked.append(1) or len(asked) > 3)
        opened.assert_not_called()        # nothing was sent to the phone

    def test_a_cancel_after_the_phone_answered_does_not_abandon_it(self):
        # Once the preloader was told to enter service mode the entry is finished, so the phone is in a known state.
        ports = MagicMock()
        pre = SimpleNamespace(vid=0x0e8d, pid=0x2000, location='3-4:1.0', device='/dev/ttyACM0')
        ap = SimpleNamespace(vid=0x0e8d, pid=0x200e, location='3-4:1.0', device='/dev/ttyACM0')
        ports.comports.side_effect = [[], [pre], [], [ap]] + [[ap]] * 50
        state = {'answered': False}
        def report(event):
            if event.get('state') == 'preloader_acknowledged':
                state['answered'] = True
        with fake_pyserial(ports), patch('brax_snwriter.device_connection.open_serial'), \
                patch('brax_snwriter.device_connection.enter_meta', return_value=['READY']), \
                patch('brax_snwriter.device_connection.MetaSession') as session, \
                patch('brax_snwriter.device_connection.time.sleep'):
            session.return_value.property.side_effect = [SERIAL, UT.fingerprint]
            result = boot_meta_from_preloader(SERIAL, '3-4', timeout=30, report=report,
                                              cancelled=lambda: state['answered'])
        self.assertEqual(result['state'], 'meta_verified')

    def test_entry_refuses_port_that_already_has_an_endpoint(self):
        ports = MagicMock()
        ports.comports.return_value = [SimpleNamespace(vid=0x0e8d, pid=0x200e, location='3-4:1.0', device='/dev/ttyACM0')]
        with fake_pyserial(ports), self.assertRaises(ValueError):
            boot_meta_from_preloader(SERIAL, '3-4')

    def leave(self, listings):
        ports = MagicMock()
        ports.comports.side_effect = listings
        with fake_pyserial(ports), \
             patch('brax_snwriter.device_connection.open_serial') as opened, \
             patch('brax_snwriter.device_connection.MetaSession') as session, \
             patch('brax_snwriter.device_connection.subprocess.check_output') as adb, \
             patch('brax_snwriter.device_connection.time.sleep'), \
             patch('brax_snwriter.device_connection.time.monotonic', side_effect=range(1000)):
            session.return_value.property.side_effect = [SERIAL, UT.fingerprint]
            session.return_value.next_token.return_value = 3
            stream = opened.return_value.__enter__.return_value
            stream.write.side_effect = len
            try:
                return return_normal(None, '/dev/ttyACM0', SERIAL, profile=UT, timeout=20)
            finally:
                adb.assert_not_called()
                frame = decode(stream.write.call_args.args[0], direction='request')
                self.assertEqual(frame.local, struct.pack('<HHII', 3, 118, 0, 0))

    def test_return_reports_meta_exit_without_claiming_normal_boot(self):
        ap = SimpleNamespace(vid=0x0e8d, pid=0x200e, location='3-4:1.0', device='/dev/ttyACM0')
        result = self.leave([[ap], [ap], []])
        self.assertEqual(result, {'state': 'meta_exited', 'serial': SERIAL, 'normal_boot_verified': False})

    def test_return_times_out_while_phone_stays_in_meta(self):
        ap = SimpleNamespace(vid=0x0e8d, pid=0x200e, location='3-4:1.0', device='/dev/ttyACM0')
        with self.assertRaises(TimeoutError):
            self.leave([[ap]] * 100)

    def test_return_refuses_baseos_phone_under_ubuntu_touch_profile(self):
        with patch('brax_snwriter.device_connection.open_serial') as opened, \
             patch('brax_snwriter.device_connection.MetaSession') as session:
            session.return_value.property.side_effect = [SERIAL, profiles.BASEOS.fingerprint]
            with self.assertRaises(ValueError):
                return_normal(None, '/dev/ttyACM0', SERIAL, profile=UT)
            opened.return_value.__enter__.return_value.write.assert_not_called()


if __name__ == '__main__':
    unittest.main()
