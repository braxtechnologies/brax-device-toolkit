"""Read factory partitions back with the vendor SP Flash Tool v6. Read-only.

The generated console config holds only READ-PARTITION commands for the factory
allow-list plus one COLD-RESET reboot, and ``run_dump`` refuses any config that
holds anything else, so nothing here can write, erase or format the phone.
"""
import fnmatch
import hashlib
import os
import queue
import re
import shutil
import signal
import subprocess
import tempfile
import threading
import time
import zipfile
from pathlib import Path
from xml.etree import ElementTree
from xml.sax.saxutils import escape, quoteattr

from .platform_support import IS_WINDOWS, NO_WINDOW

FACTORY_PARTITIONS = ('proinfo', 'nvcfg', 'nvdata', 'nvram', 'protect1', 'protect2', 'persist')
# Never part of a device image: the user's data, and regions that are not named partitions of the
# phone's partition table (the partition tables themselves, the preloader in the boot areas, and the
# reserved otp/flashinfo/mrdump areas). Every OS package carries the preloader and the partition table.
USERDATA = 'userdata'
IMAGE_EXCLUDED = (USERDATA, 'pgpt', 'sgpt', 'preloader', 'preloader_backup', 'otp', 'flashinfo', 'mrdump')
SYSTEM_OS = ('LINUX', 'WINDOWS')
TOOL_NAMES = (('SPFlashToolV6.exe', 'flash_tool.exe') if IS_WINDOWS
              else ('SPFlashToolV6.sh', 'flash_tool.sh', 'SPFlashToolV6'))
_PROGRESS = re.compile(r'(\d{1,3})% of data readback to PC')
_PARTITION_DONE = 'CMD:READ-PARTITION command execute successed'
# The tool's own log, written under the config's log_path (a fresh folder for each run) in a
# SP_FT_V6_<command>_<time> subfolder. On Windows SPFlashToolV6.exe is a GUI program: in console mode
# it writes nothing to a pipe, so this file is the only place its progress shows up.
_TOOL_LOG = 'QT_FLASH_TOOL_V6.log'
_CHUNK = 1024 * 1024


class DumpError(Exception):
    pass


class DumpCancelled(DumpError):
    pass


# ---------------------------------------------------------------- tool lookup

def _match_tool(folder):
    """The first known tool name inside ``folder``, compared without case."""
    try:
        entries = {entry.name.lower(): entry for entry in sorted(Path(folder).iterdir())}
    except OSError:
        return None
    for name in TOOL_NAMES:
        entry = entries.get(name.lower())
        if entry is not None and entry.is_file():
            return str(entry)
    return None


def _subfolders(parent, pattern):
    try:
        entries = sorted(Path(parent).iterdir(), key=lambda p: p.name.lower())
    except OSError:
        return []
    return [e for e in entries if e.is_dir() and fnmatch.fnmatch(e.name.lower(), pattern.lower())]


def find_tool(configured='', *, data_root=None, home=None):
    """Path of the SP Flash Tool launcher, or None.

    ``configured`` may be the launcher itself or its folder. When it is empty the
    usual install places are searched and the first match wins.
    """
    configured = (configured or '').strip().strip('"')
    if configured:
        path = Path(os.path.expandvars(os.path.expanduser(configured)))
        if path.is_dir():
            return _match_tool(path)
        if path.is_file() and path.name.lower() in {n.lower() for n in TOOL_NAMES}:
            return str(path)
        return None
    for folder in _search_folders(Path(home) if home else Path.home(), data_root):
        found = _match_tool(folder)
        if found:
            return found
    return None


def _local_appdata(home):
    """%LOCALAPPDATA% when it lies inside the user's home, else <home>\\AppData\\Local."""
    fallback = Path(home) / 'AppData' / 'Local'
    configured = os.environ.get('LOCALAPPDATA')
    if configured:
        try:
            if Path(home).resolve() in Path(configured).resolve().parents:
                return Path(configured)
        except OSError:
            pass
    return fallback


