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
SYSTEM_OS = ('LINUX', 'WINDOWS')
TOOL_NAMES = (('SPFlashToolV6.exe', 'flash_tool.exe') if IS_WINDOWS
              else ('SPFlashToolV6.sh', 'flash_tool.sh', 'SPFlashToolV6'))
_PROGRESS = re.compile(r'(\d{1,3})% of data readback to PC')
_PARTITION_DONE = 'CMD:READ-PARTITION command execute successed'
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
    home = Path(home) if home else Path.home()
    folders = _subfolders(home / 'Programs', '*') + _subfolders(home, 'SP_Flash_Tool*')
    if data_root:
        folders += _subfolders(Path(data_root) / 'tools', '*')
    if IS_WINDOWS:
        folders += _subfolders('C:/', 'SP_Flash_Tool*')
    for folder in folders:
        found = _match_tool(folder)
        if found:
            return found
    return None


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
            os.replace(work, dest)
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


# ---------------------------------------------------------------- config

def build_config(flash_xml, out_dir, log_dir, partitions, *, system_os):
    """The SP Flash console config: READ-PARTITION for each name, then a cold reset."""
    partitions = tuple(partitions)
    if not partitions:
        raise ValueError('No partitions to read.')
    bad = [p for p in partitions if p not in FACTORY_PARTITIONS]
    if bad:
        raise ValueError('Only factory partitions can be read: ' + ', '.join(map(str, bad)))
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


def _read_only_count(config_path):
    """Number of partition reads in a config; anything but reads and one reboot is refused."""
    try:
        root = ElementTree.parse(config_path).getroot()
    except (OSError, ElementTree.ParseError) as exc:
        raise DumpError(f'The SP Flash config cannot be read: {exc}') from None
    commands = root.find('commands')
    tags = [c.tag for c in commands] if commands is not None else []
    reads = tags[:-1]
    ok = (root.tag == 'cflashtool-config' and len(tags) >= 2 and tags[-1] == 'REBOOT'
          and set(reads) == {'READ-PARTITION'}
          and all(c.get('partition') in FACTORY_PARTITIONS for c in list(commands)[:-1]))
    if not ok:
        raise DumpError('The SP Flash config is not read-only; refusing to run it '
                        f'(commands: {", ".join(tags) or "none"}).')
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
    return 'connect brom successed' in lower or ('connect' in lower and 'success' in lower)


def run_dump(tool, config_path, *, on_progress, on_partition_done, should_cancel,
             on_started=None, on_line=None, connect_timeout=180, total_timeout=600,
             popen=subprocess.Popen):
    """Run SP Flash Tool on a read-only config and follow its output.

    ``on_started()`` is called once right after the tool launches: the phone may
    then be restarted (``adb reboot``) so the tool catches it in download mode.
    ``on_progress(percent)`` follows each readback line, ``on_partition_done(index)``
    each finished partition (0-based), and ``on_line(text)`` every output line.
    """
    expected = _read_only_count(config_path)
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

    lines = queue.Queue()

    def read():
        try:
            for raw in proc.stdout:
                lines.put(raw.rstrip('\r\n'))
        except (OSError, ValueError):
            pass
        finally:
            lines.put(None)

    reader = threading.Thread(target=read, name='spflash-output', daemon=True)
    reader.start()
    start = time.monotonic()
    tail, done, connected, finished = [], 0, False, False
    try:
        if on_started:
            on_started()
        while True:
            try:
                line = lines.get(timeout=0.1)
            except queue.Empty:
                line = ''
            if line is None:
                break
            if line:
                tail = (tail + [line])[-15:]
                if on_line:
                    on_line(line)
                if not connected and _is_connected(line):
                    connected = True
                match = _PROGRESS.search(line)
                if match:
                    on_progress(min(int(match.group(1)), 100))
                if _PARTITION_DONE in line:
                    on_partition_done(done)
                    done += 1
            if should_cancel():
                _kill_tree(proc)
                raise DumpCancelled('The factory partitions backup was cancelled.')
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
                    raise DumpCancelled('The factory partitions backup was cancelled.') from None
                if time.monotonic() - start > total_timeout:
                    _kill_tree(proc)
                    raise DumpError(f'SP Flash Tool did not finish within {total_timeout:g} s.') from None
        finished = True
    finally:
        if not finished and proc.poll() is None:
            _kill_tree(proc)
        reader.join(timeout=5)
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
