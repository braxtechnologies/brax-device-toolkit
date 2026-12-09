"""Full backup of an Ubuntu Touch phone (level 4): everything in /userdata as one archive, and back.

Ubuntu Touch keeps apps, app data, settings and the user's files in /userdata as plain ext4, so root
can read all of it while the phone runs, except files encrypted (fscrypt) with a key the phone has not
loaded: nothing can read those, so they are left out, named in a warning and in the manifest. The backup packs it with the phone's own tar and streams it
over ADB into fulldata/<record>/userdata.tar: only what is used is copied (not the free space of the
partition), and nothing is written on the phone. iodéOS is refused: it encrypts its data so that only
the phone itself can read it.

Root is `sudo` with the phone's passcode. The passcode is sent on the standard input of that one
command and nowhere else: it is not in a command line, a log, a record or a setting, and it is not
kept after the job. The commands run on the phone are the fixed strings below.

The record folder holds userdata.tar, manifest.json and manifest.sha256. A backup is saved only when
tar finished, the archive reads back from start to end on this PC and it holds the user's data; a
failed or cancelled run has no manifest (so it is never listed as a backup) and holds FAILED.txt.

The restore writes the archive back over /userdata of the same phone on the same OS build, as root,
then restarts the phone. Files of the archive replace those on the phone; files the archive does not
have stay. It is meant for a phone that was just reinstalled (or had its device image restored).
"""
import base64
import binascii
import hashlib
import json
import os
import re
import shutil
import subprocess
import tarfile
import threading
import time
from pathlib import Path

from brax_snwriter import profiles
from brax_snwriter.app.jobs import JobCancelled, NothingWritten
from brax_snwriter.app.paths import new_record_path
from brax_snwriter.app.services import restart
from brax_snwriter.app.services.dump import SPACE_MARGIN, _mark_failed, _now, _private
from brax_snwriter.app.services.meta import profile_for
from brax_snwriter.app.services.selection import selected_device
from brax_snwriter.app.services.userdata import DEVELOPER_MODE
from brax_snwriter.platform_support import IS_WINDOWS, NO_WINDOW
from brax_snwriter.serial_record import _save_exclusive

TITLE = 'Full backup'
FOLDER = 'fulldata'
STEPS = ('Check the phone', 'Copy everything', 'Verify & save')
RESTORE_TITLE = 'Full restore'
RESTORE_STEPS = ('Check the backup', 'Check the phone', 'Write everything back', 'Restart the phone')
RESTORE_WORD = 'RESTORE'
ROOT = '/userdata'
ARCHIVE = 'userdata.tar'
EXCLUDED = ('cache', 'lost+found')
REQUIRED = 'user-data'      # the folder of the user's files and app data: an archive without it is not a backup
ROOT_OK = 'BRAX-ROOT-OK'    # printed by the phone once sudo accepted the passcode
# Printed by the phone with tar's exit code. The exit code of `adb shell` is not used: the adbd of Ubuntu
# Touch 0.9.8 on the BraX3 returns 0 whatever the command returned (seen on a phone, 2026-12-08).
TAR_DONE = 'BRAX-TAR:'
ADB_TIMEOUT = 30
RESTART_LEAVE = 60          # seconds for the phone to leave USB after the restore
RESTART_BACK = 300          # seconds for it to come back
_CHUNK = 1024 * 1024
_STDERR_KEPT = 64 * 1024

