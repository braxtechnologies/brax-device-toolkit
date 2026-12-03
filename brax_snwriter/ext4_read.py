"""Read-only ext4 reader: just enough to pull a few files out of a partition dump.

Supports 1K-64K blocks, 32/64-bit group descriptors, extent trees of any depth and
linear directory scans. Inline data, encrypted directories and block-mapped files are
refused rather than guessed at. Nothing is ever written.
"""
import struct

MAGIC = 0xEF53
INCOMPAT_META_BG = 0x10
INCOMPAT_64BIT = 0x80
INCOMPAT_INLINE_DATA = 0x8000
INCOMPAT_ENCRYPT = 0x10000
INODE_ENCRYPT = 0x800
INODE_EXTENTS = 0x80000
INODE_INLINE_DATA = 0x10000000
EXTENT_MAGIC = 0xF30A
ROOT_INODE = 2
S_IFMT, S_IFDIR, S_IFREG = 0xF000, 0x4000, 0x8000
MAX_FILE = 1 << 30
MAX_DEPTH = 5


class _Image:
    def __init__(self, fh):
        self.fh = fh
        fh.seek(0, 2)
        self.image_size = fh.tell()
        fh.seek(1024)
        sb = fh.read(1024)
        if len(sb) < 1024 or struct.unpack_from('<H', sb, 0x38)[0] != MAGIC:
            raise ValueError('Not an ext4 image (bad magic number)')
        log_block = struct.unpack_from('<I', sb, 0x18)[0]
        if log_block > 6:
            raise ValueError('Unsupported ext4 block size')
        self.block = 1024 << log_block
        self.first_data_block = struct.unpack_from('<I', sb, 0x14)[0]
        self.inodes_per_group = struct.unpack_from('<I', sb, 0x28)[0]
        rev = struct.unpack_from('<I', sb, 0x4C)[0]
        self.inode_size = struct.unpack_from('<H', sb, 0x58)[0] if rev >= 1 else 128
        incompat = struct.unpack_from('<I', sb, 0x60)[0]
        if incompat & INCOMPAT_INLINE_DATA:
            raise ValueError('ext4 inline data is not supported')
        if incompat & INCOMPAT_ENCRYPT:
            raise ValueError('Encrypted ext4 is not supported')
        if incompat & INCOMPAT_META_BG:
            raise ValueError('ext4 meta_bg layout is not supported')
        self.is64 = bool(incompat & INCOMPAT_64BIT)
        self.desc_size = struct.unpack_from('<H', sb, 0xFE)[0] if self.is64 else 32
        if self.desc_size < 32 or not self.inodes_per_group or self.inode_size < 128:
            raise ValueError('Corrupt ext4 superblock')

    def read_block(self, number):
        self.fh.seek(number * self.block)
        data = self.fh.read(self.block)
        if len(data) < self.block:
            raise ValueError('ext4 block is outside the image')
        return data

    def inode(self, number):
        group, index = divmod(number - 1, self.inodes_per_group)
        gdt = (self.first_data_block + 1) * self.block + group * self.desc_size
        self.fh.seek(gdt)
        desc = self.fh.read(self.desc_size)
        if len(desc) < self.desc_size:
            raise ValueError('ext4 group descriptor is outside the image')
        table = struct.unpack_from('<I', desc, 0x8)[0]
        if self.is64 and self.desc_size >= 64:
            table |= struct.unpack_from('<I', desc, 0x28)[0] << 32
        self.fh.seek(table * self.block + index * self.inode_size)
        raw = self.fh.read(self.inode_size)
        if len(raw) < self.inode_size:
            raise ValueError('ext4 inode is outside the image')
        mode = struct.unpack_from('<H', raw, 0x0)[0]
        size = struct.unpack_from('<I', raw, 0x4)[0]
        flags = struct.unpack_from('<I', raw, 0x20)[0]
        if mode & S_IFMT == S_IFREG:
            size |= struct.unpack_from('<I', raw, 0x6C)[0] << 32
        return mode, size, flags, raw[0x28:0x28 + 60]

    def _extents(self, node, depth_left, state):
        if len(node) < 12:
            raise ValueError('Corrupt ext4 extent tree')
        magic, entries, maximum, depth = struct.unpack_from('<HHHH', node, 0)
        if magic != EXTENT_MAGIC or depth > depth_left:
            raise ValueError('Corrupt ext4 extent tree')
        if entries > maximum or 12 + 12 * entries > len(node):
            raise ValueError('Corrupt ext4 extent tree')
        state['visited'] += entries
        if state['visited'] > state['limit']:
            raise ValueError('ext4 extent tree has too many entries')
        for i in range(entries):
            off = 12 + 12 * i
            if depth == 0:
                lblock, length, hi, lo = struct.unpack_from('<IHHI', node, off)
                yield lblock, length, (hi << 32) | lo
            else:
                _lblock, lo, hi = struct.unpack_from('<IIH', node, off)
                child = (hi << 32) | lo
                if child in state['seen']:
                    raise ValueError('ext4 extent tree loops back on itself')
                state['seen'].add(child)
                yield from self._extents(self.read_block(child), depth - 1, state)

    def read_data(self, mode, size, flags, i_block, max_size=None):
        if flags & INODE_INLINE_DATA:
            raise ValueError('ext4 inline data is not supported')
        if flags & INODE_ENCRYPT:
            raise ValueError('Encrypted ext4 files are not supported')
        if not flags & INODE_EXTENTS:
            raise ValueError('Block-mapped ext4 files are not supported')
        if size > MAX_FILE or size > self.image_size or (max_size is not None and size > max_size):
            raise ValueError('ext4 file is larger than allowed')
        out = bytearray(size)
        state = {'visited': 0, 'seen': set(), 'limit': size // self.block + 16}
        for lblock, length, start in self._extents(i_block, MAX_DEPTH, state):
            if length > 32768:      # uninitialised extent reads as zeros
                continue
            offset = lblock * self.block
            if offset >= size:
                continue
            want = min(length * self.block, size - offset)
            self.fh.seek(start * self.block)
            chunk = self.fh.read(want)
            if len(chunk) < want:
                raise ValueError('ext4 data is outside the image')
            out[offset:offset + want] = chunk
        return bytes(out)

    def lookup(self, directory_inode, name):
        mode, size, flags, i_block = self.inode(directory_inode)
        if mode & S_IFMT != S_IFDIR:
            raise FileNotFoundError(name)
        data = self.read_data(mode, size, flags, i_block)
        pos = 0
        while pos + 8 <= len(data):
            ino, rec_len, name_len = struct.unpack_from('<IHB', data, pos)
            if rec_len < 8 or pos + rec_len > len(data) or name_len > rec_len - 8:
                raise ValueError('Corrupt ext4 directory')
            if ino and data[pos + 8:pos + 8 + name_len] == name:
                return ino
            pos += rec_len
        raise FileNotFoundError(name.decode('utf-8', 'replace'))


def read_file(image_path, path, max_size=None):
    """Contents of a regular file inside an ext4 image, which is only ever opened for reading."""
    parts = [p for p in str(path).split('/') if p]
    if not parts:
        raise FileNotFoundError(path)
    with open(image_path, 'rb') as fh:
        img = _Image(fh)
        ino = ROOT_INODE
        try:
            for part in parts:
                ino = img.lookup(ino, part.encode('utf-8'))
            mode, size, flags, i_block = img.inode(ino)
            if mode & S_IFMT != S_IFREG:
                raise FileNotFoundError(path)
            return img.read_data(mode, size, flags, i_block, max_size)
        except FileNotFoundError:
            raise FileNotFoundError(path) from None
