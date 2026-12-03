import dataclasses
import json
from pathlib import Path
import unittest
from unittest.mock import patch
from brax_snwriter import profiles
from brax_snwriter.discovery import usb_location_from_path, check_connection, validate_device_serial

FIXTURES = Path(__file__).parent/'fixtures'/'devices'


class DiscoveryTests(unittest.TestCase):
    def test_usb_topology_matches_pyserial_for_direct_and_hub_ports(self):
        self.assertEqual(usb_location_from_path('PCIROOT(0)#PCI(0801)#USBROOT(0)#USB(1)'), '1-1')
        self.assertEqual(usb_location_from_path('PCIROOT(0)#USBROOT(1)#USB(3)#USB(2)'), '2-3.2')
        with self.assertRaises(ValueError): usb_location_from_path('PCIROOT(0)')

    def test_wrong_firmware_stops_before_windows_topology_lookup(self):
        with patch('brax_snwriter.discovery.subprocess.check_output',side_effect=['BRAXUNIT00000001 device','BRAXUNIT00000001','iode','normal']) as command:
            with self.assertRaisesRegex(ValueError,'Unsupported OS'):
                check_connection('adb','BRAXUNIT00000001')
            self.assertEqual(command.call_count,4)

    def test_debugging_problems_stop_before_reading_properties(self):
        for state, message in [('unauthorized','Authorization pending'),('offline','offline'),('', 'not visible')]:
            with self.subTest(state=state), patch('brax_snwriter.discovery.subprocess.check_output',
                    return_value='BRAXUNIT00000001 '+state) as command:
                with self.assertRaisesRegex(ValueError,message):
                    check_connection('adb','BRAXUNIT00000001')
                self.assertEqual(command.call_count,1)

    def test_invalid_serial_never_reaches_a_shell(self):
        with patch('brax_snwriter.discovery.subprocess.check_output') as command:
            with self.assertRaises(ValueError):check_connection('adb',"'; echo bad")
            command.assert_not_called()

    def replies(self, name):
        data = json.loads((FIXTURES/f'{name}.json').read_text())
        serial = data['props']['ro.serialno']
        return serial, [data['adb_devices'], serial, data['props']['ro.build.fingerprint'], 'normal']

    def test_check_connection_accepts_iodeos(self):
        serial, replies = self.replies('iodeos')
        verified = dataclasses.replace(profiles.IODEOS, operations=frozenset({'imei'}))
        with patch('brax_snwriter.profiles.PROFILES', (profiles.BASEOS, verified, profiles.UBUNTU_TOUCH)), \
             patch('brax_snwriter.discovery.subprocess.check_output', side_effect=replies), \
             patch('brax_snwriter.discovery.os.name', 'posix'), \
             patch('brax_snwriter.discovery.linux_usb_location', return_value='1-2'):
            result = check_connection('adb', serial)
        self.assertEqual(result, {'serial': serial, 'usb_location': '1-2', 'bootmode': 'normal',
                                  'profile': 'iodeos', 'fingerprint': profiles.IODEOS.fingerprint})

    def test_check_connection_refuses_unverified_iodeos_identity(self):
        serial, replies = self.replies('iodeos')
        with patch('brax_snwriter.discovery.subprocess.check_output', side_effect=replies):
            with self.assertRaisesRegex(ValueError, 'IMEI service is not yet verified on iodéOS'):
                check_connection('adb', serial)

    def test_check_connection_rejects_baseos_for_unsupported_operation(self):
        baseos = dataclasses.replace(profiles.BASEOS, operations=frozenset({'serial'}))
        replies = ['BRAXUNIT00000001 device', 'BRAXUNIT00000001', profiles.BASEOS.fingerprint, 'normal']
        with patch('brax_snwriter.profiles.PROFILES', (baseos,)), \
             patch('brax_snwriter.discovery.subprocess.check_output', side_effect=replies):
            with self.assertRaisesRegex(ValueError, 'IMEI service is not yet verified on BaseOS'):
                check_connection('adb', 'BRAXUNIT00000001')

    def test_check_connection_reports_baseos_profile(self):
        replies = ['BRAXUNIT00000001 device', 'BRAXUNIT00000001', profiles.BASEOS.fingerprint, 'normal']
        with patch('brax_snwriter.discovery.subprocess.check_output', side_effect=replies), \
             patch('brax_snwriter.discovery.os.name', 'posix'), \
             patch('brax_snwriter.discovery.linux_usb_location', return_value='1-4'):
            self.assertEqual(check_connection('adb', 'BRAXUNIT00000001')['profile'], 'baseos')

    def test_device_serial_accepts_real_mixed_case_but_nothing_unsafe(self):
        self.assertEqual(validate_device_serial('BraX320250600466'), 'BraX320250600466')
        for bad in ('', None, 'BraX32025060046', 'BraX3202506004667', "BRAXUNIT0000001'", 'BRAXUNIT0000000;', 'BRAXUNIT 0000001'):
            with self.assertRaises(ValueError): validate_device_serial(bad)
