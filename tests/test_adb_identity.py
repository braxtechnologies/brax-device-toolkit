import json
import subprocess
import unittest
from pathlib import Path

from brax_snwriter import adb_identity

FIXTURE = json.loads((Path(__file__).parent / 'fixtures' / 'devices' / 'iodeos.json').read_text())
SERIAL = 'BraX320250600001'
FINGERPRINT = FIXTURE['props']['ro.build.fingerprint']
IMEI1 = '356938035643809'
IMEI2 = '490154203237518'


def parcel(text):
    """Build a service-call dump the way Android prints it."""
    units = [ord(c) for c in text]
    if len(units) % 2:
        units.append(0)
    words = [0, len(text)]
    words += [units[i] | (units[i + 1] << 16) for i in range(0, len(units), 2)]
    lines = []
    for n in range(0, len(words), 4):
        chunk = words[n:n + 4]
        ascii_part = ''.join(chr(0x30 + (w & 0xF)) for w in chunk)  # decoy, must be ignored
        lines.append('  0x%08x: %-35s \'%s\'' % (n * 4, ' '.join('%08x' % w for w in chunk), ascii_part))
    out = 'Result: Parcel(\n' + '\n'.join(lines)
    return out + ')\n'


def fake_runner(overrides=None):
    answers = {
        'getprop ro.serialno': SERIAL + '\n',
        'getprop ro.build.fingerprint': FINGERPRINT + '\n',
        'service call iphonesubinfo 4 i32 0 s16 com.android.shell': parcel(IMEI1),
        'service call iphonesubinfo 4 i32 1 s16 com.android.shell': parcel(IMEI2),
        'settings get secure bluetooth_address': 'd8:3e:ef:01:02:b3\n',
    }
    answers.update(overrides or {})
    calls = []

    def run(argv, **kwargs):
        calls.append((argv, kwargs))
        assert isinstance(argv, list) and kwargs.get('timeout') == 10
        assert argv[:3] == ['adb', '-s', SERIAL] and argv[3] == 'shell'
        key = ' '.join(argv[4:])
        return subprocess.CompletedProcess(argv, 0, stdout=answers[key], stderr='')
    run.calls = calls
    return run


class ParcelTests(unittest.TestCase):
    def test_parse_parcel_imei(self):
        self.assertEqual(adb_identity.parse_parcel_string(parcel(IMEI1)), IMEI1)

    def test_parse_parcel_real_shape(self):
        text = ("Result: Parcel(\n"
                "  0x00000000: 00000000 0000000f 00350033 00390036 '........3.5.6.9.'\n"
                "  0x00000010: 00380033 00330030 00360035 00330034 '3.8.0.3.5.6.4.3.'\n"
                "  0x00000020: 00300038 00000039                   '8.0.9...        ')\n")
        self.assertEqual(adb_identity.parse_parcel_string(text), '356938035643809')

    def test_parse_parcel_null_and_empty(self):
        self.assertIsNone(adb_identity.parse_parcel_string("Result: Parcel(\n  0x00000000: 00000000 ffffffff                   '........')\n"))
        self.assertIsNone(adb_identity.parse_parcel_string("Result: Parcel(\n  0x00000000: 00000000 00000000                   '........')\n"))

    def test_parse_parcel_exception_raises(self):
        text = ("Result: Parcel(\n"
                "  0x00000000: fffffffe 00000003 00650073 00000063 '........s.e.c.')\n")
        with self.assertRaises(ValueError) as ctx:
            adb_identity.parse_parcel_string(text)
        self.assertIn('sec', str(ctx.exception))

    def test_parse_parcel_garbage_raises(self):
        with self.assertRaises(ValueError):
            adb_identity.parse_parcel_string('Error: no service')


