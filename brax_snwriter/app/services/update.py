"""Toolkit updates from the Brax downloads page.

The toolkit looks in https://download.os-source.co/brax3/toolkit/ for a newer version, downloads its
package, checks the Brax minisign signature and puts it in place of the running package. The new
version is used from the next start. Only a package started as an AppImage can replace itself; a copy
started from source (or on Windows, for now) only says that a newer version exists.

Nothing is sent: the check is a plain download of the folder listing.
"""
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
from pathlib import Path

from brax_snwriter import __version__, firmware_catalog, minisign
from brax_snwriter.app import settings
from brax_snwriter.app.services.pcsetup import BRAX_KEY

FOLDER = firmware_catalog.ROOT + 'toolkit/'
MAX_PACKAGE = 600 * 1024 * 1024
MAX_SIGNATURE = 4096
CHECK_EVERY = 6 * 60 * 60        # seconds between automatic checks while the app stays open
BUSY_WAIT = 30                   # seconds between looks at a running job before installing
_CHUNK = 1024 * 1024
_STAGES = {'a': 0, 'b': 1, 'rc': 2, None: 3}
_VERSION = re.compile(r'(\d+)\.(\d+)\.(\d+)(?:(a|b|rc)(\d+))?')

IDLE, CHECKING, CURRENT, AVAILABLE, DOWNLOADING, WAITING, INSTALLED, ERROR = (
    'idle', 'checking', 'current', 'available', 'downloading', 'waiting', 'installed', 'error')


class UpdateError(Exception):
    pass


def parse_version(text):
    """A sortable key for versions like 0.1.0b1, 0.1.0rc2 and 0.1.0; None for anything else."""
    match = _VERSION.fullmatch(str(text))
    if not match:
        return None
    major, minor, patch, stage, number = match.groups()
    return (int(major), int(minor), int(patch), _STAGES[stage], int(number or 0))


def package_name(version, platform=None):
    platform = platform or sys.platform
    if platform.startswith('linux'):
        return f'brax-device-toolkit-{version}-linux-x86_64.AppImage'
    return None


def running_package(environ=None):
    """The AppImage file this run was started from, when the toolkit can replace it; else None."""
    environ = os.environ if environ is None else environ
    path = environ.get('APPIMAGE')
    if not path or not sys.platform.startswith('linux'):
        return None
    path = Path(path)
    if not path.is_file() or not os.access(path, os.W_OK) or not os.access(path.parent, os.W_OK):
        return None
    return path


def _fetch_signature(url):
    return firmware_catalog.fetch(url, MAX_SIGNATURE).decode('utf-8', 'replace')


def _download(url, target, size, progress):
    done = 0
    with firmware_catalog.open_url(url) as response, open(target, 'wb') as out:
        while chunk := response.read(_CHUNK):
            done += len(chunk)
            if done > size:
                raise UpdateError('The download is larger than the downloads page says.')
            out.write(chunk)
            progress(done, size)
    if done != size:
        raise UpdateError('The download ended early.')


