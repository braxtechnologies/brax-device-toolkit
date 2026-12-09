"""My data backup (level 3): a file-by-file copy of the user's files over ADB into mydata/<record>.

Read-only on the phone: the job lists the files (`find` + `stat`), copies them with `adb pull` and
reads the list of installed apps. Nothing is written, installed or deleted on the phone, and the
phone does not restart, so the job leaves no recovery lock.

What is copied depends on the OS:
  iodéOS        shared storage (/sdcard) except its Android folder, which holds app caches and data
                that only the apps themselves can use; apps from `pm list packages -3`.
  Ubuntu Touch  Documents, Downloads, Music, Pictures and Videos of the phablet user, when Developer
                mode makes the phone reachable over ADB; apps from `click list`.

The record folder holds files/ (the copied tree), files.json (path, size and SHA-256 of every file),
apps.json, manifest.json and manifest.sha256. Every file the phone listed must be on the PC with the
same size, otherwise nothing is saved as a verified backup: a failed or cancelled run has no manifest
(so it is never listed as a backup) and holds FAILED.txt with the reason.
"""
import hashlib
import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path, PurePosixPath

from brax_snwriter import profiles
from brax_snwriter.app.jobs import JobCancelled
from brax_snwriter.app.paths import new_record_path
from brax_snwriter.app.services import restart
from brax_snwriter.app.services.dump import SPACE_MARGIN, _mark_failed, _now, _private
from brax_snwriter.app.services.meta import profile_for
from brax_snwriter.app.services.selection import selected_device
from brax_snwriter.platform_support import NO_WINDOW
from brax_snwriter.serial_record import _save_exclusive

TITLE = 'My data backup'
DATA_STEPS = ('Check the phone', 'List files', 'Copy files', 'Verify & save')
FOLDER = 'mydata'
RESTORE_TITLE = 'My data restore'
RESTORE_STEPS = ('Check the backup', 'Check the phone', 'Copy files', 'Verify')
LIST_TIMEOUT = 600      # seconds for the phone to list its files
ADB_TIMEOUT = 30
POLL = 0.3              # seconds between checks of a running copy (cancel, progress)
_CHUNK = 1024 * 1024
_LISTED = re.compile(r'(\d+) (/.*)')
DEVELOPER_MODE = ('Turn on Developer mode on the phone (Settings → About → Developer mode) and unlock its '
                  'screen, so its files can be read over USB.')


class Source:
    """Where the user's files are on one OS, and how its apps are listed."""

    def __init__(self, root, only=None, skip=(), apps=None, describe=''):
        self.root, self.only, self.skip, self.apps, self.describe = root, only, tuple(skip), apps, describe


SOURCES = {
    profiles.IODEOS.name: Source('/sdcard', skip=('Android',), apps='pm list packages -3 --show-versioncode',
                                 describe='Shared storage (photos, downloads, documents, music), without the '
                                          'Android folder of app caches'),
    profiles.UBUNTU_TOUCH.name: Source('/home/phablet', only=('Documents', 'Downloads', 'Music', 'Pictures',
                                                              'Videos'), apps='click list',
                                       describe='Documents, Downloads, Music, Pictures and Videos'),
}


def _quote(text):
    return "'" + str(text).replace("'", "'\\''") + "'"


def parse_listing(output, root):
    """[(relative path, size)] from `stat -c '%s %n'` lines; a name with a line break spans lines."""
    prefix = root.rstrip('/') + '/'
    found = []
    for line in output.split('\n'):
        match = _LISTED.fullmatch(line)
        if match and match.group(2).startswith(prefix):
            found.append([match.group(2)[len(prefix):], int(match.group(1))])
        elif found and line:
            found[-1][0] += '\n' + line
    return [(path, size) for path, size in found]


def parse_apps(output, profile_name):
    """[{'name', 'version'}] from `pm list packages --show-versioncode` or `click list`."""
    apps = []
    for line in output.splitlines():
        line = line.strip()
        if not line:
            continue
        if profile_name == profiles.UBUNTU_TOUCH.name:
            name, _, version = line.partition('\t')
        else:
            match = re.fullmatch(r'package:(\S+)(?:\s+versionCode:(\S+))?', line)
            if not match:
                continue
            name, version = match.group(1), match.group(2) or ''
        apps.append({'name': name.strip(), 'version': version.strip()})
    return sorted(apps, key=lambda a: a['name'])


def _unsafe(relative):
    parts = PurePosixPath(relative).parts
    return not parts or relative.startswith('/') or '..' in parts or '\x00' in relative