# Fixed commands; the passcode is the first line of their standard input (sudo -S), nothing else varies.
_EXCLUDES = ' '.join(f'--exclude=./{name}' for name in EXCLUDED)
CHECK_CMD = f"sudo -S -p '' sh -c 'echo {ROOT_OK} >&2'"
_PACK = f"tar -C {ROOT} -cpf - --numeric-owner --one-file-system {_EXCLUDES} .; echo {TAR_DONE}$? >&2"
BACKUP_CMD = f"sudo -S -p '' sh -c 'echo {ROOT_OK} >&2; {_PACK}'"
# On Windows the adb client passes the streams of `adb shell` through text mode: every LF of the archive
# arrived as CR LF, and data sent to the phone lost its CRs and ended at the first Ctrl-Z byte (seen with
# adb 37.0.1 and a BraX3, 2026-12-09; `adb exec-out` gave nothing with this phone). So there the archive
# crosses as base64 text, which those changes cannot damage: the phone's own base64 encodes or decodes it.
BACKUP_CMD_TEXT = f"sudo -S -p '' sh -c 'echo {ROOT_OK} >&2; {{ {_PACK}; }} | base64 -w 0'"
# The restore, as first run on a phone (2026-12-08), stopped for good after 1.8 GB: a freshly installed phone
# has no clock yet, so tar warned about every file's time stamp, and the phone's adbd, busy feeding tar, did
# not collect the warnings; meanwhile adbd kept all incoming data in memory (1.2 GB). So here:
#   - tar's own messages go to a file on the phone (their end is printed afterwards), without that warning;
#   - tar reports how far it has read (a checkpoint line on stdout every CHECKPOINT records), and the PC
#     never sends more than WINDOW bytes ahead of that.
CP = 'BRAX-CP:'
RECORD = 10240              # bytes of one tar record (blocking factor 20)
CHECKPOINT = 2048           # records between two checkpoint lines: about 21 MB
WINDOW = 64 * 1024 * 1024   # bytes the PC may be ahead of what tar has read
STALL = 300                 # seconds without progress on the phone before the restore is given up
ERR_FILE = '/run/brax-restore.err'
BAD_TEXT_FILE = '/run/brax-restore.b64'   # written by the phone when the base64 text it got was not valid
BAD_TEXT_STATUS = 74


def _restore_cmd(text):
    """The restore command; with text, the archive arrives as base64 and the phone decodes it."""
    source = f"{{ base64 -d || echo bad >{BAD_TEXT_FILE}; }} | " if text else ''
    judged = f"[ -s {BAD_TEXT_FILE} ] && s={BAD_TEXT_STATUS}; rm -f {BAD_TEXT_FILE}; " if text else ''
    return (f"sudo -S -p '' sh -c 'echo {ROOT_OK} >&2; {source}tar -C {ROOT} -xpf - --numeric-owner --overwrite "
            f"--warning=no-timestamp --checkpoint={CHECKPOINT} "
            f'--checkpoint-action=exec="echo {CP}\\$TAR_CHECKPOINT" 2>{ERR_FILE}; '
            f"s=$?; {judged}sync; tail -c 3000 {ERR_FILE} >&2; rm -f {ERR_FILE}; echo {TAR_DONE}$s >&2; "
            "[ $s -eq 0 ] && { (sleep 3; reboot) >/dev/null 2>&1 & }; exit $s'")


RESTORE_CMD = _restore_cmd(False)
RESTORE_CMD_TEXT = _restore_cmd(True)
_TEXT_CHUNK = 3 * 256 * 1024   # a multiple of 3 bytes, so every chunk encodes without padding inside the stream
USED_CMD = f'df -B1 --output=used,avail {ROOT} | tail -n 1'
# The phone's label is just "Ubuntu Touch"; its build is in system-image ("version device: 0.9.8-beta-20261207").
BUILD_CMD = 'system-image-cli -i'
_BUILD = re.compile(r'^version device:\s*(\S+)\s*$', re.M)

IODEOS_REASON = ('A full backup is available on Ubuntu Touch only: iodéOS encrypts its data so that only the phone '
                 'itself can read it.')
WRONG_PASSCODE = 'The phone did not accept the passcode. Nothing was changed.'


NothingChanged = NothingWritten  # a refusal before anything was written: a restore leaves no recovery lock


def _cancelled_before_write():
    exc = JobCancelled()
    exc.nothing_written = True
    return exc


def _passcode(value):
    if not isinstance(value, str) or not value or len(value) > 128 or '\n' in value or '\r' in value or '\x00' in value:
        raise NothingChanged('Type the passcode of the phone (the one that unlocks its screen).')
    return value


# Files tar cannot open because they are encrypted (fscrypt) with a key the phone has not loaded, seen on a
# BraX3 with Ubuntu Touch (2026-12-09): nothing can read them, root included, so they cannot be in any backup.
# GNU tar goes on past them and exits 2. Only these, warnings about files that changed while read and tar's
# closing line are accepted; any other error still fails the backup.
_NO_KEY = re.compile(r'tar: (.+?): (?:Warning: )?Cannot \w+: Required key not available')
_TAR_CHANGED = re.compile(r'tar: .+: (?:file changed as we read it|file removed before we read it|socket ignored)')
_TAR_FAILED_EXIT = 'tar: Exiting with failure status due to previous errors'


