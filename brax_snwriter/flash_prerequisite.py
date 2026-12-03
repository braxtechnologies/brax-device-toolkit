"""Optional vendor download, never an automatic executable launch."""
from pathlib import Path
import os
import re
from . import firmware_catalog as catalog
from .platform_support import IS_WINDOWS

DOWNLOAD_PAGE = catalog.ROOT + 'flash-tool/'
REQUIRED_FILES = ('flash.dll', 'Qt5Core.dll', 'Qt5Gui.dll', 'Qt5Widgets.dll', 'usb_settings.xml')
LINUX_REQUIRED_FILES = ('libflash.1.0.0.so', 'lib/libQt5Core.so.5', 'lib/libQt5Gui.so.5',
                        'lib/libQt5Widgets.so.5', 'lib/libQt5SerialPort.so.5')


def windows_packages(reader=catalog.fetch):
    return tool_packages(reader, windows=True)


def linux_packages(reader=catalog.fetch):
    return tool_packages(reader, windows=False)


def host_packages(reader=catalog.fetch):
    return tool_packages(reader, windows=IS_WINDOWS)


def tool_packages(reader=catalog.fetch, *, windows):
    rows = catalog.parse_index(reader(DOWNLOAD_PAGE))
    files = {row['name']: row for row in rows if row['path_type'] == 'File'}
    host = r'(windows|win)' if windows else r'linux'
    packages = []
    for name, row in files.items():
        if not re.fullmatch(r'sp-flash-tool-'+host+r'-v6(?:[.-][0-9]+)*\.zip', name):
            continue
        if name+'.sha256' not in files or type(row.get('size')) is not int or not 0 < row['size'] <= 512*1024**2:
            continue
        packages.append(dict(row, url=DOWNLOAD_PAGE+name, sha256_url=DOWNLOAD_PAGE+name+'.sha256'))
    return sorted(packages, key=lambda row: row['name'])


def check_installation(value, *, windows=IS_WINDOWS):
    if not windows:
        return check_linux_installation(value)
    path = Path(value)
    if not path.is_absolute() or path.name.lower() != 'spflashtoolv6.exe' or not path.is_file():
        raise ValueError('Choose SPFlashToolV6.exe inside the extracted Windows tool folder.')
    with path.open('rb') as source:
        if source.read(2) != b'MZ':
            raise ValueError('The selected file is not a Windows executable.')
    missing = [name for name in REQUIRED_FILES if not (path.parent/name).is_file()]
    if missing:
        raise ValueError('The tool folder is incomplete. Extract the entire ZIP, not just the EXE. Missing: '+', '.join(missing))
    return {'path': str(path), 'status': 'Required files found. The tool was not launched; device compatibility is checked separately.'}


def check_linux_installation(value):
    path = Path(value)
    if path.name == 'SPFlashToolV6.sh':
        path = path.with_name('SPFlashToolV6')
    if not path.is_absolute() or path.name != 'SPFlashToolV6' or not path.is_file():
        raise ValueError('Choose SPFlashToolV6 inside the extracted Linux tool folder.')
    with path.open('rb') as source:
        if source.read(4) != b'\x7fELF':
            raise ValueError('The selected file is not a Linux executable. The Windows tool does not run here.')
    missing = [name for name in LINUX_REQUIRED_FILES if not (path.parent/name).is_file()]
    if missing:
        raise ValueError('The tool folder is incomplete. Extract the entire ZIP, not just the executable. Missing: '+', '.join(missing))
    if not os.access(path, os.X_OK):
        raise ValueError('SPFlashToolV6 is not executable. Run: chmod +x "'+str(path)+'"')
    return {'path': str(path), 'status': 'Required files found. The tool was not launched; device compatibility is checked separately.'}
