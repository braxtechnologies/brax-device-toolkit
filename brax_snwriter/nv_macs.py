"""Factory MAC addresses from a MediaTek nvdata partition dump (ext4)."""
from . import ext4_read

WIFI_PATH = '/APCFG/APRDEB/WIFI'
BT_PATH = '/APCFG/APRDEB/BT_Addr'
MAX_FILE = 1 << 20


def _mac(raw):
    if len(raw) != 6 or raw == bytes(6) or raw == b'\xff' * 6:
        return None
    return ':'.join('%02X' % b for b in raw)


def _read(image, path):
    try:
        return ext4_read.read_file(image, path, max_size=MAX_FILE)
    except FileNotFoundError:
        return b''


def decode(nvdata_image):
    return {'wifi_mac': _mac(_read(nvdata_image, WIFI_PATH)[4:10]),
            'bt_mac': _mac(_read(nvdata_image, BT_PATH)[0:6])}