SKIPPED_KEPT = 5000   # paths of left-out encrypted items kept for the manifest; all of them are counted


class _TarVerdict:
    """Sorts tar's messages line by line as they arrive, so a long run of them is judged in full.

    A folder encrypted without its key gives one message per item in it (632 on the phone where this was
    seen), far more than the kept tail of the messages.
    """

    def __init__(self):
        self.skipped, self.count, self.changed, self.other = [], 0, False, False
        self._rest = b''

    def feed(self, chunk):
        *lines, self._rest = (self._rest + chunk).split(b'\n')
        for line in lines:
            self._line(line.decode('utf-8', 'replace').strip())

    def close(self):
        if self._rest:
            self._line(self._rest.decode('utf-8', 'replace').strip())
            self._rest = b''

    def _line(self, line):
        if not line.startswith('tar: '):
            return      # our markers and anything sudo or the shell printed are not tar's verdict
        found = _NO_KEY.fullmatch(line)
        if found:
            self.count += 1
            if len(self.skipped) < SKIPPED_KEPT:
                self.skipped.append(found.group(1))
        elif _TAR_CHANGED.fullmatch(line):
            self.changed = True
        elif line != _TAR_FAILED_EXIT:
            self.other = True

    def encrypted_only(self):
        """True when tar's only failures were encrypted items without their key."""
        return self.count > 0 and not self.other


def _encrypted_skips(said):
    """(paths, whether files changed while read) when tar's only failures in said were encrypted items without
    their key, else None."""
    verdict = _TarVerdict()
    verdict.feed(said.encode('utf-8'))
    verdict.close()
    return (verdict.skipped, verdict.changed) if verdict.encrypted_only() else None


def _top_folders(paths, depth=3):
    """The distinct leading parts of the left-out paths ('./user-data/phablet/<name>'), for the warning."""
    return sorted({'/'.join(p.split('/')[:depth + 1]) for p in paths})


def _tail(lines, count=3):
    """The last lines the phone printed, without our markers."""
    kept = [line.strip() for line in lines.splitlines() if line.strip() and ROOT_OK not in line
            and not line.startswith(TAR_DONE)]
    return ' · '.join(kept[-count:])


class _Stderr:
    """Reads a pipe in the background and keeps its last part, so the phone never blocks on it.

    The root marker is remembered once it was seen: a long run of messages must not push it out of the
    kept part, or a write that started would be reported as never started.
    """

    def __init__(self, proc):
        proc.brax_errors = self
        self._pipe, self._kept, self._root = proc.stderr, b'', False
        self.truncated = False   # True once the start of the messages was dropped
        self.verdict = _TarVerdict()   # every line of tar's messages, judged as it arrives
        self._thread = threading.Thread(target=self._read, daemon=True)
        self._thread.start()

    def _read(self):
        marker = ROOT_OK.encode('ascii')
        try:
            while chunk := self._pipe.read1(4096):
                self.verdict.feed(chunk)
                joined = self._kept + chunk
                if len(joined) > _STDERR_KEPT:
                    self.truncated = True
                self._kept = joined[-_STDERR_KEPT:]
                if not self._root and marker in self._kept:
                    self._root = True
        except (OSError, ValueError):
            pass
        finally:
            self.verdict.close()

    def text(self):
        self._thread.join(timeout=10)
        return self._kept.decode('utf-8', 'replace')

    def seen(self, marker):
        return self._root if marker == ROOT_OK else marker.encode('ascii') in self._kept


class _Checkpoints:
    """Reads tar's checkpoint lines from the phone in the background: how many bytes tar has read."""

    def __init__(self, proc):
        self._pipe, self.read, self.at = proc.stdout, 0, time.monotonic()
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        pattern = re.compile(re.escape(CP.encode('ascii')) + rb'(\d+)')
        try:
            for line in self._pipe:
                found = pattern.search(line)
                if found:
                    self.read, self.at = max(self.read, int(found.group(1)) * RECORD), time.monotonic()
        except (OSError, ValueError):
            pass