def _search_folders(home, data_root, *, windows=IS_WINDOWS):
    """Auto-detection looks only in places the user owns, never in shared folders like C:\\.

    Everywhere: ~/Programs/*, ~/SP_Flash_Tool* and <data root>/tools/*. On Windows also
    %LOCALAPPDATA%\\Programs\\* and %USERPROFILE%\\Downloads\\SP_Flash_Tool*.
    """
    home = Path(home)
    folders = _subfolders(home / 'Programs', '*') + _subfolders(home, 'SP_Flash_Tool*')
    if windows:
        folders += (_subfolders(_local_appdata(home) / 'Programs', '*')
                    + _subfolders(home / 'Downloads', 'SP_Flash_Tool*'))
    if data_root:
        folders += _subfolders(Path(data_root) / 'tools', '*')
    return folders


# ---------------------------------------------------------------- package

def _hashes(path):
    sha, md5 = hashlib.sha256(), hashlib.md5()
    with open(path, 'rb') as f:
        while chunk := f.read(_CHUNK):
            sha.update(chunk)
            md5.update(chunk)
    return sha.hexdigest(), md5.hexdigest()


def _check_sidecar(path, sha256, md5):
    """True if a sidecar matches, None if there is none; a mismatch raises."""
    for suffix, actual in (('.sha256', sha256), ('.md5', md5)):
        sidecar = Path(str(path) + suffix)
        if not sidecar.is_file():
            continue
        words = sidecar.read_text(errors='replace').split()
        expected = words[0].lower() if words else ''
        if expected != actual:
            raise ValueError(f'The package checksum does not match {sidecar.name}. '
                             'The download may be damaged; get the package again.')
        return True
    return None


def _unsafe_member(name):
    if name.startswith(('/', '\\')) or re.match(r'^[A-Za-z]:', name):
        return True
    return '..' in re.split(r'[\\/]', name)


def _wanted_member(name):
    lower = name.lower()
    return (fnmatch.fnmatch(lower, '*/download_agent/*')
            or fnmatch.fnmatch(lower.rsplit('/', 1)[-1], '*_android_scatter.xml'))


def _extract(zip_path, dest):
    """Extracts the package parts into a fresh temporary folder, then renames it to ``dest``."""
    with zipfile.ZipFile(zip_path) as z:
        members = z.infolist()
        bad = [m.filename for m in members if _unsafe_member(m.filename)]
        if bad:
            raise ValueError(f'The package has an unsafe file path: {bad[0]}')
        Path(dest).parent.mkdir(parents=True, exist_ok=True)
        work = Path(tempfile.mkdtemp(prefix='.extract-', dir=Path(dest).parent))
        try:
            root = work.resolve()
            for member in members:
                if member.is_dir() or not _wanted_member(member.filename):
                    continue
                target = (work / member.filename).resolve()
                if root not in target.parents:
                    raise ValueError(f'The package has an unsafe file path: {member.filename}')
                target.parent.mkdir(parents=True, exist_ok=True)
                with z.open(member) as src, open(target, 'xb') as out:
                    shutil.copyfileobj(src, out, _CHUNK)
            try:
                os.replace(work, dest)
            except OSError:
                # Another inspection of the same zip finished first (each extracts into its own
                # temporary folder): use its folder once it checks out as a package.
                if not Path(dest).is_dir():
                    raise
                shutil.rmtree(work, ignore_errors=True)
                _locate(dest)
        except BaseException:
            shutil.rmtree(work, ignore_errors=True)
            raise


def _locate(folder):
    """(flash.xml, package dir) inside an extracted package folder."""
    folder = Path(folder)
    direct = folder / 'download_agent' / 'flash.xml'
    if direct.is_file():
        return direct, folder
    found = [d for d in _subfolders(folder, '*') if (d / 'download_agent' / 'flash.xml').is_file()]
    if len(found) != 1:
        raise ValueError('This is not an SP Flash package: download_agent/flash.xml was not found.')
    return found[0] / 'download_agent' / 'flash.xml', found[0]


