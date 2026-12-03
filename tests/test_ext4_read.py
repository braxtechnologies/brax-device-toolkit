import os
import shutil
import struct
import subprocess
import tempfile
import unittest

from brax_snwriter import ext4_read, nv_macs

WIFI = bytes.fromhex('020103000011223344AA') + bytes(54)
BT = bytes.fromhex('D83EEF0102B3') + bytes(10)
BIG = bytes((i * 7) % 251 for i in range(40000))


@unittest.skipUnless(shutil.which('mkfs.ext4'), 'mkfs.ext4 is not installed')
class Ext4Tests(unittest.TestCase):
    def build(self, block, files=None, size='4M', features=()):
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
        extra = ['-O', ','.join(features)] if features else []
        subprocess.run(['mkfs.ext4', '-q', '-F', '-b', str(block), *extra, '-d', src, img, size],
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

    def build_sparse(self, extents=12):
        """1K-block image holding /sparse.bin made of many separated extents (extent depth 1)."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        src = os.path.join(tmp.name, 'src')
        os.makedirs(src)
        path = os.path.join(src, 'sparse.bin')
        with open(path, 'wb') as fh:
            for i in range(extents):
                fh.seek(i * 3 * 1024)
                fh.write(bytes([i + 1]) * 1024)
        with open(path, 'rb') as fh:
            expected = fh.read()
        img = os.path.join(tmp.name, 'img')
        subprocess.run(['mkfs.ext4', '-q', '-F', '-b', '1024', '-d', src, img, '4M'],
                       check=True, capture_output=True)
        return img, expected

    @staticmethod
    def locate(img, path):
        """(file offset of the inode, inode number) of a path, via the reader's own internals."""
        with open(img, 'rb') as fh:
            image = ext4_read._Image(fh)
            ino = ext4_read.ROOT_INODE
            for part in [p for p in path.split('/') if p]:
                ino = image.lookup(ino, part.encode())
            group, index = divmod(ino - 1, image.inodes_per_group)
            fh.seek((image.first_data_block + 1) * image.block + group * image.desc_size)
            desc = fh.read(image.desc_size)
            table = struct.unpack_from('<I', desc, 8)[0]
            if image.is64:
                table |= struct.unpack_from('<I', desc, 0x28)[0] << 32
            return table * image.block + index * image.inode_size, ino

    @staticmethod
    def patch(img, offset, fmt, *values):
        with open(img, 'r+b') as fh:
            fh.seek(offset)
            fh.write(struct.pack(fmt, *values))

    @staticmethod
    def peek(img, offset, fmt):
        with open(img, 'rb') as fh:
            fh.seek(offset)
            return struct.unpack(fmt, fh.read(struct.calcsize(fmt)))

    def test_fragmented_file_with_deep_extents(self):
        img, expected = self.build_sparse(12)
        inode, _ = self.locate(img, '/sparse.bin')
        magic, entries, _max, depth = self.peek(img, inode + 0x28, '<HHHH')
        self.assertEqual(magic, ext4_read.EXTENT_MAGIC)
        self.assertGreaterEqual(depth, 1)
        self.assertEqual(ext4_read.read_file(img, '/sparse.bin'), expected)

    def test_32bit_group_descriptors(self):
        img = self.build(4096, features=('^64bit',))
        with open(img, 'rb') as fh:
            self.assertFalse(ext4_read._Image(fh).is64)
        self.assertEqual(ext4_read.read_file(img, '/APCFG/APRDEB/WIFI'), WIFI)

    def test_extent_entries_above_max_rejected(self):
        img = self.build(4096)
        inode, _ = self.locate(img, '/APCFG/APRDEB/WIFI')
        self.patch(img, inode + 0x28 + 2, '<HH', 5, 4)
        with self.assertRaises(ValueError):
            ext4_read.read_file(img, '/APCFG/APRDEB/WIFI')

    def test_extent_entries_beyond_node_rejected(self):
        img, _ = self.build_sparse(12)
        inode, _ = self.locate(img, '/sparse.bin')
        leaf = self.peek(img, inode + 0x28 + 12 + 4, '<I')[0]
        # a leaf block claims far more entries than its 1K node can hold
        self.patch(img, leaf * 1024 + 2, '<HH', 500, 500)
        with self.assertRaises(ValueError):
            ext4_read.read_file(img, '/sparse.bin')

    def test_too_many_extents_for_size_rejected(self):
        img, _ = self.build_sparse(40)
        inode, _ = self.locate(img, '/sparse.bin')
        self.patch(img, inode + 4, '<I', 1)      # tiny size, but 40 extents in the tree
        with self.assertRaises(ValueError) as ctx:
            ext4_read.read_file(img, '/sparse.bin')
        self.assertIn('too many', str(ctx.exception))

    def test_extent_index_loop_rejected(self):
        img, _ = self.build_sparse(12)
        inode, _ = self.locate(img, '/sparse.bin')
        leaf = self.peek(img, inode + 0x28 + 12 + 4, '<I')[0]
        self.patch(img, inode + 0x28 + 6, '<H', 2)                     # root depth 2
        self.patch(img, leaf * 1024, '<HHHH', ext4_read.EXTENT_MAGIC, 1, 84, 1)
        self.patch(img, leaf * 1024 + 12, '<IIH', 0, leaf, 0)         # index pointing at itself
        with self.assertRaises(ValueError) as ctx:
            ext4_read.read_file(img, '/sparse.bin')
        self.assertIn('loops', str(ctx.exception))

    def test_size_larger_than_image_rejected(self):
        img = self.build(4096)
        inode, _ = self.locate(img, '/APCFG/APRDEB/WIFI')
        self.patch(img, inode + 4, '<I', 0x7FFFFFFF)
        with self.assertRaises(ValueError):
            ext4_read.read_file(img, '/APCFG/APRDEB/WIFI')

    def test_max_size_parameter(self):
        img = self.build(4096, {'a/big.bin': BIG})
        with self.assertRaises(ValueError):
            ext4_read.read_file(img, '/a/big.bin', max_size=1000)
        self.assertEqual(ext4_read.read_file(img, '/a/big.bin', max_size=len(BIG)), BIG)

    def test_nv_macs_caps_file_size(self):
        img = self.build(4096, {'APCFG/APRDEB/WIFI': bytes(2 << 20), 'APCFG/APRDEB/BT_Addr': BT},
                         size='8M')
        with self.assertRaises(ValueError):
            nv_macs.decode(img)

    def test_directory_name_longer_than_record_rejected(self):
        img = self.build(4096)
        inode, _ = self.locate(img, '/')
        block = self.peek(img, inode + 0x28 + 12 + 8, '<I')[0]   # first extent's start_lo
        self.patch(img, block * 4096 + 6, '<B', 200)             # '.' entry: name_len > rec_len - 8
        with self.assertRaises(ValueError):
            ext4_read.read_file(img, '/APCFG/APRDEB/WIFI')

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