class UpdateService:
    """busy(): True while a job runs. emit(state): tells the window. Network calls can be replaced in tests."""

    def __init__(self, data_root, busy=lambda: False, emit=lambda state: None, *, current=__version__,
                 package=running_package, index=None, download=_download, signature=_fetch_signature,
                 sleep=time.sleep):
        self._root = Path(data_root)
        self._busy, self._emit = busy, emit
        self._current = current
        self._package = package
        self._index = index or (lambda url: firmware_catalog.parse_index(firmware_catalog.fetch(url)))
        self._download, self._signature, self._sleep = download, signature, sleep
        self._lock = threading.Lock()
        self._thread = None
        self._state = {'status': IDLE, 'latest': None, 'message': '', 'done': 0, 'total': 0, 'checked_at': None}

    # --- what the window shows -------------------------------------------------------------

    def state(self):
        package = self._package()
        with self._lock:
            state = dict(self._state)
        state.update(current=self._current, auto=bool(settings.load(self._root)['auto_update']),
                     can_install=package is not None,
                     package=str(package) if package else None, folder=FOLDER)
        return state

    def _set(self, **fields):
        with self._lock:
            self._state.update(fields)
        self._emit(self.state())

    # --- checking ---------------------------------------------------------------------------

    def start(self):
        """Checks now and then every CHECK_EVERY seconds, in the background, while automatic updates are on."""
        def loop():
            while True:
                if settings.load(self._root)['auto_update']:
                    self.run()
                self._sleep(CHECK_EVERY)
        threading.Thread(target=loop, name='update-check', daemon=True).start()

    def check_async(self):
        """Starts one check in the background (the "Check now" button). False when one is already running."""
        with self._lock:
            if self._thread and self._thread.is_alive():
                return False
            self._thread = threading.Thread(target=lambda: self.run(install=None), name='update-now', daemon=True)
            self._thread.start()
        return True

    def latest(self):
        """(version, file name, size) of the newest published version for this platform, or None."""
        best = None
        try:
            rows = self._index(FOLDER)
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return None              # no toolkit has been published yet
            raise
        except ValueError as exc:
            if str(exc) == 'Catalog directory unavailable':
                return None              # the page answers, the toolkit folder does not exist yet
            raise
        for row in rows:
            key = parse_version(row['name'])
            if row.get('path_type') == 'Dir' and key and (best is None or key > best[0]):
                best = (key, row['name'])
        if best is None:
            return None
        version = best[1]
        name = package_name(version)
        files = {row['name']: row for row in self._index(FOLDER + version + '/') if row.get('path_type') == 'File'}
        if name is None or name not in files or name + '.minisig' not in files:
            return (version, None, 0)
        size = files[name].get('size')
        if not isinstance(size, int) or not 0 < size <= MAX_PACKAGE:
            raise UpdateError('The package on the downloads page has an unexpected size.')
        return (version, name, size)

    def run(self, install=None):
        """One check; downloads and installs a newer version when allowed. Never raises. Returns the state.

        install: None follows the setting; True or False overrides it.
        """
        if self._state['status'] in (CHECKING, DOWNLOADING, WAITING):
            return self.state()
        installed = self._state['status'] == INSTALLED
        try:
            if not installed:
                self._set(status=CHECKING, message='')
            found = self.latest()
            now = int(time.time())
            if installed:
                return self.state()          # one replacement per run of the app; the next start checks again
            if found is None or parse_version(found[0]) <= (parse_version(self._current) or (0,)):
                self._set(status=CURRENT, latest=found[0] if found else None, checked_at=now,
                          message='This is the newest version.')
                return self.state()
            version, name, size = found
            target = self._package()
            wanted = settings.load(self._root)['auto_update'] if install is None else install
            if name is None:
                self._set(status=AVAILABLE, latest=version, checked_at=now,
                          message=f'Version {version} is published, but not yet for this kind of PC.')
            elif target is None:
                self._set(status=AVAILABLE, latest=version, checked_at=now,
                          message=f'Version {version} is available. This copy cannot replace itself: '
                                  f'download the new package from the downloads page.')
            elif not wanted:
                self._set(status=AVAILABLE, latest=version, checked_at=now,
                          message=f'Version {version} is available. Automatic updates are off.')
            else:
                self._set(latest=version, checked_at=now)
                self._install(version, name, size, target)
        except Exception as exc:  # noqa: BLE001 - an update check must never break the app
            text = str(exc) if isinstance(exc, (UpdateError, minisign.SignatureError)) else \
                f'The downloads page could not be read ({exc}).'
            self._set(status=ERROR, message=f'{text} Nothing was changed.')
        return self.state()

    # --- installing ---------------------------------------------------------------------------

    def _install(self, version, name, size, target):
        folder = self._root / 'updates'
        folder.mkdir(parents=True, exist_ok=True)
        part = folder / (name + '.part')
        url = FOLDER + version + '/' + name
        try:
            self._set(status=DOWNLOADING, done=0, total=size, message=f'Downloading version {version}.')
            last = [0.0]

            def progress(done, total):
                if time.monotonic() - last[0] >= 0.5 or done == total:
                    last[0] = time.monotonic()
                    self._set(done=done, total=total)

            self._download(url, part, size, progress)
            self.verify(part, self._signature(url + '.minisig'), version)
            while self._busy():
                self._set(status=WAITING, message=f'Version {version} is downloaded and checked. '
                                                  f'It is put in place when the running operation has finished.')
                self._sleep(BUSY_WAIT)
            self.replace(part, target, folder)
        finally:
            part.unlink(missing_ok=True)
        self._set(status=INSTALLED, done=size, total=size,
                  message=f'Version {version} is installed. It is used the next time the toolkit starts.')

    def verify(self, path, signature_text, version):
        """Raises unless the file is signed by Brax as exactly this version of the toolkit."""
        comment = minisign.verify(BRAX_KEY, signature_text, minisign.file_digest(path))
        if not comment.startswith(f'Brax Device Toolkit {version} ('):
            raise UpdateError('The Brax signature of the download is for another file or version.')
        with open(path, 'rb') as f:
            if f.read(4) != b'\x7fELF':
                raise UpdateError('The download is not a Linux package.')

    def replace(self, new, target, folder):
        """Puts the checked package in place of the running one; the old one is kept as previous-<version>."""
        target = Path(target)
        staged = target.with_name(target.name + '.new')
        try:
            shutil.copyfile(new, staged)
            os.chmod(staged, (target.stat().st_mode & 0o777) | 0o755)
            for old in folder.glob('previous-*'):
                old.unlink()
            shutil.copy2(target, folder / f'previous-{self._current}.AppImage')
            os.replace(staged, target)       # the running copy keeps working from the old file until it exits
        finally:
            staged.unlink(missing_ok=True)

    # --- restarting ---------------------------------------------------------------------------

    def restart(self, close, arguments=()):
        """Starts the installed version and closes this one. Refused while a job runs or nothing is installed."""
        target = self._package()
        if self._state['status'] != INSTALLED or target is None:
            raise UpdateError('No new version is installed.')
        if self._busy():
            raise UpdateError('An operation is running. Restart the toolkit when it has finished.')
        env = {k: v for k, v in os.environ.items()
               if k not in ('APPIMAGE', 'APPDIR', 'ARGV0', 'OWD') and not k.startswith('_PYI') and k != '_MEIPASS2'}
        original = env.pop('LD_LIBRARY_PATH_ORIG', None)    # PyInstaller points LD_LIBRARY_PATH into the old package
        env.pop('LD_LIBRARY_PATH', None)
        if original:
            env['LD_LIBRARY_PATH'] = original
        subprocess.Popen([str(target), *arguments], env=env, start_new_session=True,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        close()