def _scatter_path(flash_xml, package_dir):
    try:
        ref = ElementTree.parse(flash_xml).getroot().findtext('scatter')
    except ElementTree.ParseError as exc:
        raise ValueError(f'The package flash.xml cannot be read: {exc}') from None
    if ref:
        path = (flash_xml.parent / ref.strip()).resolve()
        if path.is_file() and package_dir.resolve() in path.parents:
            return path
    found = sorted(package_dir.glob('*_Android_scatter.xml'))
    if not found:
        raise ValueError('The package has no Android scatter file.')
    return found[0]


def _read_scatter(path):
    try:
        root = ElementTree.parse(path).getroot()
    except ElementTree.ParseError as exc:
        raise ValueError(f'The scatter file cannot be read: {exc}') from None
    sizes = {}
    for entry in root.iter('partition_index'):
        name = (entry.findtext('partition_name') or '').strip()
        size = (entry.findtext('partition_size') or '').strip()
        if name and name not in sizes:
            try:
                sizes[name] = int(size, 0)
            except ValueError:
                raise ValueError(f'The scatter file has a bad size for {name}: {size!r}') from None
    return sizes


def image_partitions(sizes):
    """The device image: every partition of a scatter (name: size) except user data and the reserved regions."""
    return {name: size for name, size in sizes.items() if name not in IMAGE_EXCLUDED and size > 0}


def _os_hint(name):
    lower = name.lower()
    if 'iode' in lower:
        return 'iodeos'
    if 'ubuntu' in lower or 'ubports' in lower or re.search(r'(^|[-_.])ut([-_.]|$)', lower):
        return 'ubuntu-touch'
    return None


def inspect_package(path, cache_dir):
    """Describe an SP Flash package (.zip or extracted folder) for a factory dump."""
    path = Path(path)
    if path.is_file():
        if not zipfile.is_zipfile(path):
            raise ValueError('The chosen file is not a zip package.')
        sha256, md5 = _hashes(path)
        verified = _check_sidecar(path, sha256, md5)
        dest = Path(cache_dir) / sha256[:16]
        if not dest.is_dir():
            _extract(path, dest)
        flash_xml, package_dir = _locate(dest)
        package_name = path.name[:-4] if path.name.lower().endswith('.zip') else path.stem
    elif path.is_dir():
        verified = None
        flash_xml, package_dir = _locate(path)
        package_name = package_dir.name
    else:
        raise ValueError(f'The package was not found: {path}')
    scatter = _scatter_path(flash_xml, package_dir)
    partitions = _read_scatter(scatter)
    missing = [name for name in FACTORY_PARTITIONS if name not in partitions]
    if missing:
        raise ValueError('The package scatter file lacks factory partitions: ' + ', '.join(missing))
    return {'flash_xml': str(flash_xml), 'scatter': str(scatter), 'partitions': partitions,
            'package_name': package_name, 'os_hint': _os_hint(package_name), 'verified': verified}


# ---------------------------------------------------------------- built-in package

# The download agent and scatter file of the BraX3 (MT6835), shipped with the app so that a factory
# backup needs no OS package. iodéOS and Ubuntu Touch packages carry the same download agent and
# the same layout of the factory partitions. Source and checksums: assets/spflash/brax3/README.md.
# A change of these files is a new version of the app: update the files and the checksums together.
BUILTIN_DIR = Path(__file__).resolve().parent / 'assets' / 'spflash' / 'brax3'
BUILTIN_NAME = 'Built into the app (BraX3 · MT6835)'
BUILTIN_FILES = {
    'download_agent/DA_BR.bin': 'f8fc84afc9692e4ce3ea9ad5e2b0be2aaf9d83dc0627a5066ef1e03e897b55d3',
    'download_agent/flash.xml': 'b9327cb0e35fb952d6e5cbf622d915fdb5cab5804537a51c1f9689df2a041b09',
    'download_agent/flash.xsd': '1720850c300aa960611fe67ec10eb2dccf5df9fda18615e97c9abce7f9b2e058',
    'MT6835_Android_scatter.xml': 'e5affc28f97c8cf601b2e5f6564de61af4bb41bdc4c658182e1ba5280413cf0c',
}
_BUILTIN_BROKEN = ('The partition files built into the app are {problem} ({name}). Install the app again, '
                   'or choose an SP Flash package instead.')


