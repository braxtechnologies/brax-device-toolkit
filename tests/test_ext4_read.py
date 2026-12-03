import os
import shutil
import subprocess
import tempfile
import unittest

from brax_snwriter import ext4_read, nv_macs

WIFI = bytes.fromhex('020103000011223344AA') + bytes(54)
BT = bytes.fromhex('D83EEF0102B3') + bytes(10)
BIG = bytes((i * 7) % 251 for i in range(40000))


@unittest.skipUnless(shutil.which('mkfs.ext4'), 'mkfs.ext4 is not installed')
class Ext4Tests(unittest.TestCase):
    def build(self, block, files=None, size='4M'):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        src = os.path.join(tmp.name, 'src')
        files = files or {'APCFG/APRDEB/WIFI': WIFI, 'APCFG/APRDEB/BT_Addr': BT}
        for rel, data in files.items():
            path = os.path.join(src, rel)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, 'wb') as fh:
                fh.write(data)
        img = os.path.join(tmp.name, 'img')
        subprocess.run(['mkfs.ext4', '-q', '-F', '-b', str(block), '-d', src, img, size],
                       check=True, capture_output=True)
        return img

    def test_ext4_read_file(self):
        img = self.build(4096)
        self.assertEqual(ext4_read.read_file(img, '/APCFG/APRDEB/WIFI'), WIFI)
        self.assertEqual(ext4_read.read_file(img, 'APCFG/APRDEB/BT_Addr'), BT)

    def test_ext4_read_file_1k_blocks(self):
        img = self.build(1024)
        self.assertEqual(ext4_read.read_file(img, '/APCFG/APRDEB/WIFI'), WIFI)

    def test_ext4_read_large_file(self):
        for block in (4096, 1024):
            img = self.build(block, {'a/big.bin': BIG})
            self.assertEqual(ext4_read.read_file(img, '/a/big.bin'), BIG)

    def test_fragmented_file_with_deep_extents(self):
        # a sparse file with many separated extents forces a depth > 0 tree
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        src = os.path.join(tmp.name, 'src')
        os.makedirs(src)
        path = os.path.join(src, 'sparse.bin')
        with open(path, 'wb') as fh:
            for i in range(12):
                fh.seek(i * 3 * 1024)
                fh.write(bytes([i + 1]) * 1024)
        with open(path, 'rb') as fh:
            expected = fh.read()
        img = os.path.join(tmp.name, 'img')
        subprocess.run(['mkfs.ext4', '-q', '-F', '-b', '1024', '-d', src, img, '4M'],
                       check=True, capture_output=True)
        self.assertEqual(ext4_read.read_file(img, '/sparse.bin'), expected)

    def test_missing_path(self):
        img = self.build(4096)
        with self.assertRaises(FileNotFoundError):
            ext4_read.read_file(img, '/APCFG/nothing')
        with self.assertRaises(FileNotFoundError):
            ext4_read.read_file(img, '/APCFG/APRDEB/WIFI/deeper')

    def test_bad_magic(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        img = os.path.join(tmp.name, 'img')
        with open(img, 'wb') as fh:
            fh.write(bytes(8192))
        with self.assertRaises(ValueError):
            ext4_read.read_file(img, '/x')

    def test_nv_macs_decode(self):
        for block in (4096, 1024):
            img = self.build(block)
            self.assertEqual(nv_macs.decode(img),
                             {'wifi_mac': '00:11:22:33:44:AA', 'bt_mac': 'D8:3E:EF:01:02:B3'})

    def test_nv_macs_blank_values_are_none(self):
        img = self.build(4096, {'APCFG/APRDEB/WIFI': bytes(64), 'APCFG/APRDEB/BT_Addr': b'\xff' * 16})
        self.assertEqual(nv_macs.decode(img), {'wifi_mac': None, 'bt_mac': None})

    def test_nv_macs_missing_files_are_none(self):
        img = self.build(4096, {'other/file': b'x'})
        self.assertEqual(nv_macs.decode(img), {'wifi_mac': None, 'bt_mac': None})


if __name__ == '__main__':
    unittest.main()
