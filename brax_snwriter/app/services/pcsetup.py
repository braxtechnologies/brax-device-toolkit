"""Setup: what this PC needs to work with a BraX3, checked row by row, with one fix per row.

The list is built into the app; a changed package means a new version of the app.

  Linux    ADB & fastboot, SP Flash Tool v6, udev rules for USB vendor 0e8d (they also keep
           ModemManager off the phone), dialout group (optional with the rules), and adb and fastboot
           in the terminal (optional: a marked PATH block in ~/.bashrc; the app itself needs no PATH).
  Windows  MediaTek USB driver, ADB & fastboot, SP Flash Tool v6.

Where a fix gets its files:
  ADB & fastboot        Google's platform-tools from dl.google.com, a fixed version whose size and
                        SHA-256 are pinned here.
  SP Flash Tool, driver the Brax downloads page (download.os-source.co/brax3/flash-tool/): size and
                        SHA-256 pinned here, and the .minisig next to the file must be a valid
                        signature of the Brax key built into the app.
Nothing else is contacted, and a download that fails any check is deleted, never unpacked.

Tools are unpacked into <data root>/tools/<tool>/<version>/ and never replace system packages. Only
three fixes need administrator rights, asked for one action at a time: the udev rules and the dialout
group (pkexec) and the driver (UAC).
"""
import hashlib
import os
import re
import shlex
import shutil
import subprocess
import urllib.request
import zipfile
from pathlib import Path
from urllib.parse import urlsplit

from brax_snwriter import flash_prerequisite, minisign, platform_support, spflash_dump
from brax_snwriter.app.jobs import JobCancelled
from brax_snwriter.app.services.dump import _now
from brax_snwriter.platform_support import IS_WINDOWS, NO_WINDOW

TOOLS = 'tools'
BRAX_PAGE = 'https://download.os-source.co/brax3/flash-tool/'
GOOGLE_PAGE = 'https://dl.google.com/android/repository/'
ALLOWED_HOSTS = ('download.os-source.co', 'dl.google.com')
# The minisign key of the Brax downloads page (its VERSION file, key ID B7EBE6FEE2FD6BD0).
BRAX_KEY = 'RWTQa/3i/ubrt7fugND1hv/DPsIq8v9GlWzF4t8ZtAvuGD0q4Bn+nFTZ'
RULES_NAME = '70-brax3.rules'
RULES_TARGET = Path('/etc/udev/rules.d') / RULES_NAME
RULES_SOURCE = Path(__file__).resolve().parents[3] / 'linux' / RULES_NAME
DRIVER_VERSION = '3.0.1504.0'
_CHUNK = 1024 * 1024
_TIMEOUT = 30
ADMIN_TIMEOUT = 300  # seconds for the user to answer the administrator prompt
BASHRC = Path.home() / '.bashrc'
PATH_BEGIN = '# >>> Brax Device Toolkit: adb and fastboot >>>'
PATH_END = '# <<< Brax Device Toolkit <<<'
_PATH_BLOCK = re.compile(r'\n?' + re.escape(PATH_BEGIN) + r'\n.*?' + re.escape(PATH_END) + r'\n?', re.S)

GOOGLE, BRAX = 'Google', 'Brax'


class Package:
    """One download: where it comes from and what it must be."""

    def __init__(self, folder, version, file, size, sha256, origin):
        self.folder, self.version, self.file, self.size, self.sha256, self.origin = folder, version, file, size, sha256, origin

    @property
    def url(self):
        return (BRAX_PAGE if self.origin == BRAX else GOOGLE_PAGE) + self.file

    @property
    def source(self):
        return 'download.os-source.co' if self.origin == BRAX else 'dl.google.com'