def builtin_package(folder=None):
    """Describe the package files shipped with the app, after checking each against its checksum."""
    folder = Path(folder) if folder else BUILTIN_DIR
    for name, expected in BUILTIN_FILES.items():
        try:
            digest = hashlib.sha256((folder / name).read_bytes()).hexdigest()
        except OSError:
            raise ValueError(_BUILTIN_BROKEN.format(problem='missing', name=name)) from None
        if digest != expected:
            raise ValueError(_BUILTIN_BROKEN.format(problem='damaged', name=name))
    info = inspect_package(folder, None)
    return {**info, 'package_name': BUILTIN_NAME, 'os_hint': None, 'verified': True}


# ---------------------------------------------------------------- config

def build_config(flash_xml, out_dir, log_dir, partitions, *, system_os, allowed=FACTORY_PARTITIONS):
    """The SP Flash console config: READ-PARTITION for each name, then a cold reset.

    ``allowed`` is the allow-list of partition names; user data is never allowed.
    """
    partitions = tuple(partitions)
    if not partitions:
        raise ValueError('No partitions to read.')
    bad = [p for p in partitions if p not in allowed or p == USERDATA]
    if bad:
        raise ValueError('These partitions cannot be read: ' + ', '.join(map(str, bad)))
    if len(set(partitions)) != len(partitions):
        raise ValueError('A partition is listed twice.')
    if system_os not in SYSTEM_OS:
        raise ValueError(f'Unknown system_os: {system_os!r}')
    reads = ''.join(
        f'<READ-PARTITION version="1.0" partition="{name}"><target-file version="1.0" '
        f'file_type="LOCAL_FILE" file_name={quoteattr(os.path.join(out_dir, name + ".img"))}/>'
        '</READ-PARTITION>\n' for name in partitions)
    return (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<!-- READ-ONLY: READ-PARTITION only, then reboot. -->\n'
        '<cflashtool-config version="1.0"><general>\n'
        '<connect-args version="1.0" com_port_name="" baud_rate="" timeout_ms="180000" '
        'com_port_type="USB-PCIE" conn_stage="2nd DA">'
        f'<flash-xml>{escape(str(flash_xml))}</flash-xml><auth-file></auth-file><cert-file></cert-file>'
        '</connect-args>\n'
        f'<runtime-parameter version="1.0" da_log_level="INFO" system_os="{system_os}" battery_status="2" '
        'log_channel="UART" checksum_level="1" initialize_dram="YES"/>\n'
        f'<log-info version="1.0" log_path={quoteattr(str(log_dir))} clean_hours="0"/></general><commands>\n'
        f'{reads}'
        '<REBOOT version="1.0" action="COLD-RESET"/></commands></cflashtool-config>\n')


_GENERAL = ('connect-args', 'runtime-parameter', 'log-info')
_CONNECT_ARGS = ('flash-xml', 'auth-file', 'cert-file')


def _refuse(reason):
    raise DumpError(f'The SP Flash config is not read-only; refusing to run it ({reason}).')


def _exact_attrs(element, required, **values):
    """Exactly the ``required`` attributes; a value may be a string or a tuple of allowed strings."""
    if set(element.attrib) != set(required):
        _refuse(f'{element.tag} has attributes {sorted(element.attrib)}')
    for key, value in values.items():
        allowed = value if isinstance(value, tuple) else (value,)
        if element.get(key) not in allowed:
            _refuse(f'{element.tag} {key}={element.get(key)!r}')