class ReadIdentityTests(unittest.TestCase):
    def test_read_identity_happy(self):
        runner = fake_runner()
        got = adb_identity.read_identity('adb', SERIAL, runner=runner)
        self.assertEqual(got, {'serial': SERIAL, 'fingerprint': FINGERPRINT, 'imei1': IMEI1,
                               'imei2': IMEI2, 'bt_mac': 'D8:3E:EF:01:02:B3'})
        self.assertTrue(all(call[0][0] == 'adb' for call in runner.calls))

    def test_empty_slot_gives_none(self):
        runner = fake_runner({'service call iphonesubinfo 4 i32 1 s16 com.android.shell':
                              "Result: Parcel(\n  0x00000000: 00000000 ffffffff '........')\n"})
        self.assertIsNone(adb_identity.read_identity('adb', SERIAL, runner=runner)['imei2'])

    def test_bt_null_gives_none(self):
        for value in ('null\n', '\n'):
            runner = fake_runner({'settings get secure bluetooth_address': value})
            self.assertIsNone(adb_identity.read_identity('adb', SERIAL, runner=runner)['bt_mac'])

    def test_creationflags_passed(self):
        from brax_snwriter.platform_support import NO_WINDOW
        runner = fake_runner()
        adb_identity.read_identity('adb', SERIAL, runner=runner)
        self.assertTrue(all(kw.get('creationflags') == NO_WINDOW for _, kw in runner.calls))

    def test_exception_parcel_raises_value_error(self):
        exc = "Result: Parcel(\n  0x00000000: fffffffe 00000003 00650073 00000063 '........s.e.c.')\n"
        runner = fake_runner({'service call iphonesubinfo 4 i32 0 s16 com.android.shell': exc})
        with self.assertRaises(ValueError):
            adb_identity.read_identity('adb', SERIAL, runner=runner)

    def test_timeout_becomes_value_error(self):
        def run(argv, **kwargs):
            raise subprocess.TimeoutExpired(argv, 10)
        with self.assertRaisesRegex(ValueError, 'did not answer in time'):
            adb_identity.read_identity('adb', SERIAL, runner=run)

    def test_missing_adb_becomes_value_error(self):
        for exc in (FileNotFoundError('adb'), PermissionError('adb')):
            def run(argv, **kwargs):
                raise exc
            with self.assertRaisesRegex(ValueError, 'ADB not found'):
                adb_identity.read_identity('adb', SERIAL, runner=run)

    def test_read_identity_refuses_unknown_fingerprint(self):
        runner = fake_runner({'getprop ro.build.fingerprint': 'Other/x/y:1/2/3:user/release-keys\n'})
        with self.assertRaises(ValueError):
            adb_identity.read_identity('adb', SERIAL, runner=runner)

    def test_read_identity_refuses_serial_mismatch(self):
        runner = fake_runner({'getprop ro.serialno': 'BraX320250600002\n'})
        with self.assertRaises(ValueError):
            adb_identity.read_identity('adb', SERIAL, runner=runner)

    def test_read_identity_rejects_bad_serial(self):
        with self.assertRaises(ValueError):
            adb_identity.read_identity('adb', 'bad serial', runner=fake_runner())

    def test_read_identity_rejects_bad_luhn(self):
        runner = fake_runner({'service call iphonesubinfo 4 i32 0 s16 com.android.shell': parcel('356938035643808')})
        with self.assertRaises(ValueError):
            adb_identity.read_identity('adb', SERIAL, runner=runner)


class ReadBtMacTests(unittest.TestCase):
    def test_read_bt_mac(self):
        runner = fake_runner()
        self.assertEqual(adb_identity.read_bt_mac('adb', SERIAL, runner=runner), 'D8:3E:EF:01:02:B3')
        # Only the one read-only settings query is sent.
        self.assertEqual([call[0][4:] for call in runner.calls],
                         [['settings', 'get', 'secure', 'bluetooth_address']])

    def test_read_bt_mac_null_and_bad(self):
        for value in ('null\n', '\n'):
            runner = fake_runner({'settings get secure bluetooth_address': value})
            self.assertIsNone(adb_identity.read_bt_mac('adb', SERIAL, runner=runner))
        runner = fake_runner({'settings get secure bluetooth_address': 'garbage\n'})
        with self.assertRaises(ValueError):
            adb_identity.read_bt_mac('adb', SERIAL, runner=runner)


if __name__ == '__main__':
    unittest.main()