PACKAGES = {
    'linux': {
        'platform-tools': Package('platform-tools', '37.0.3', 'platform-tools_r37.0.3-linux.zip', 9571024,
                                  '214548146cadb2ca3508143d8a1d4be4c59de5bb837253e3ede89ed74cf450d1', GOOGLE),
        'spflash': Package('sp-flash-tool', 'v6.2228', 'sp_flash_tool_v6.2228_linux.zip', 55347292,
                           '1f063c41bb199e39e0b22082a0a369f3078e2fcd048af7aba02f0d9b5d06ba64', BRAX),
    },
    'windows': {
        'mtk-driver': Package('mtk-driver', DRIVER_VERSION, 'mtk_driver_v3.0.1504.0_windows.zip', 17362383,
                              'a56a1842419aff0d00a90ecb740a80b535b23bf921b1dc2f29fc9504e878896d', BRAX),
        'platform-tools': Package('platform-tools', '37.0.3', 'platform-tools_r37.0.3-win.zip', 8188601,
                                  '89d108360a3bf2924d3bea837239edaccc22fd6ff5befd3787c4348a9fe4f09d', GOOGLE),
        'spflash': Package('sp-flash-tool', 'v6.2404', 'sp_flash_tool_v6.2404_windows.zip', 12531585,
                           '706e390479b7ea12b8a289a11e4bba599b8067016cbe0144658d493cdab724f2', BRAX),
    },
}
NAMES = {'mtk-driver': 'MediaTek USB driver', 'platform-tools': 'ADB & fastboot (platform-tools)',
         'spflash': 'SP Flash Tool v6', 'udev': 'USB access rules (udev, vendor 0e8d)',
         'dialout': 'Serial port group (dialout)', 'shell': 'ADB & fastboot in the terminal (bash)'}
ROWS = {'linux': ('platform-tools', 'spflash', 'udev', 'dialout', 'shell'),
        'windows': ('mtk-driver', 'platform-tools', 'spflash')}
ADMIN = ('udev', 'dialout', 'mtk-driver')
STATUS_LABELS = {'ok': 'OK', 'missing': 'Missing', 'wrong': 'Wrong version', 'broken': 'Broken',
                 'optional': 'Optional', 'relogin': 'Log out and in'}


def host_name():
    return 'windows' if IS_WINDOWS else 'linux'


# --- installed tools --------------------------------------------------------------------------

def _versions(data_root, folder):
    """The version folders of a toolkit-installed tool, newest name last."""
    try:
        return sorted(p for p in (Path(data_root) / TOOLS / folder).iterdir() if p.is_dir() and not p.name.endswith('.tmp'))
    except OSError:
        return []


def installed_adb(data_root):
    """The adb the toolkit installed under <data root>/tools, or None."""
    for version in reversed(_versions(data_root, 'platform-tools')):
        adb = version / 'platform-tools' / platform_support.ADB_NAME
        if adb.is_file():
            return str(adb)
    return None


def installed_spflash(data_root):
    """The SP Flash Tool launcher the toolkit installed under <data root>/tools, or None."""
    for version in reversed(_versions(data_root, 'sp-flash-tool')):
        for folder in [version, *sorted(p for p in version.iterdir() if p.is_dir())]:
            found = spflash_dump._match_tool(folder)
            if found:
                return found
    return None


def _inside(path, folder):
    try:
        return Path(folder).resolve() in Path(path).resolve().parents
    except OSError:
        return False


# --- download and unpack ----------------------------------------------------------------------

def _allowed(url):
    parts = urlsplit(url)
    if parts.scheme != 'https' or parts.netloc not in ALLOWED_HOSTS or parts.query or parts.fragment:
        raise ValueError(f'The download address is not one this app uses: {url}')
    return url