def _validate_config(config_path, out_dir, flash_xml, log_dir, allowed=FACTORY_PARTITIONS):
    """Number of partition reads in a config, checked against an exact allow-list.

    The only shape accepted is the one ``build_config`` writes: ``general`` with
    the connection settings for ``flash_xml``, the runtime settings and logging
    into ``log_dir``, then ``commands`` holding READ-PARTITION for distinct
    allow-listed partitions into ``out_dir/<name>.img`` and one final COLD-RESET
    REBOOT. Anything else is refused before the tool starts.
    """
    try:
        root = ElementTree.parse(config_path).getroot()
    except (OSError, ElementTree.ParseError) as exc:
        raise DumpError(f'The SP Flash config cannot be read: {exc}') from None
    if root.tag != 'cflashtool-config':
        _refuse(f'root is {root.tag}')
    _exact_attrs(root, ('version',))
    if [c.tag for c in root] != ['general', 'commands']:
        _refuse('the root must hold only general and commands')
    general, commands = list(root)
    _exact_attrs(general, ())
    _exact_attrs(commands, ())
    if sum(1 for _ in root.iter('commands')) != 1:
        _refuse('more than one commands element')
    for element in root.iter():
        if element.tag != 'flash-xml' and (element.text or '').strip():
            _refuse(f'{element.tag} holds text')
        if (element.tail or '').strip():
            _refuse(f'text after {element.tag}')

    if [c.tag for c in general] != list(_GENERAL):
        _refuse('general must hold connect-args, runtime-parameter and log-info')
    connect, runtime, log_info = list(general)
    _exact_attrs(connect, ('version', 'com_port_name', 'baud_rate', 'timeout_ms', 'com_port_type',
                           'conn_stage'), com_port_name='', baud_rate='', com_port_type='USB-PCIE',
                 conn_stage='2nd DA')
    if not re.fullmatch(r'[0-9]+', connect.get('timeout_ms')):
        _refuse(f'timeout_ms={connect.get("timeout_ms")!r}')
    if [c.tag for c in connect] != list(_CONNECT_ARGS):
        _refuse('connect-args must hold flash-xml, auth-file and cert-file')
    for child in connect:
        _exact_attrs(child, ())
        if len(child):
            _refuse(f'{child.tag} has nested elements')
    flash_path = (connect[0].text or '').strip()
    if (not flash_path or not os.path.isfile(flash_path)
            or os.path.realpath(flash_path) != os.path.realpath(flash_xml)):
        _refuse(f'flash-xml is not the chosen package: {flash_path}')
    _exact_attrs(runtime, ('version', 'da_log_level', 'system_os', 'battery_status', 'log_channel',
                           'checksum_level', 'initialize_dram'),
                 da_log_level=('INFO', 'DEBUG', 'WARN', 'ERROR'), system_os=SYSTEM_OS,
                 battery_status=('0', '1', '2'), log_channel=('UART', 'USB'),
                 checksum_level=('1', '2', '4', '6'), initialize_dram=('YES', 'NO'))
    _exact_attrs(log_info, ('version', 'log_path', 'clean_hours'), clean_hours='0')
    if os.path.realpath(log_info.get('log_path')) != os.path.realpath(log_dir):
        _refuse(f'log_path is not the record\'s log folder: {log_info.get("log_path")}')
    for element in (runtime, log_info):
        if len(element):
            _refuse(f'{element.tag} has nested elements')

    out_real = os.path.realpath(out_dir)
    items = list(commands)
    if not items or items[-1].tag != 'REBOOT':
        _refuse('the last command must be a reboot')
    reboot, reads = items[-1], items[:-1]
    _exact_attrs(reboot, ('version', 'action'), action='COLD-RESET')
    if len(reboot):
        _refuse('REBOOT has nested elements')
    if not reads:
        _refuse('no partition reads')
    seen = set()
    for read in reads:
        if read.tag != 'READ-PARTITION':
            _refuse(f'command {read.tag}')
        _exact_attrs(read, ('version', 'partition'))
        name = read.get('partition')
        if name not in allowed or name == USERDATA or not re.fullmatch(r'[A-Za-z0-9_]+', name):
            _refuse(f'partition {name!r} is not on the allow-list of this backup')
        if name in seen:
            _refuse(f'partition {name} is read twice')
        seen.add(name)
        if [c.tag for c in read] != ['target-file']:
            _refuse(f'READ-PARTITION {name} must hold exactly one target-file')
        target = read[0]
        _exact_attrs(target, ('version', 'file_type', 'file_name'), file_type='LOCAL_FILE')
        if len(target):
            _refuse('target-file has nested elements')
        file_name = target.get('file_name')
        if (not os.path.isabs(file_name)
                or os.path.dirname(os.path.realpath(file_name)) != out_real
                or os.path.basename(file_name) != name + '.img'):
            _refuse(f'{name} would be saved outside the dump folder: {file_name}')
    return len(reads)