class _FromText:
    """Decodes the base64 text of the archive as it arrives; line ends, added or not, are dropped."""

    def __init__(self):
        self._rest = b''

    def feed(self, chunk):
        data = self._rest + chunk.translate(None, b'\r\n')
        cut = len(data) - len(data) % 4
        self._rest = data[cut:]
        try:
            return base64.b64decode(data[:cut], validate=True)
        except binascii.Error:
            raise ValueError('The copy arrived damaged over USB. Nothing was saved as a verified backup.') from None

    def close(self):
        if self._rest:
            raise ValueError('The copy stopped in the middle of the archive. Check the cable and that the phone '
                             'stays on. Nothing was saved as a verified backup.')


def read_archive(path, cancelled=lambda: False):
    """(entries, files, content bytes, top-level names) of a tar read from start to end."""
    entries = files = content = 0
    tops = set()
    try:
        with tarfile.open(path, 'r|') as archive:
            for member in archive:
                if cancelled():
                    raise JobCancelled()
                entries += 1
                parts = [p for p in member.name.split('/') if p not in ('', '.')]
                if parts:
                    tops.add(parts[0])
                if member.isreg():
                    files += 1
                    content += member.size
    except (tarfile.TarError, EOFError, OSError) as exc:
        raise ValueError(f'The archive cannot be read back on this PC: {exc}') from None
    return entries, files, content, sorted(tops)