class DataService:
    """Runs the My data backup. Every phone-facing call can be replaced in tests."""

    def __init__(self, data_root, adb_path=lambda: None, *, runner=subprocess.run, popen=subprocess.Popen,
                 reachable=None, poll=POLL):
        self._root = Path(data_root)
        self._adb_path = adb_path
        self._runner = runner
        self._popen = popen
        # Whether `adb devices` lists the phone as ready (an Ubuntu Touch phone with Developer mode on).
        self._reachable = reachable or (lambda adb, serial: restart.AutoRestart(runner).listed(adb, serial) is True)
        self._poll = poll

    # --- support ------------------------------------------------------------------------------

    def support(self, device):
        """Whether the backup can run on a device snapshot, why not, and what it copies."""
        def answer(reason, source=None):
            return {'supported': reason is None, 'reason': reason, 'copies': source.describe if source else None,
                    'root': source.root if source else None}
        if not device:
            return answer('Connect a BraX3 to back up your data.')
        if not device.get('supported'):
            return answer(device.get('unsupported_reason') or 'This phone is not supported.')
        try:
            profile = profile_for(device)
        except ValueError:
            return answer('The OS build of this phone is not recognised.')
        source = SOURCES.get(profile.name)
        if source is None:
            return answer(f'My data backup is not available for {profile.label}.')
        adb = self._adb_path()
        if not adb:
            return answer('ADB was not found. Set it up on the Setup screen first.', source)
        if device.get('mode', 'normal') != 'normal':
            return answer('Start the phone normally to back up your data.', source)
        if not profile.adb and not self._reachable(adb, device['serial']):
            return answer(DEVELOPER_MODE, source)
        return answer(None, source)

    # --- job ----------------------------------------------------------------------------------

    def _shell(self, adb, serial, command, timeout=ADB_TIMEOUT):
        """stdout of a shell command on the phone. Raises ValueError when it cannot be run."""
        try:
            done = self._runner([adb, '-s', serial, 'shell', command], capture_output=True, text=True,
                                encoding='utf-8', errors='surrogateescape', timeout=timeout,
                                creationflags=NO_WINDOW)
        except subprocess.TimeoutExpired:
            raise ValueError('The phone did not answer in time. Check the cable and that its screen is '
                             'unlocked.') from None
        except (OSError, subprocess.SubprocessError) as exc:
            raise ValueError(f'ADB could not be run: {exc}') from None
        if done.returncode != 0:
            detail = (done.stderr or done.stdout or '').strip().splitlines()
            raise ValueError('The phone could not be read over USB' + (f': {detail[-1]}' if detail else '') +
                             '. Check the cable and that its screen is unlocked.')
        return done.stdout or ''

    def _tops(self, adb, serial, source):
        """The top-level entries of the source to copy, in name order."""
        root = source.root.rstrip('/')
        if source.only:
            test = ' '.join(f'[ -e {_quote(root + "/" + name)} ] && echo {_quote(name)};' for name in source.only)
            names = self._shell(adb, serial, test + ' true').splitlines()
        else:
            names = self._shell(adb, serial, f'ls -A1 {_quote(root + "/")}').splitlines()
        names = [n.strip('\r') for n in names if n.strip('\r')]
        return sorted(n for n in names if n not in source.skip and n not in ('.', '..') and '/' not in n)

    def _list_files(self, adb, serial, source, tops):
        if not tops:
            return []
        root = source.root.rstrip('/')
        paths = ' '.join(_quote(f'{root}/{name}') for name in tops)
        # `find` reports unreadable folders on stderr and still lists the rest; `true` keeps the exit code.
        output = self._shell(adb, serial, f"find {paths} -type f -exec stat -c '%s %n' {{}} + 2>/dev/null; true",
                             timeout=LIST_TIMEOUT)
        return parse_listing(output, root)

    def run(self, ctx, device):
        """The backup job: list, copy, verify, save."""
        support = self.support(device)
        if not support['supported']:
            raise ValueError(support['reason'])
        profile = profile_for(device)
        source = SOURCES[profile.name]
        serial, adb = device['serial'], self._adb_path()
        started = _now()

        # 0-1: Check the phone, List files.
        ctx.step(DATA_STEPS[0])
        tops = self._tops(adb, serial, source)
        ctx.step(DATA_STEPS[1])
        listed = self._list_files(adb, serial, source, tops)
        bad = [path for path, _ in listed if _unsafe(path)]
        if bad:
            raise ValueError(f'The phone lists a file with an unsafe path: {bad[0]!r}')
        total = sum(size for _, size in listed)
        ctx.log({'msg': f'{TITLE}: {len(listed)} files, {total / 2**20:.1f} MiB in {source.root}', 'level': 'info'})
        try:
            apps = parse_apps(self._shell(adb, serial, source.apps), profile.name)
        except ValueError as exc:
            apps = None
            ctx.log({'msg': f'The list of installed apps could not be read: {exc}', 'level': 'warn'})
        if ctx.cancelled:
            raise JobCancelled()
        parent = self._root / FOLDER
        parent.mkdir(parents=True, exist_ok=True)
        try:
            free = shutil.disk_usage(parent).free
        except OSError:
            free = None
        if free is not None and free < total + SPACE_MARGIN:
            raise ValueError(f'Not enough free disk space for your data: {total / 2**30:.1f} GiB are needed in '
                             f'{parent}, {free / 2**30:.1f} GiB are free.')
        out_dir = new_record_path(parent)
        out_dir.mkdir(mode=0o700)
        os.chmod(out_dir, 0o700)
        ctx.record_dir = out_dir
        try:
            files_dir = out_dir / 'files'
            files_dir.mkdir(mode=0o700)
            ctx.log({'msg': f'{TITLE}: saving into {out_dir}', 'level': 'info'})

            # 2: Copy files.
            ctx.step(DATA_STEPS[2])
            self._copy(ctx, adb, serial, source, tops, files_dir, total)

            # 3: Verify & save.
            ctx.step(DATA_STEPS[3])
            files = self._verify(ctx, files_dir, listed)
            files_payload = json.dumps(files, indent=1, ensure_ascii=False).encode('utf-8', 'surrogateescape')
            _save_exclusive(out_dir / 'files.json', files_payload)
            _save_exclusive(out_dir / 'apps.json', json.dumps(apps or [], indent=1).encode('utf-8'))
            manifest = {'serial': serial, 'fingerprint': device.get('fingerprint'), 'profile': profile.name,
                        'os_label': device.get('os_label') or None,
                        'root': source.root, 'folders': tops, 'files': len(files), 'bytes': total,
                        'apps': None if apps is None else len(apps),
                        'files_sha256': hashlib.sha256(files_payload).hexdigest(),
                        'started': started, 'finished': _now()}
            payload = json.dumps(manifest, indent=2, sort_keys=True).encode('utf-8')
            _save_exclusive(out_dir / 'manifest.json', payload)
            _save_exclusive(out_dir / 'manifest.sha256', hashlib.sha256(payload).hexdigest().encode('ascii'))
        except BaseException as exc:
            _mark_failed(out_dir, exc)
            raise
        _private(out_dir)
        ctx.log({'msg': f'{TITLE} saved: {len(files)} files in {out_dir}', 'level': 'ok'})
        return {'record_id': out_dir.name, 'path': str(out_dir), 'files': len(files), 'bytes': total,
                'apps': None if apps is None else len(apps), 'folders': tops}

    def _copy(self, ctx, adb, serial, source, tops, files_dir, total):
        """`adb pull` of each top-level entry into files_dir, with progress by the bytes on disk."""
        root = source.root.rstrip('/')
        shown = -1
        for name in tops:
            if ctx.cancelled:
                raise JobCancelled()
            try:
                proc = self._popen([adb, '-s', serial, 'pull', '-a', f'{root}/{name}', str(files_dir) + os.sep],
                                   stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                   text=True, encoding='utf-8', errors='replace', creationflags=NO_WINDOW)
            except OSError as exc:
                raise ValueError(f'ADB could not be run: {exc}') from None
            checked = 0.0
            try:
                while True:
                    try:
                        output, _ = proc.communicate(timeout=self._poll)
                        break
                    except subprocess.TimeoutExpired:
                        pass
                    if ctx.cancelled:
                        raise JobCancelled()
                    if total and time.monotonic() - checked >= 2:
                        checked = time.monotonic()
                        overall = min(99, int(100 * _tree_size(files_dir) / total))
                        if overall // 5 > shown // 5:
                            shown = overall
                            ctx.progress(overall, 100, log=False)
            finally:
                if proc.poll() is None:
                    proc.kill()
                    try:
                        proc.communicate(timeout=10)
                    except (subprocess.SubprocessError, OSError):
                        pass
            if proc.returncode != 0:
                detail = (output or '').strip().splitlines()
                raise ValueError(f'Copying {name} from the phone failed' + (f': {detail[-1]}' if detail else '') +
                                 '. Check the cable and that the phone stays unlocked.')
        ctx.progress(100, 100, log=False)

    @staticmethod
    def _verify(ctx, files_dir, listed):
        """[{'path', 'size', 'sha256'}] of the copies; every listed file must be there with its size."""
        files, wrong = [], []
        for relative, size in sorted(listed):
            if ctx.cancelled:
                raise JobCancelled()
            path = files_dir.joinpath(*PurePosixPath(relative).parts)
            try:
                actual = path.stat().st_size if path.is_file() else None
            except OSError:
                actual = None
            if actual != size:
                wrong.append(relative)
                continue
            digest = hashlib.sha256()
            with open(path, 'rb') as f:
                while chunk := f.read(_CHUNK):
                    digest.update(chunk)
            files.append({'path': relative, 'size': size, 'sha256': digest.hexdigest()})
        if wrong:
            more = f' and {len(wrong) - 3} more' if len(wrong) > 3 else ''
            raise ValueError(f'{len(wrong)} of {len(listed)} files are missing or differ in size on this PC '
                             f'({", ".join(wrong[:3])}{more}). Leave the phone idle and unlocked, then try again. '
                             'Nothing was saved as a verified backup.')
        return files


    # --- restore ------------------------------------------------------------------------------

    def _record(self, record_id):
        """(folder, manifest, files) of a verified My data backup. Raises ValueError otherwise."""
        if not isinstance(record_id, str) or not re.fullmatch(r'[A-Za-z0-9T_-]{8,64}', record_id):
            raise ValueError('Choose a My data backup first.')
        folder = self._root / FOLDER / record_id
        try:
            payload = (folder / 'manifest.json').read_bytes()
            expected = (folder / 'manifest.sha256').read_text(encoding='ascii').strip()
            manifest = json.loads(payload)
            files_payload = (folder / 'files.json').read_bytes()
            files = json.loads(files_payload.decode('utf-8', 'surrogateescape'))
        except (OSError, ValueError):
            raise ValueError('This My data backup cannot be read.') from None
        if (hashlib.sha256(payload).hexdigest() != expected or not isinstance(manifest, dict)
                or hashlib.sha256(files_payload).hexdigest() != manifest.get('files_sha256')
                or not isinstance(files, list)):
            raise ValueError('This My data backup does not match its checksum. It is not restored.')
        for entry in files:
            if (not isinstance(entry, dict) or not isinstance(entry.get('path'), str) or _unsafe(entry['path'])
                    or not isinstance(entry.get('size'), int) or not isinstance(entry.get('sha256'), str)):
                raise ValueError('This My data backup lists a file that cannot be restored safely.')
        return folder, manifest, files

    def restore_plan(self, device, record_id):
        """What restoring a My data backup onto the selected phone would do; nothing touches the phone."""
        folder, manifest, files = self._record(record_id)
        support = self.support(device)
        reason = None if support['supported'] else support['reason']
        if reason is None and profile_for(device).name != manifest.get('profile'):
            labels = {profiles.IODEOS.name: 'iodéOS', profiles.UBUNTU_TOUCH.name: 'Ubuntu Touch'}
            made = labels.get(manifest.get('profile'), 'another OS')
            reason = (f'These files were backed up on {made}. Install {made} first, then restore them: the two '
                      'systems keep files in different places.')
        return {'record_id': record_id, 'files': len(files), 'bytes': sum(f['size'] for f in files),
                'root': support['root'] if support['supported'] else manifest.get('root'),
                'folders': manifest.get('folders') or [], 'same_phone': bool(device) and device.get('serial') == manifest.get('serial'),
                'from_serial': manifest.get('serial'), 'blocked': reason is not None, 'reason': reason,
                'rules': 'Files that are already on the phone are left as they are; nothing is overwritten or deleted.'}

    def restore(self, ctx, device, record_id):
        """The restore job: check the backup, see what the phone has, copy what is missing, verify.

        Nothing on the phone is overwritten or deleted: a file that already exists there is left alone
        (and reported when its size differs from the backup).
        """
        plan = self.restore_plan(device, record_id)
        if plan['blocked']:
            raise ValueError(plan['reason'])
        folder, _, files = self._record(record_id)
        source = SOURCES[profile_for(device).name]
        serial, adb, root = device['serial'], self._adb_path(), source.root.rstrip('/')
        files_dir = folder / 'files'

        ctx.step(RESTORE_STEPS[0])
        for entry in files:
            if ctx.cancelled:
                raise JobCancelled()
            path = files_dir.joinpath(*PurePosixPath(entry['path']).parts)
            digest = hashlib.sha256()
            try:
                with open(path, 'rb') as f:
                    while chunk := f.read(_CHUNK):
                        digest.update(chunk)
            except OSError:
                raise ValueError(f'The backup lacks {entry["path"]}. Nothing was copied to the phone.') from None
            if digest.hexdigest() != entry['sha256']:
                raise ValueError(f'{entry["path"]} in the backup does not match its checksum. Nothing was copied '
                                 'to the phone.')

        ctx.step(RESTORE_STEPS[1])
        tops = sorted({PurePosixPath(e['path']).parts[0] for e in files})
        on_phone = dict(self._list_files(adb, serial, source, tops))
        missing = [e for e in files if e['path'] not in on_phone]
        differs = sorted(e['path'] for e in files if e['path'] in on_phone and on_phone[e['path']] != e['size'])
        total = sum(e['size'] for e in missing) or 1
        ctx.log({'msg': f'{RESTORE_TITLE}: {len(missing)} of {len(files)} files to copy into {root}; '
                        f'{len(files) - len(missing)} are already on the phone', 'level': 'info'})

        ctx.step(RESTORE_STEPS[2])
        folders = sorted({str(PurePosixPath(root, e['path']).parent) for e in missing})
        for start in range(0, len(folders), 50):
            self._shell(adb, serial, 'mkdir -p ' + ' '.join(_quote(f) for f in folders[start:start + 50]))
        done, shown = 0, -1
        for entry in missing:
            if ctx.cancelled:
                raise JobCancelled()
            local = files_dir.joinpath(*PurePosixPath(entry['path']).parts)
            try:
                pushed = self._runner([adb, '-s', serial, 'push', '-a', str(local), f'{root}/{entry["path"]}'],
                                      capture_output=True, text=True, encoding='utf-8', errors='replace',
                                      timeout=LIST_TIMEOUT + entry['size'] // (256 * 1024), creationflags=NO_WINDOW)
            except (OSError, subprocess.SubprocessError) as exc:
                raise ValueError(f'Copying {entry["path"]} to the phone failed: {exc}') from None
            if pushed.returncode != 0:
                detail = (pushed.stdout or pushed.stderr or '').strip().splitlines()
                raise ValueError(f'Copying {entry["path"]} to the phone failed' + (f': {detail[-1]}' if detail else '')
                                 + '. Check the cable and that the phone stays unlocked. Files copied so far stay '
                                   'on the phone; run the restore again to copy the rest.')
            done += entry['size']
            overall = min(99, int(100 * done / total))
            if overall // 5 > shown // 5:
                shown = overall
                ctx.progress(overall, 100, log=False)
        ctx.progress(100, 100, log=False)

        ctx.step(RESTORE_STEPS[3])
        after = dict(self._list_files(adb, serial, source, tops))
        wrong = sorted(e['path'] for e in missing if after.get(e['path']) != e['size'])
        if wrong:
            more = f' and {len(wrong) - 3} more' if len(wrong) > 3 else ''
            raise ValueError(f'{len(wrong)} copied files are missing or differ in size on the phone '
                             f'({", ".join(wrong[:3])}{more}). Run the restore again.')
        if differs:
            count = '1 file already on the phone differs' if len(differs) == 1 else \
                f'{len(differs)} files already on the phone differ'
            ctx.log({'msg': f'{count} from the backup and left as '
                            f'they are: {", ".join(differs[:5])}{"…" if len(differs) > 5 else ""}', 'level': 'warn'})
        ctx.log({'msg': f'{RESTORE_TITLE}: {len(missing)} files copied to {root}', 'level': 'ok'})
        return {'record_id': record_id, 'copied': len(missing), 'bytes': sum(e['size'] for e in missing),
                'already_there': len(files) - len(missing), 'kept_different': differs, 'root': root}


def _tree_size(folder):
    total = 0
    for base, _, names in os.walk(folder):
        for name in names:
            try:
                total += os.lstat(os.path.join(base, name)).st_size
            except OSError:
                pass
    return total


def job_kinds(service, monitor):
    """records.data (read-only, no params) and records.data_restore {record}."""
    def data(ctx, params):
        return service.run(ctx, selected_device(monitor))

    def data_restore(ctx, params):
        return service.restore(ctx, selected_device(monitor), params.get('record'))

    # records.data_restore copies files to the phone's user storage and never overwrites or deletes; it
    # cannot leave the phone unable to start, so it sets no recovery lock either.
    return {'records.data': (data, False), 'records.data_restore': (data_restore, False)}