class _AllowedRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _allowed(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def open_url(url):
    request = urllib.request.Request(_allowed(url), headers={'User-Agent': 'BraxDeviceToolkit'})
    return urllib.request.build_opener(_AllowedRedirect()).open(request, timeout=_TIMEOUT)


def check_package(path, package, signature=None):
    """Raises ValueError unless the file at path is exactly the pinned package (and signed, for Brax)."""
    size = Path(path).stat().st_size
    if size != package.size:
        raise ValueError(f'{package.file} has the wrong size ({size} bytes, {package.size} expected). It was deleted.')
    digest = hashlib.sha256()
    with open(path, 'rb') as f:
        while chunk := f.read(_CHUNK):
            digest.update(chunk)
    if digest.hexdigest() != package.sha256:
        raise ValueError(f'{package.file} does not match the checksum built into this app. It was deleted.')
    if package.origin == BRAX:
        try:
            comment = minisign.verify(BRAX_KEY, signature or '', minisign.file_digest(path))
        except minisign.SignatureError as exc:
            raise ValueError(f'{package.file} has no valid Brax signature: {exc} It was deleted.') from None
        named = re.search(r'(?:^|\t)file:([^\t]+)', comment)
        if not named or named.group(1) != package.file:
            raise ValueError(f'The Brax signature next to {package.file} is for another file. It was deleted.')


def unpack(archive, target):
    """Extracts a zip into target (a new folder); members outside it are refused. Programs get +x."""
    target = Path(target)
    with zipfile.ZipFile(archive) as source:
        for info in source.infolist():
            name = info.filename.replace('\\', '/')
            parts = [p for p in name.split('/') if p]
            if name.startswith('/') or '..' in parts or (parts and ':' in parts[0]):
                raise ValueError(f'The archive holds a file outside its folder: {info.filename!r}')
        source.extractall(target)
    if not IS_WINDOWS:
        for path in target.rglob('*'):
            if path.is_file() and not path.is_symlink():
                try:
                    with open(path, 'rb') as f:
                        head = f.read(4)
                    if head == b'\x7fELF' or head[:2] == b'#!':
                        path.chmod(0o755)
                except OSError:
                    pass


class PcSetupService:
    """Checks and fixes the PC's requirements. Every outside call can be replaced in tests."""

    def __init__(self, data_root, adb_path=lambda: None, spflash_path=lambda: None, *, host=None,
                 runner=subprocess.run, opener=open_url, rules_target=RULES_TARGET, rules_source=RULES_SOURCE,
                 groups=None, which=shutil.which, bashrc=BASHRC):
        self._root = Path(data_root)
        self._adb_path, self._spflash_path = adb_path, spflash_path
        self._host = host or host_name()
        self._runner, self._opener, self._which = runner, opener, which
        self._rules_target, self._rules_source = Path(rules_target), Path(rules_source)
        self._groups = groups or _dialout  # () -> (member in the group database, member in this session)
        self._bashrc = Path(bashrc)

    @property
    def host(self):
        return self._host

    # --- checks -------------------------------------------------------------------------------

    def check(self):
        """Every requirement of this PC with its status."""
        rows = [self._row(row_id) for row_id in ROWS[self._host]]
        return {'host': self._host, 'rows': rows, 'checked': _now(), 'tools_dir': str(self._root / TOOLS),
                'all_ok': all(row['status'] in ('ok', 'optional') for row in rows)}

    def _row(self, row_id):
        status, detail, trust = getattr(self, '_check_' + row_id.replace('-', '_'))()
        package = PACKAGES[self._host].get(row_id)
        fixable = status in ('missing', 'wrong', 'broken') or (row_id in ('dialout', 'shell') and status == 'optional')
        source = package.source if package else 'Built into the app' if row_id == 'udev' else 'This PC'
        return {'id': row_id, 'name': NAMES[row_id], 'status': status, 'status_label': STATUS_LABELS[status],
                'detail': detail, 'trust': trust, 'source': source, 'fixable': fixable,
                'admin': row_id in ADMIN, 'version': package.version if package else None,
                'size': package.size if package else None}

    def _trust(self, path, package):
        if _inside(path, self._root / TOOLS):
            return 'Brax signature' if package.origin == BRAX else 'Google · checksum'
        return 'Your own install'

    def _check_platform_tools(self):
        package = PACKAGES[self._host]['platform-tools']
        adb = self._adb_path()
        if not adb or not Path(adb).is_file():
            return 'missing', f'ADB was not found. Fix installs Google platform-tools {package.version}.', None
        fastboot = Path(adb).with_name('fastboot.exe' if self._host == 'windows' else 'fastboot')
        if not fastboot.is_file() and not self._which('fastboot'):
            return 'missing', f'ADB is at {adb}, but fastboot was not found. Fix installs both.', None
        try:
            done = self._runner([adb, 'version'], capture_output=True, text=True, timeout=15, creationflags=NO_WINDOW)
            version = re.search(r'^Version (\S+)', done.stdout or '', re.M) if done.returncode == 0 else None
        except (OSError, subprocess.SubprocessError):
            done, version = None, None
        if done is None or done.returncode != 0:
            return 'broken', f'{adb} does not run. Fix installs Google platform-tools {package.version}.', None
        return 'ok', f'{version.group(1) if version else "version unknown"} · {adb}', self._trust(adb, package)

    def _check_spflash(self):
        package = PACKAGES[self._host]['spflash']
        tool = self._spflash_path()
        if not tool:
            return 'missing', f'Not found. Fix installs {package.version} from the Brax downloads page.', None
        if Path(tool).name.lower() in ('spflashtoolv6', 'spflashtoolv6.sh', 'spflashtoolv6.exe'):
            try:
                flash_prerequisite.check_installation(tool, windows=self._host == 'windows')
            except ValueError as exc:
                return 'broken', f'{tool}: {exc}', None
        return 'ok', tool, self._trust(tool, package)

    def _check_udev(self):
        try:
            wanted = self._rules_source.read_bytes()
        except OSError:
            return 'broken', f'The rules file of the app is missing: {self._rules_source}', None
        try:
            installed = self._rules_target.read_bytes()
        except FileNotFoundError:
            return 'missing', ('Without them the phone\'s ports need root, and ModemManager may probe the phone '
                               'while it starts.'), None
        except OSError as exc:
            return 'broken', f'{self._rules_target} cannot be read: {exc.strerror or exc}', None
        if installed != wanted:
            return 'wrong', f'{self._rules_target} differs from the rules of this app version.', None
        return 'ok', f'{self._rules_target} · also keeps ModemManager off the phone', 'Built into the app'

    def _check_dialout(self):
        listed, active = self._groups()
        if active:
            return 'ok', 'You are in the dialout group.', None
        if listed:
            return 'relogin', 'You were added to dialout. Log out and in for it to take effect.', None
        return 'optional', ('Not needed on a desktop session with the udev rules; needed for SSH or other '
                            'sessions.'), None

    def _adb_folder(self):
        adb = self._adb_path()
        return str(Path(adb).parent) if adb and Path(adb).is_file() else None

    def _path_block(self):
        """The folder our ~/.bashrc block puts on PATH, '' for a block we cannot read, or None."""
        try:
            text = self._bashrc.read_text(encoding='utf-8', errors='replace')
        except OSError:
            return None
        found = _PATH_BLOCK.search(text)
        if not found:
            return None
        line = re.search(r'^export PATH=(.+):"\$PATH"$', found.group(0), re.M)
        try:
            return shlex.split(line.group(1))[0] if line else ''
        except ValueError:
            return ''

    def _check_shell(self):
        folder, block = self._adb_folder(), self._path_block()
        if folder and block == folder:
            return 'ok', f'{folder} is on PATH in {self._bashrc}. Open a new terminal to use adb and fastboot.', None
        on_path = self._which('adb')
        if on_path and self._which('fastboot'):
            return 'ok', f'adb and fastboot run in a terminal: {on_path}', None
        if not folder:
            return 'optional', ('To run adb and fastboot in a terminal, fix ADB & fastboot first; this Fix then '
                                f'adds them to PATH in {self._bashrc}.'), None
        if block is not None:
            return 'optional', f'{self._bashrc} puts another folder on PATH. Fix points it to {folder}.', None
        return 'optional', f'adb and fastboot do not run in a terminal. Fix adds {folder} to PATH in {self._bashrc}.', None

    def _fix_shell(self, ctx):
        folder = self._adb_folder()
        if not folder:
            raise ValueError('ADB & fastboot are not installed yet. Fix them first.')
        target = self._bashrc.resolve()  # a ~/.bashrc that links into a dotfiles folder stays a link
        try:
            text = target.read_text(encoding='utf-8') if target.exists() else ''
            text = _PATH_BLOCK.sub(lambda m: '\n' if m.start() else '', text).rstrip('\n')
            block = f'{PATH_BEGIN}\nexport PATH={shlex.quote(folder)}:"$PATH"\n{PATH_END}\n'
            staging = target.with_name(target.name + '.brax-tmp')
            staging.write_text((text + '\n\n' if text else '') + block, encoding='utf-8')
            if target.exists():
                shutil.copymode(target, staging)
            os.replace(staging, target)
        except (OSError, UnicodeDecodeError) as exc:
            raise ValueError(f'{self._bashrc} could not be changed: {getattr(exc, "strerror", None) or exc}') from None
        ctx.log({'msg': f'Setup: {folder} added to PATH in {self._bashrc}. Open a new terminal.', 'level': 'info'})

    def _check_mtk_driver(self):
        try:
            done = self._runner(['pnputil', '/enum-drivers'], capture_output=True, text=True, timeout=60,
                                creationflags=NO_WINDOW)
        except (OSError, subprocess.SubprocessError) as exc:
            return 'broken', f'Windows could not list its drivers (pnputil): {exc}', None
        blocks = [b for b in re.split(r'\r?\n\s*\r?\n', done.stdout or '') if 'cdc-acm.inf' in b.lower()]
        if done.returncode != 0 or not blocks:
            return 'missing', ('Without it Windows does not open the phone\'s service, preloader and download '
                               'ports.'), None
        if not any(DRIVER_VERSION in block for block in blocks):
            return 'wrong', f'Another version of the MediaTek serial driver is installed; {DRIVER_VERSION} is expected.', None
        return 'ok', f'cdc-acm.inf {DRIVER_VERSION} is in the Windows driver store', 'Microsoft-signed driver'

    # --- fixes --------------------------------------------------------------------------------

    def fix(self, ctx, ids):
        """The fix job: each requested row in turn. One failure does not stop the others."""
        known = ROWS[self._host]
        if not isinstance(ids, (list, tuple)) or not ids or any(i not in known for i in ids):
            raise ValueError('Choose what to fix from the checklist.')
        fixed, failed = [], {}
        for index, row_id in enumerate(ids):
            if ctx.cancelled:
                raise JobCancelled()
            ctx.step(NAMES[row_id])
            ctx.progress(index, len(ids), log=False)
            try:
                if row_id in PACKAGES[self._host]:
                    self._install(ctx, row_id, PACKAGES[self._host][row_id])
                else:
                    getattr(self, '_fix_' + row_id)(ctx)
                fixed.append(row_id)
                ctx.log({'msg': f'Setup: {NAMES[row_id]} fixed', 'level': 'ok'})
            except ValueError as exc:
                failed[row_id] = str(exc)
                ctx.log({'msg': f'Setup: {NAMES[row_id]} not fixed: {exc}', 'level': 'error'})
        ctx.progress(len(ids), len(ids), log=False)
        return {'fixed': fixed, 'failed': failed, **self.check()}

    def _install(self, ctx, row_id, package):
        folder = self._root / TOOLS / package.folder
        target, staging = folder / package.version, folder / (package.version + '.tmp')
        downloads = self._root / TOOLS / 'downloads'
        downloads.mkdir(parents=True, exist_ok=True)
        archive = downloads / (package.file + '.part')
        try:
            ctx.log({'msg': f'Setup: downloading {package.file} from {package.source}', 'level': 'info'})
            self._download(ctx, package, archive)
            signature = self._fetch_text(package.url + '.minisig') if package.origin == BRAX else None
            check_package(archive, package, signature)
            ctx.log({'msg': f'Setup: {package.file} checksum matched'
                            + (', Brax signature valid' if package.origin == BRAX else ''), 'level': 'ok'})
            shutil.rmtree(staging, ignore_errors=True)
            unpack(archive, staging)
            if target.exists():
                shutil.rmtree(target)
            staging.rename(target)
        except (OSError, zipfile.BadZipFile) as exc:
            raise ValueError(f'{package.file} could not be downloaded or unpacked: '
                             f'{getattr(exc, "reason", None) or getattr(exc, "strerror", None) or exc}') from None
        finally:
            archive.unlink(missing_ok=True)
            shutil.rmtree(staging, ignore_errors=True)
        if row_id == 'mtk-driver':
            self._install_driver(target)

    def _download(self, ctx, package, archive):
        done = 0
        with self._opener(package.url) as response, open(archive, 'wb') as out:
            while chunk := response.read(_CHUNK):
                if ctx.cancelled:
                    raise JobCancelled()
                done += len(chunk)
                if done > package.size:
                    raise ValueError(f'{package.file} is larger than expected. It was deleted.')
                out.write(chunk)
                ctx.progress(min(99, 100 * done // package.size), 100, log=False)

    def _fetch_text(self, url):
        with self._opener(url) as response:
            return response.read(4096).decode('utf-8', 'replace')

    def _admin(self, argv, what):
        """Runs one command with administrator rights (pkexec). ValueError when refused or failed."""
        if not self._which('pkexec'):
            raise ValueError(f'pkexec was not found, so the app cannot ask for administrator rights. {what}')
        try:
            done = self._runner(['pkexec', *argv], capture_output=True, text=True, timeout=ADMIN_TIMEOUT)
        except subprocess.TimeoutExpired:
            raise ValueError('The administrator prompt was not answered in time.') from None
        except (OSError, subprocess.SubprocessError) as exc:
            raise ValueError(f'The administrator prompt could not be shown: {exc}') from None
        if done.returncode in (126, 127):
            raise ValueError('Administrator rights were not given. Nothing was changed.')
        if done.returncode != 0:
            detail = (done.stderr or done.stdout or '').strip().splitlines()
            raise ValueError('The command failed' + (f': {detail[-1]}' if detail else '') + '.')

    def _fix_udev(self, ctx):
        script = ('install -m 0644 "$1" "$2" && udevadm control --reload-rules && udevadm trigger')
        self._admin(['/bin/sh', '-c', script, 'sh', str(self._rules_source), str(self._rules_target)],
                    f'Run by hand: sudo install -m 0644 {self._rules_source} {self._rules_target}')
        ctx.log({'msg': 'Setup: udev rules installed. Replug the phone.', 'level': 'info'})

    def _fix_dialout(self, ctx):
        import getpass
        user = getpass.getuser()
        self._admin(['usermod', '-aG', 'dialout', user], f'Run by hand: sudo usermod -aG dialout {user}')

    def _install_driver(self, folder):
        """Adds the unpacked MediaTek driver to the Windows driver store (one UAC prompt)."""
        infs = sorted(folder.rglob('cdc-acm.inf'))
        if not infs:
            raise ValueError('The driver package holds no cdc-acm.inf.')
        pattern = str(infs[0].parent / '*.inf').replace("'", "''")
        script = ("$p = Start-Process pnputil -ArgumentList '/add-driver','\"" + pattern + "\"','/install' "
                  "-Verb RunAs -Wait -PassThru -WindowStyle Hidden; exit $p.ExitCode")
        try:
            done = self._runner(['powershell', '-NoProfile', '-NonInteractive', '-Command', script],
                                capture_output=True, text=True, timeout=ADMIN_TIMEOUT, creationflags=NO_WINDOW)
        except subprocess.TimeoutExpired:
            raise ValueError('The administrator prompt was not answered in time.') from None
        except (OSError, subprocess.SubprocessError) as exc:
            raise ValueError(f'Windows could not start the driver installation: {exc}') from None
        # 3010: installed, restart needed. 259: no more items (already present).
        if done.returncode not in (0, 259, 3010):
            raise ValueError('Windows did not install the driver (administrator rights refused, or pnputil '
                             f'failed with code {done.returncode}).')


def _dialout():
    if IS_WINDOWS:
        return True, True
    import getpass
    import grp
    try:
        group = grp.getgrnam('dialout')
    except KeyError:
        return False, False
    return getpass.getuser() in group.gr_mem, group.gr_gid in os.getgroups()


def job_kinds(service):
    """Registry entry for pcsetup.fix (nothing on a phone changes). Params: {'ids': [row ids]}."""
    def fix(ctx, params):
        return service.fix(ctx, params.get('ids'))

    return {'pcsetup.fix': (fix, False)}