class FullDataService:
    """Runs the full backup and restore. Every phone-facing call can be replaced in tests."""

    def __init__(self, data_root, adb_path=lambda: None, *, runner=subprocess.run, popen=subprocess.Popen,
                 reachable=None, sleep=time.sleep, clock=time.monotonic, text_stream=None):
        self._root = Path(data_root)
        # Whether the archive crosses ADB as base64 text (see BACKUP_CMD_TEXT): on Windows.
        self._text = IS_WINDOWS if text_stream is None else bool(text_stream)
        self._adb_path = adb_path
        self._runner, self._popen = runner, popen
        self._reachable = reachable or (lambda adb, serial: restart.AutoRestart(runner).listed(adb, serial) is True)
        self._sleep, self._clock = sleep, clock

    # --- support ------------------------------------------------------------------------------

    def support(self, device):
        """Whether the full backup can run on a device snapshot, and why not."""
        def answer(reason):
            return {'supported': reason is None, 'reason': reason, 'root': ROOT, 'excluded': list(EXCLUDED),
                    'copies': 'Everything in the data partition: apps, app data, settings and your files'}
        if not device:
            return answer('Connect a BraX3 with Ubuntu Touch to make a full backup.')
        if not device.get('supported'):
            return answer(device.get('unsupported_reason') or 'This phone is not supported.')
        try:
            profile = profile_for(device)
        except ValueError:
            return answer('The OS build of this phone is not recognised.')
        if profile.name != profiles.UBUNTU_TOUCH.name:
            return answer(IODEOS_REASON)
        adb = self._adb_path()
        if not adb:
            return answer('ADB was not found. Set it up on the Setup screen first.')
        if device.get('mode', 'normal') != 'normal':
            return answer('Start the phone normally to make a full backup.')
        if not self._reachable(adb, device['serial']):
            return answer(DEVELOPER_MODE)
        return answer(None)

    # --- phone --------------------------------------------------------------------------------

    def _start(self, adb, serial, command):
        try:
            return self._popen([adb, '-s', serial, 'shell', '-T', command], stdin=subprocess.PIPE,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=NO_WINDOW)
        except OSError as exc:
            raise ValueError(f'ADB could not be run: {exc}') from None

    @staticmethod
    def _stop(proc):
        for pipe in (proc.stdin, proc.stdout):
            try:
                if pipe:
                    pipe.close()
            except OSError:
                pass
        if proc.poll() is None:
            proc.kill()
        try:
            proc.wait(timeout=10)
        except (subprocess.SubprocessError, OSError):
            pass
        errors = getattr(proc, 'brax_errors', None)
        if errors is not None:
            errors.text()  # the reader ends with the process
        try:
            if proc.stderr:
                proc.stderr.close()
        except OSError:
            pass

    def _sizes(self, adb, serial):
        """(used bytes, free bytes) of the data partition, or (None, None)."""
        try:
            done = self._runner([adb, '-s', serial, 'shell', USED_CMD], capture_output=True, text=True,
                                timeout=ADB_TIMEOUT, creationflags=NO_WINDOW)
            used, avail = (int(v) for v in (done.stdout or '').split()[:2])
            return used, avail
        except (OSError, subprocess.SubprocessError, ValueError):
            return None, None

    def _build(self, adb, serial):
        """The Ubuntu Touch build the phone runs ('0.9.8-beta-20261207'), or None when it cannot be read."""
        try:
            done = self._runner([adb, '-s', serial, 'shell', BUILD_CMD], capture_output=True, text=True,
                                timeout=ADB_TIMEOUT, creationflags=NO_WINDOW)
        except (OSError, subprocess.SubprocessError):
            return None
        found = _BUILD.search(done.stdout or '')
        return found.group(1) if found else None

    def _check_root(self, adb, serial, passcode):
        """Raises NothingChanged unless sudo on the phone accepts the passcode."""
        proc = self._start(adb, serial, CHECK_CMD)
        errors = _Stderr(proc)
        try:
            try:
                proc.stdin.write(passcode.encode('utf-8') + b'\n')
                proc.stdin.close()
            except OSError:
                pass
            try:
                proc.wait(timeout=ADB_TIMEOUT)
            except subprocess.TimeoutExpired:
                raise NothingChanged('The phone did not answer in time. Check the cable and that its screen is '
                                     'unlocked.') from None
        finally:
            self._stop(proc)
        errors.text()
        if not errors.seen(ROOT_OK):
            raise NothingChanged(WRONG_PASSCODE)

    # --- backup -------------------------------------------------------------------------------

    def run(self, ctx, device, passcode):
        """The backup job: check, stream the archive, read it back, save."""
        support = self.support(device)
        if not support['supported']:
            raise ValueError(support['reason'])
        passcode = _passcode(passcode)
        profile = profile_for(device)
        serial, adb = device['serial'], self._adb_path()
        started = _now()

        ctx.step(STEPS[0])
        self._check_root(adb, serial, passcode)
        used, _ = self._sizes(adb, serial)
        build = self._build(adb, serial)
        parent = self._root / FOLDER
        parent.mkdir(parents=True, exist_ok=True)
        try:
            free = shutil.disk_usage(parent).free
        except OSError:
            free = None
        if free is not None and used is not None and free < used + SPACE_MARGIN:
            raise ValueError(f'Not enough free disk space for a full backup: {used / 2**30:.1f} GiB are needed in '
                             f'{parent}, {free / 2**30:.1f} GiB are free.')
        if ctx.cancelled:
            raise JobCancelled()
        out_dir = new_record_path(parent)
        out_dir.mkdir(mode=0o700)
        os.chmod(out_dir, 0o700)
        ctx.record_dir = out_dir
        try:
            ctx.log({'msg': f'{TITLE}: saving into {out_dir}' + (f' (about {used / 2**30:.1f} GiB used on the phone)'
                                                                if used else ''), 'level': 'info'})
            ctx.step(STEPS[1])
            size, digest, changed, skipped, skipped_count = self._pull(ctx, adb, serial, passcode,
                                                                       out_dir / ARCHIVE, used)

            ctx.step(STEPS[2])
            entries, files, content, tops = read_archive(out_dir / ARCHIVE, lambda: ctx.cancelled)
            if REQUIRED not in tops:
                raise ValueError(f'The archive holds no {REQUIRED} folder, so it is not a backup of this phone. '
                                 'Nothing was saved as a verified backup.')
            manifest = {'kind': 'full', 'serial': serial, 'fingerprint': device.get('fingerprint'),
                        'profile': profile.name, 'os_label': device.get('os_label') or None, 'build': build,
                        'root': ROOT,
                        'archive': ARCHIVE, 'bytes': size, 'sha256': digest, 'entries': entries, 'files': files,
                        'content_bytes': content, 'folders': tops, 'excluded': list(EXCLUDED),
                        'changed_while_read': changed, 'skipped_encrypted': skipped,
                        'skipped_encrypted_count': skipped_count, 'started': started, 'finished': _now()}
            payload = json.dumps(manifest, indent=2, sort_keys=True).encode('utf-8')
            _save_exclusive(out_dir / 'manifest.json', payload)
            _save_exclusive(out_dir / 'manifest.sha256', hashlib.sha256(payload).hexdigest().encode('ascii'))
        except BaseException as exc:
            try:
                (out_dir / ARCHIVE).unlink(missing_ok=True)  # an unverified archive is not kept
            except OSError:
                pass
            _mark_failed(out_dir, exc)
            raise
        _private(out_dir)
        ctx.log({'msg': f'{TITLE} saved: {files} files, {size / 2**30:.2f} GiB in {out_dir}', 'level': 'ok'})
        return {'record_id': out_dir.name, 'path': str(out_dir), 'files': files, 'bytes': size,
                'folders': tops, 'changed_while_read': changed, 'skipped_encrypted_count': skipped_count,
                'skipped_folders': _top_folders(skipped)}

    def _pull(self, ctx, adb, serial, passcode, target, expected):
        """Streams the phone's tar into target.

        Returns (bytes, sha256, whether files changed while read, paths skipped as encrypted without a key
        (at most SKIPPED_KEPT), how many were skipped).
        """
        proc = self._start(adb, serial, BACKUP_CMD_TEXT if self._text else BACKUP_CMD)
        errors = _Stderr(proc)
        digest, size, shown = hashlib.sha256(), 0, -1
        text = _FromText() if self._text else None
        try:
            try:
                proc.stdin.write(passcode.encode('utf-8') + b'\n')
                proc.stdin.close()
            except OSError:
                pass
            with open(target, 'xb') as out:
                while chunk := proc.stdout.read1(_CHUNK):
                    if ctx.cancelled:
                        raise JobCancelled()
                    if text:
                        chunk = text.feed(chunk)
                    out.write(chunk)
                    digest.update(chunk)
                    size += len(chunk)
                    if expected:
                        overall = min(99, int(100 * size / expected))
                        if overall > shown:
                            shown = overall
                            ctx.progress(overall, 100, log=False)
            proc.wait(timeout=ADB_TIMEOUT)
        except subprocess.TimeoutExpired:
            raise ValueError('The phone did not finish the archive in time.') from None
        finally:
            self._stop(proc)
        said = errors.text()
        if not errors.seen(ROOT_OK):
            raise ValueError(WRONG_PASSCODE if not size else 'The copy stopped before the phone answered as root.')
        status = re.search(re.escape(TAR_DONE) + r'(\d+)', said)
        if text and status:
            text.close()
        if not status:
            raise ValueError('The copy stopped before the phone had packed everything. Check the cable and that the '
                             'phone stays on. Nothing was saved as a verified backup.')
        code = int(status.group(1))
        # GNU tar: 0 = all read, 1 = some files changed while they were read (a running phone), 2 = failed.
        skipped = []
        verdict = errors.verdict
        if code == 2 and size and verdict.encrypted_only():
            skipped = verdict.skipped
            code = 1 if verdict.changed else 0
            ctx.log({'msg': f'{TITLE}: {verdict.count} encrypted item(s) were left out: the phone has not loaded '
                            f'their key, so nothing can read them. In: {", ".join(_top_folders(skipped))}',
                     'level': 'warn'})
        if code not in (0, 1) or not size:
            detail = _tail(said)
            raise ValueError('The phone could not pack its data' + (f': {detail}' if detail else '') +
                             '. Check the cable and that the phone stays on. Nothing was saved as a verified backup.')
        if code == 1:
            ctx.log({'msg': f'{TITLE}: some files changed while they were read (the phone was running): '
                            f'{_tail(said) or "no detail"}', 'level': 'warn'})
        ctx.progress(100, 100, log=False)
        return size, digest.hexdigest(), code == 1, skipped, (verdict.count if skipped else 0)

    # --- restore ------------------------------------------------------------------------------

    def _record(self, record_id):
        """(folder, manifest) of a verified full backup. Raises ValueError otherwise."""
        if not isinstance(record_id, str) or not re.fullmatch(r'[A-Za-z0-9T_-]{8,64}', record_id):
            raise ValueError('Choose a full backup first.')
        folder = self._root / FOLDER / record_id
        try:
            payload = (folder / 'manifest.json').read_bytes()
            expected = (folder / 'manifest.sha256').read_text(encoding='ascii').strip()
            manifest = json.loads(payload)
        except (OSError, ValueError):
            raise ValueError('This full backup cannot be read.') from None
        if (hashlib.sha256(payload).hexdigest() != expected or not isinstance(manifest, dict)
                or manifest.get('archive') != ARCHIVE or not isinstance(manifest.get('bytes'), int)
                or not isinstance(manifest.get('sha256'), str)):
            raise ValueError('This full backup does not match its checksum. It is not restored.')
        return folder, manifest

    def restore_plan(self, device, record_id):
        """What restoring a full backup onto the selected phone would do; nothing touches the phone."""
        _, manifest = self._record(record_id)
        support = self.support(device)
        reason = None if support['supported'] else support['reason']
        if reason is None and device.get('serial') != manifest.get('serial'):
            reason = (f'This full backup was made on {manifest.get("serial")}. It holds that phone\'s system '
                      'settings, so it is restored only to that phone.')
        build = (device or {}).get('fingerprint'), (device or {}).get('os_label') or None
        if reason is None and build != (manifest.get('fingerprint'), manifest.get('os_label')):
            reason = ('The phone runs another Ubuntu Touch build than this backup was made on. Restore the device '
                      'image made with it first (or install that version), then restore everything.')
        return {'record_id': record_id, 'bytes': manifest['bytes'], 'files': manifest.get('files'),
                'os_label': manifest.get('os_label'), 'build': manifest.get('build'),
                'from_serial': manifest.get('serial'),
                'same_phone': bool(device) and device.get('serial') == manifest.get('serial'),
                'blocked': reason is not None, 'reason': reason, 'confirm_word': RESTORE_WORD,
                'rules': ('Apps, app data, settings and files of the backup replace those on the phone, then the '
                          'phone restarts. Afterwards its passcode is the one it had when the backup was made.')}

    def restore(self, ctx, device, record_id, passcode, typed):
        """The restore job: check the archive, check root, write it back over /userdata, restart."""
        try:
            plan = self.restore_plan(device, record_id)
        except ValueError as exc:
            raise NothingChanged(str(exc)) from None
        if plan['blocked']:
            raise NothingChanged(plan['reason'])
        if typed != RESTORE_WORD:
            raise NothingChanged(f'Type {RESTORE_WORD} to confirm.')
        passcode = _passcode(passcode)
        folder, manifest = self._record(record_id)
        serial, adb, archive = device['serial'], self._adb_path(), folder / ARCHIVE

        ctx.step(RESTORE_STEPS[0])
        digest, done, shown = hashlib.sha256(), 0, -1
        try:
            with open(archive, 'rb') as f:
                while chunk := f.read(_CHUNK):
                    if ctx.cancelled:
                        raise _cancelled_before_write()
                    digest.update(chunk)
                    done += len(chunk)
                    overall = int(100 * done / max(1, manifest['bytes']))
                    if overall // 5 > shown // 5:
                        shown = overall
                        ctx.progress(min(100, overall), 100, log=False)
        except OSError:
            raise NothingChanged('The archive of this backup cannot be read. Nothing was written to the phone.') from None
        if done != manifest['bytes'] or digest.hexdigest() != manifest['sha256']:
            raise NothingChanged('The archive does not match the checksum of its backup. Nothing was written to '
                                 'the phone.')

        ctx.step(RESTORE_STEPS[1])
        running = self._build(adb, serial)
        if manifest.get('build') and running != manifest['build']:
            raise NothingChanged(f'The phone runs Ubuntu Touch {running or "(build not read)"}, the backup was made on '
                                 f'{manifest["build"]}. Restore the device image made with it first (or install that '
                                 'version), then restore everything.')
        self._check_root(adb, serial, passcode)
        used, avail = self._sizes(adb, serial)
        content = manifest.get('content_bytes') or manifest['bytes']
        if used is not None and used + avail < content + SPACE_MARGIN:
            raise NothingChanged(f'The phone has too little storage for this backup ({content / 2**30:.1f} GiB).')
        if ctx.cancelled:
            raise _cancelled_before_write()

        ctx.step(RESTORE_STEPS[2])
        ctx.log({'msg': f'{RESTORE_TITLE}: writing {manifest["bytes"] / 2**30:.2f} GiB back to {ROOT} on {serial}',
                 'level': 'info'})
        self._push(ctx, adb, serial, passcode, archive, manifest['bytes'])

        ctx.step(RESTORE_STEPS[3])
        back = self._wait_restart(ctx, adb, serial)
        ctx.log({'msg': f'{RESTORE_TITLE}: everything was written back'
                        + ('' if back else '; the phone has not come back over USB yet'), 'level': 'ok'})
        return {'record_id': record_id, 'bytes': manifest['bytes'], 'files': manifest.get('files'), 'back': back,
                'note': ('The phone restarts with the apps, settings and files of the backup. Unlock it with the '
                         'passcode it had when the backup was made.')}

    def _push(self, ctx, adb, serial, passcode, archive, total):
        proc = self._start(adb, serial, RESTORE_CMD_TEXT if self._text else RESTORE_CMD)
        errors, taken = _Stderr(proc), _Checkpoints(proc)
        sent, shown, broken, stalled, code = 0, -1, False, False, None

        def show():
            nonlocal shown
            overall = min(99, int(100 * min(sent, taken.read) / max(1, total)))
            if overall > shown:
                shown = overall
                ctx.progress(overall, 100, log=False)

        def idle():  # seconds since tar last reported progress
            return time.monotonic() - taken.at

        try:
            try:
                proc.stdin.write(passcode.encode('utf-8') + b'\n')
                proc.stdin.flush()
                with open(archive, 'rb') as f:
                    while not stalled and (chunk := f.read(_TEXT_CHUNK if self._text else _CHUNK)):
                        if ctx.cancelled:
                            raise JobCancelled() if sent else _cancelled_before_write()
                        proc.stdin.write(base64.b64encode(chunk) + b'\n' if self._text else chunk)
                        proc.stdin.flush()
                        sent += len(chunk)
                        # Never far ahead of tar: the phone's adbd keeps what tar has not read in memory.
                        while sent - taken.read > WINDOW and proc.poll() is None:
                            if ctx.cancelled:
                                raise JobCancelled()
                            if idle() > STALL:
                                stalled = True
                                break
                            show()
                            time.sleep(0.05)
                        show()
                proc.stdin.close()
            except OSError:
                broken = True  # the phone closed the stream: its answer below says why
            # tar still has to read what was sent last, then the phone syncs: wait while it reports progress.
            while not stalled and code is None:
                try:
                    code = proc.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    show()
                    stalled = idle() > max(STALL, 600)
        finally:
            self._stop(proc)
        said = errors.text()
        if not errors.seen(ROOT_OK):
            raise NothingChanged(WRONG_PASSCODE)
        status = re.search(re.escape(TAR_DONE) + r'(\d+)', said)
        if stalled:
            raise ValueError(f'The phone stopped taking the backup after {taken.read / 2**30:.2f} GiB. Part of it is '
                             'written: restart the phone, then run the restore again, or reinstall the OS and then '
                             'restore.')
        if broken or code is None or not status or status.group(1) != '0':  # code None: adb never ended
            detail = _tail(said)
            raise ValueError('The phone did not take the whole backup' + (f': {detail}' if detail else '') +
                             '. Part of it may be written: run the restore again, or reinstall the OS and then '
                             'restore.')
        ctx.progress(100, 100, log=False)

    def _wait_restart(self, ctx, adb, serial):
        """True once the phone has left USB and is reachable again; False when it has not come back in time."""
        deadline = self._clock() + RESTART_LEAVE
        while self._reachable(adb, serial) and self._clock() < deadline:
            self._sleep(2)
        deadline = self._clock() + RESTART_BACK
        while self._clock() < deadline:
            if self._reachable(adb, serial):
                return True
            self._sleep(3)
        return False


def job_kinds(service, monitor):
    """records.full {passcode} (read-only) and records.full_restore {record, passcode, typed}."""
    def full(ctx, params):
        return service.run(ctx, selected_device(monitor), params.get('passcode'))

    def full_restore(ctx, params):
        return service.restore(ctx, selected_device(monitor), params.get('record'), params.get('passcode'),
                               params.get('typed'))

    # The restore rewrites the phone's data partition: it holds the recovery lock while it runs.
    return {'records.full': (full, False), 'records.full_restore': (full_restore, True)}