# ---------------------------------------------------------------- run

def tool_command(tool, config_path):
    tool = str(tool)
    if tool.lower().endswith('.sh'):
        return ['sh', tool, '-i', str(config_path)]
    return [tool, '-i', str(config_path)]


def _kill_tree(proc):
    if IS_WINDOWS:
        try:
            subprocess.run(['taskkill', '/T', '/F', '/PID', str(proc.pid)], capture_output=True,
                           creationflags=NO_WINDOW, timeout=15)
        except (OSError, subprocess.SubprocessError):
            pass
    else:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
    try:
        proc.kill()
    except OSError:
        pass
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        pass


def _is_connected(line):
    lower = line.lower()
    if 'connect brom successed' in lower:
        return True
    if 'disconnect' in lower or 'unsuccess' in lower:
        return False
    return re.search(r'\bconnect\b', lower) is not None and 'success' in lower


def _tells_progress(line):
    """True for a line the run is followed by: the connection, readback progress or a finished partition."""
    return _is_connected(line) or _PROGRESS.search(line) is not None or _PARTITION_DONE in line


def _follow_tool_log(log_dir, proc, put, poll=0.2):
    """Passes each line of the tool's own log to put, until the tool has exited and the log is read.

    The exit is checked before each read, so the last read takes in everything the tool wrote.
    """
    path, pos, rest = None, 0, b''
    while True:
        exited = proc.poll() is not None
        if path is None:
            try:
                path = next(Path(log_dir).rglob(_TOOL_LOG), None)
            except OSError:
                path = None
        if path is not None:
            try:
                with open(path, 'rb') as log:
                    log.seek(pos)
                    chunk = log.read()
            except OSError:
                chunk = b''
            pos += len(chunk)
            *complete, rest = (rest + chunk).split(b'\n')
            for raw in complete:
                put(raw.decode('utf-8', 'replace').rstrip('\r'))
        if exited:
            if rest:
                put(rest.decode('utf-8', 'replace').rstrip('\r'))
            return
        time.sleep(poll)


def run_dump(tool, config_path, *, out_dir, flash_xml, log_dir, on_progress, on_partition_done, should_cancel,
             on_started=None, on_connected=None, on_line=None, connect_timeout=180, total_timeout=600,
             popen=subprocess.Popen, allowed=FACTORY_PARTITIONS):
    """Run SP Flash Tool on a read-only config and follow its output.

    The config must be exactly what ``build_config`` writes for ``flash_xml``,
    ``out_dir`` and ``log_dir``; see ``_validate_config``.

    ``on_started()`` is called once right after the tool launches: the phone may
    then be restarted (``adb reboot``) so the tool catches it in download mode.
    ``on_connected()`` is called once, on the calling thread, when the tool reports
    that it has connected to the phone: from then on the phone must not be restarted.
    ``on_progress(percent)`` follows each readback line, ``on_partition_done(index)``
    each finished partition (0-based), and ``on_line(text)`` every output line.

    The tool's output is read from its stdout and from its own log in ``log_dir``: on Windows the tool
    writes only the log. The first of the two to report the connection or progress is followed from
    then on, so a tool that writes both is never counted twice.
    """
    expected = _validate_config(config_path, out_dir, flash_xml, log_dir, allowed)
    kwargs = dict(cwd=str(Path(tool).parent), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                  stderr=subprocess.STDOUT, text=True, encoding='utf-8', errors='replace', bufsize=1)
    if IS_WINDOWS:
        kwargs['creationflags'] = NO_WINDOW
    else:
        kwargs['start_new_session'] = True
    try:
        proc = popen(tool_command(tool, config_path), **kwargs)
    except OSError as exc:
        raise DumpError(f'SP Flash Tool could not start: {exc}') from None

    lines = queue.Queue()   # (source, line); line None once that source has ended

    def read():
        try:
            for raw in proc.stdout:
                lines.put(('stdout', raw.rstrip('\r\n')))
        except (OSError, ValueError):
            pass
        finally:
            lines.put(('stdout', None))

    def follow():
        try:
            _follow_tool_log(log_dir, proc, lambda text: lines.put(('log', text)))
        except Exception:  # noqa: BLE001 - the log is a second source; stdout still counts
            pass
        finally:
            lines.put(('log', None))

    readers = [threading.Thread(target=read, name='spflash-output', daemon=True),
               threading.Thread(target=follow, name='spflash-log', daemon=True)]
    for thread in readers:
        thread.start()
    start = time.monotonic()
    tail, done, connected, finished = [], 0, False, False
    source, ended = None, set()
    try:
        if on_started:
            on_started()
        while True:
            try:
                origin, line = lines.get(timeout=0.1)
            except queue.Empty:
                origin, line = None, ''
            if line is None:
                ended.add(origin)
                if len(ended) == len(readers):
                    break
                line = ''
            if line and source is not None and origin != source:
                line = ''       # the same run as told by the other source
            if line and source is None and _tells_progress(line):
                source = origin
            if line:
                tail = (tail + [line])[-15:]
                if on_line:
                    on_line(line)
                if not connected and _is_connected(line):
                    connected = True
                    if on_connected:
                        on_connected()
                match = _PROGRESS.search(line)
                if match:
                    on_progress(min(int(match.group(1)), 100))
                if _PARTITION_DONE in line:
                    on_partition_done(done)
                    done += 1
            if should_cancel():
                _kill_tree(proc)
                raise DumpCancelled('The backup was cancelled.')
            elapsed = time.monotonic() - start
            if not connected and elapsed > connect_timeout:
                _kill_tree(proc)
                raise DumpError(f'The phone did not appear in download mode within {connect_timeout:g} s. '
                                'Check the USB cable and that the phone restarted.')
            if elapsed > total_timeout:
                _kill_tree(proc)
                raise DumpError(f'SP Flash Tool did not finish within {total_timeout:g} s.')
        while True:
            try:
                code = proc.wait(timeout=0.2)
                break
            except subprocess.TimeoutExpired:
                if should_cancel():
                    _kill_tree(proc)
                    raise DumpCancelled('The backup was cancelled.') from None
                if time.monotonic() - start > total_timeout:
                    _kill_tree(proc)
                    raise DumpError(f'SP Flash Tool did not finish within {total_timeout:g} s.') from None
        finished = True
    finally:
        if not finished and proc.poll() is None:
            _kill_tree(proc)
        for thread in readers:
            thread.join(timeout=5)
        if proc.stdout:
            proc.stdout.close()
    if code != 0:
        raise DumpError(f'SP Flash Tool stopped with exit code {code}. Last output: ' + ' | '.join(tail[-5:]))
    if done != expected:
        raise DumpError(f'SP Flash Tool read {done} of {expected} partitions.')


# ---------------------------------------------------------------- verify

def verify_outputs(out_dir, partitions):
    """Size and SHA-256 of each dumped ``<name>.img``; sizes must match the scatter."""
    result = {}
    for name, size in partitions.items():
        path = Path(out_dir) / (name + '.img')
        if not path.is_file():
            raise DumpError(f'The dump of {name} is missing.')
        actual = path.stat().st_size
        if actual != size:
            raise DumpError(f'The dump of {name} has {actual} bytes; the scatter says {size}.')
        digest = hashlib.sha256()
        with open(path, 'rb') as f:
            while chunk := f.read(_CHUNK):
                digest.update(chunk)
        result[name] = {'size': actual, 'sha256': digest.hexdigest()}
    return result
