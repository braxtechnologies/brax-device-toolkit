"""Support bundle (Logs & Support): the phone's logs and the toolkit session, saved as one zip.

Read-only on the phone: every item is the output of read commands over ADB (`getprop`, `logcat -d`,
`dmesg`, `dumpsys dropbox --print`, `adb bugreport`). Nothing is written or changed on the phone, it
does not restart, and nothing is uploaded: the bundle is a file the user chooses to send.

Three stages:
  collect  a job that stages one file per item in support/collecting. An item the phone refuses (the
           kernel log on a release build, for example) is listed as not available with the reason.
  review   the user sees every item with its size and the personal data inside, and unticks any.
  save     the ticked items are written to support/<date>_<serial>.zip with bundle.json; the staged
           files are deleted. With masking on, the serial number and IMEIs are replaced by stars
           except their last 4 characters, in every file including those inside the bugreport.

What can be collected depends on the phone's state: everything in normal mode with ADB, otherwise
only what the toolkit itself knows (the detected device and its own session).
"""
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import zipfile
from datetime import datetime
from pathlib import Path

from brax_snwriter import __version__, profiles
from brax_snwriter.app.jobs import JobCancelled
from brax_snwriter.app.services import restart
from brax_snwriter.app.services.dump import _now
from brax_snwriter.platform_support import IS_WINDOWS, NO_WINDOW

TITLE = 'Support bundle'
FOLDER = 'support'
STAGING = 'collecting'
# Where a saved bundle is reported, by the OS of the phone (os_family of the device snapshot).
SUPPORT_URLS = {
    'iodeos': 'https://community.braxtech.net/tags/c/brax3/iodeos/6/bug/11',
    'ubuntu-touch': 'https://community.braxtech.net/c/brax3/ub-touch/7',
}
SUPPORT_URL = 'https://community.braxtech.net/'  # when the OS of the phone is not known


def support_url(os_family):
    return SUPPORT_URLS.get(os_family, SUPPORT_URL)
SHELL_TIMEOUT = 90          # seconds for one read command on the phone
BUGREPORT_TIMEOUT = 900     # the phone decides how long a bugreport takes
POLL = 0.3
KEEP = 4                    # characters of an identifier left readable when masked
_IMEI = re.compile(rb'(?<![0-9])[0-9]{15}(?![0-9])')
NEEDS_NORMAL = 'Read only while the phone runs normally with USB debugging (iodéOS) or Developer mode (Ubuntu Touch) on.'


class Item:
    """One thing in the bundle: what it is, the personal data inside and the commands that read it."""

    def __init__(self, id, name, what, level, personal, file, commands=()):
        self.id, self.name, self.what, self.level, self.personal = id, name, what, level, personal
        self.file, self.commands = file, tuple(commands)

    def public(self, **extra):
        return {'id': self.id, 'name': self.name, 'what': self.what, 'level': self.level,
                'personal': self.personal, **extra}


INFO, SESSION, BUGREPORT = 'info', 'session', 'bugreport'
_SESSION = Item(SESSION, 'Toolkit session', 'What the toolkit did since it was started, with ports and errors',
                'Low', 'Serial number, your PC user name in paths', 'toolkit-session.txt')
_BUGREPORT = Item(BUGREPORT, 'Bugreport', 'A full system snapshot made by Android, with the kernel log',
                  'High', 'Installed apps, accounts, recent notifications', 'bugreport.zip')

ANDROID_ITEMS = (
    Item(INFO, 'Device info', 'Model, build, bootloader state, storage and battery', 'Low',
         'Serial number', 'device-info.txt',
         (('Properties', 'getprop'), ('Storage', 'df -h'), ('Battery', 'dumpsys battery'))),
    _SESSION,
    Item('kernel', 'Kernel log', 'Hardware and driver messages since the last start', 'Low', 'MAC addresses',
         'kernel.txt', (('Kernel log', 'dmesg'),)),
    Item('crash', 'Last crash log', 'Why the phone last restarted, and recent crashes', 'Low', 'App names',
         'crash.txt',
         (('Start reasons', 'getprop ro.boot.bootreason; getprop sys.boot.reason; '
                            'getprop persist.sys.boot.reason.history'),
          ('Crash buffer', 'logcat -d -b crash -v threadtime'),
          ('Kernel log of the previous start', 'dumpsys dropbox --print SYSTEM_LAST_KMSG'),
          ('System crashes', 'dumpsys dropbox --print system_server_crash'),
          ('Native crashes', 'dumpsys dropbox --print SYSTEM_TOMBSTONE'))),
    Item('logcat', 'logcat', 'System and app messages from the last hours', 'Medium',
         'App names, Wi-Fi network names, account names', 'logcat.txt',
         (('logcat', 'logcat -d -b main,system,events -v threadtime'),)),
    _BUGREPORT,
)
UBUNTU_ITEMS = (
    Item(INFO, 'Device info', 'Model, build, update channel and storage', 'Low', 'Serial number',
         'device-info.txt',
         (('OS release', 'cat /etc/os-release'), ('Update channel', 'cat /etc/system-image/channel.ini'),
          ('Kernel', 'uname -a'), ('Properties', 'getprop'), ('Storage', 'df -h'))),
    _SESSION,
    Item('kernel', 'Kernel log', 'Hardware and driver messages since the last start', 'Low', 'MAC addresses',
         'kernel.txt', (('Kernel log', 'dmesg'),)),
    Item('crash', 'Last crash log', 'Crash reports and the end of the previous start', 'Low', 'App names',
         'crash.txt', (('Crash reports', 'ls -l /var/crash'),
                       ('Journal of the previous start', 'journalctl -b -1 -n 3000 --no-pager'))),
    Item('journal', 'System journal', 'System and app messages since the last start', 'Medium',
         'App names, Wi-Fi network names, account names', 'journal.txt',
         (('Journal', 'journalctl -b -n 20000 --no-pager'),)),
)
# Without a phone that answers over ADB: what the toolkit itself knows.
BASIC_ITEMS = (
    Item(INFO, 'Device info', 'What the toolkit detected on USB: mode, port and chip', 'Low',
         'Serial number, if the phone reports one', 'device-info.txt'),
    _SESSION,
)


def mask_identifiers(data, identifiers):
    """data (bytes) with each identifier, and every 15-digit IMEI, starred except its last 4 characters.

    A replacement has the length of what it replaces, so binary files stay well-formed.
    """
    for value in identifiers:
        raw = str(value).encode('utf-8')
        if len(raw) > KEEP:
            data = data.replace(raw, b'*' * (len(raw) - KEEP) + raw[-KEEP:])

    def imei(match):
        digits = match.group()
        return b'*' * (len(digits) - KEEP) + digits[-KEEP:] if _luhn(digits) else digits

    return _IMEI.sub(imei, data)


def _luhn(digits):
    total = 0
    for index, char in enumerate(reversed(digits)):
        n = char - 48
        if index % 2:
            n = n * 2 - 9 if n > 4 else n * 2
        total += n
    return total % 10 == 0


def _mask_zip(path, identifiers):
    """The bytes of the zip at path with every member masked."""
    out = io.BytesIO()
    with zipfile.ZipFile(path) as source, zipfile.ZipFile(out, 'w', zipfile.ZIP_DEFLATED) as target:
        for info in source.infolist():
            target.writestr(info, mask_identifiers(source.read(info), identifiers),
                            compress_type=zipfile.ZIP_DEFLATED)
    return out.getvalue()


class SupportService:
    """Collects, reviews and saves the support bundle. Every phone-facing call can be replaced in tests."""

    simulated = False

    def __init__(self, data_root, adb_path=lambda: None, *, session=lambda: [], identifiers=lambda serial: [],
                 runner=subprocess.run, popen=subprocess.Popen, reachable=None, poll=POLL):
        self._root = Path(data_root)
        self._adb_path = adb_path
        self._session = session          # () -> the activity entries of this run of the app
        self._identifiers = identifiers  # serial -> other identifiers of that phone to mask (its IMEIs)
        self._runner = runner
        self._popen = popen
        self._reachable = reachable or (lambda adb, serial: restart.AutoRestart(runner).listed(adb, serial) is True)
        self._poll = poll
        self._pending = None
        shutil.rmtree(self._staging, ignore_errors=True)  # never saved, so never kept across runs

    @property
    def _staging(self):
        return self._root / FOLDER / STAGING

    # --- what can be collected ----------------------------------------------------------------

    def _items(self, device):
        """(items, reason the phone's own logs are left out or None, adb path or None)."""
        if not device:
            return BASIC_ITEMS, 'No phone is connected: only what the toolkit itself knows is collected.', None
        adb = self._adb_path()
        mode, serial = device.get('mode', 'normal'), device.get('serial')
        if mode != 'normal' or not serial:
            return BASIC_ITEMS, 'The phone is not running normally: only what the toolkit itself knows is collected.', None
        if not adb:
            return BASIC_ITEMS, 'ADB was not found, so the phone\'s logs cannot be read. Set it up in Settings.', None
        if not self._reachable(adb, serial):
            return BASIC_ITEMS, ('The phone does not answer over USB: turn on USB debugging (iodéOS) or Developer '
                                 'mode (Ubuntu Touch) and unlock its screen to include its logs.'), None
        try:
            ubuntu = profiles.by_fingerprint(device.get('fingerprint')).name == profiles.UBUNTU_TOUCH.name
        except ValueError:
            ubuntu = False  # an unlisted Android build still answers the Android commands
        return (UBUNTU_ITEMS if ubuntu else ANDROID_ITEMS), None, adb

    def plan(self, device):
        """What a collection would gather for a device snapshot (or None), and why the rest is left out."""
        items, reason, _ = self._items(device)
        return {'items': [item.public() for item in items], 'limited': reason,
                'folder': str(self._root / FOLDER)}

    def pending(self):
        """The collection waiting for review, or None."""
        return dict(self._pending['public']) if self._pending else None

    # --- collect ------------------------------------------------------------------------------

    def collect(self, ctx, device, devices=(), bugreport=True):
        """The collect job: stages every item and returns the review list."""
        self.discard()
        items, reason, adb = self._items(device)
        if not bugreport:
            items = tuple(item for item in items if item.id != BUGREPORT)
        serial = (device or {}).get('serial')
        staging = self._staging
        staging.mkdir(parents=True, mode=0o700)
        if reason:
            ctx.log({'msg': f'{TITLE}: {reason}', 'level': 'warn'})
        collected = []
        try:
            for index, item in enumerate(items):
                if ctx.cancelled:
                    raise JobCancelled()
                ctx.step(item.name)
                ctx.progress(index, len(items), log=False)
                target = staging / item.file
                try:
                    if item.id == SESSION:
                        target.write_bytes(self._session_text())
                    elif item.id == BUGREPORT:
                        self._bugreport(ctx, adb, serial, target)
                    else:
                        header = self._detected(device, devices) if item.id == INFO else b''
                        target.write_bytes(header + (self._sections(ctx, adb, serial, item) if adb else b''))
                    collected.append(item.public(available=True, reason=None, size=target.stat().st_size))
                except ValueError as exc:
                    target.unlink(missing_ok=True)
                    ctx.log({'msg': f'{TITLE}: {item.name} left out: {exc}', 'level': 'warn'})
                    collected.append(item.public(available=False, reason=str(exc), size=0))
            ctx.progress(len(items), len(items), log=False)
        except BaseException:
            shutil.rmtree(staging, ignore_errors=True)
            raise
        public = {'items': collected, 'serial': serial, 'limited': reason, 'collected': _now(),
                  'staging': f'{FOLDER}/{STAGING}', 'simulated': self.simulated}
        # Every connected phone is named in the device info, so each of their serials is masked.
        serials = [serial, *(d.get('serial') for d in devices or [] if isinstance(d, dict))]
        self._pending = {'public': public, 'device': device, 'files': {item.id: item.file for item in items},
                         'serials': list(dict.fromkeys(v for v in serials if v))}
        ready = sum(1 for item in collected if item['available'])
        ctx.log({'msg': f'{TITLE}: {ready} of {len(collected)} items collected; nothing is saved until you review it',
                 'level': 'ok'})
        return public

    def _detected(self, device, devices):
        seen = {'toolkit': __version__, 'collected': _now(), 'selected': device, 'connected': list(devices or [])}
        return b'===== Detected by the toolkit =====\n' + json.dumps(seen, indent=2, default=str).encode('utf-8') + b'\n\n'

    def _session_text(self):
        lines = [f'Brax Device Toolkit {__version__} · session collected {_now()}', '']
        lines += [f'{e.get("ts", "")}  {str(e.get("level", "info")).upper():5}  {e.get("msg", "")}' for e in self._session()]
        return '\n'.join(lines).encode('utf-8', 'replace') + b'\n'

    def _sections(self, ctx, adb, serial, item):
        """The output of the item's commands, one titled section each. ValueError when none could be read."""
        parts, read, refusal = [], False, ''
        for title, command in item.commands:
            if ctx.cancelled:
                raise JobCancelled()
            try:
                done = self._runner([adb, '-s', serial, 'shell', command], capture_output=True,
                                    timeout=SHELL_TIMEOUT, creationflags=NO_WINDOW)
            except subprocess.TimeoutExpired:
                raise ValueError('The phone did not answer in time. Check the cable and that its screen is '
                                 'unlocked.') from None
            except (OSError, subprocess.SubprocessError) as exc:
                raise ValueError(f'ADB could not be run: {exc}') from None
            out, err = done.stdout or b'', done.stderr or b''
            if done.returncode == 0 and out.strip():
                read = True
            elif not refusal:
                refusal = (out + err).decode('utf-8', 'replace').strip().splitlines()[-1:] or ['no output']
                refusal = refusal[0]
            body = out if done.returncode == 0 else out + err + f'\n[exit code {done.returncode}]\n'.encode()
            parts.append(f'===== {title}: {command} =====\n'.encode('utf-8') + body.rstrip(b'\n') + b'\n\n')
        if not read:
            raise ValueError(f'The phone does not allow reading it over USB ({refusal}).')
        return b''.join(parts)

    def _bugreport(self, ctx, adb, serial, target):
        try:
            proc = self._popen([adb, '-s', serial, 'bugreport', str(target)], stdin=subprocess.DEVNULL,
                               stdout=subprocess.PIPE, stderr=subprocess.STDOUT, creationflags=NO_WINDOW)
        except OSError as exc:
            raise ValueError(f'ADB could not be run: {exc}') from None
        waited, output = 0.0, b''
        try:
            while True:
                try:
                    output, _ = proc.communicate(timeout=self._poll)
                    break
                except subprocess.TimeoutExpired:
                    waited += self._poll
                if ctx.cancelled:
                    raise JobCancelled()
                if waited > BUGREPORT_TIMEOUT:
                    raise ValueError('The phone did not finish its bugreport in 15 minutes.')
        finally:
            if proc.poll() is None:
                proc.kill()
                try:
                    proc.communicate(timeout=10)
                except (subprocess.SubprocessError, OSError):
                    pass
        if proc.returncode != 0 or not target.is_file() or not zipfile.is_zipfile(target):
            detail = (output or b'').decode('utf-8', 'replace').strip().splitlines()
            raise ValueError('The phone did not produce a bugreport' + (f' ({detail[-1].strip()[:200]})' if detail else '') + '.')

    # --- review -------------------------------------------------------------------------------

    def discard(self):
        """Forgets the collection waiting for review and deletes its files."""
        self._pending = None
        shutil.rmtree(self._staging, ignore_errors=True)

    def save(self, include, mask=True):
        """Writes the chosen items to a zip in support/ and deletes the staged files."""
        pending = self._pending
        if pending is None:
            raise ValueError('There is no collected bundle to save. Collect one first.')
        available = {item['id']: item for item in pending['public']['items'] if item['available']}
        if not isinstance(include, (list, tuple)) or not include or any(i not in available for i in include):
            raise ValueError('Choose at least one of the collected items.')
        chosen = [item for item in pending['public']['items'] if item['id'] in include]
        serial = pending['public']['serial']
        identifiers = []
        if mask:
            for known in pending['serials']:
                identifiers += [v for v in [known, *self._identifiers(known)] if v and v not in identifiers]

        def masked(text):
            return mask_identifiers(str(text).encode('utf-8'), identifiers).decode('utf-8') if text else text

        device = pending['device'] or {}
        entries, files = [], []
        for item in chosen:
            name = pending['files'][item['id']]
            path = self._staging / name
            if not path.is_file():
                raise ValueError(f'The collected {item["name"]} is no longer on this PC. Collect the bundle again.')
            if not mask:
                data = path.read_bytes()
            elif name.endswith('.zip'):
                data = _mask_zip(path, identifiers)
            else:
                data = mask_identifiers(path.read_bytes(), identifiers)
            files.append((name, data))
            entries.append({'id': item['id'], 'name': item['name'], 'file': name, 'size': len(data),
                            'sha256': hashlib.sha256(data).hexdigest()})
        manifest = {
            'toolkit': __version__, 'created': _now(), 'collected': pending['public']['collected'],
            'identifiers_masked': bool(mask), 'simulated': self.simulated, 'serial': masked(serial),
            'device': {key: device.get(key) for key in ('model', 'os_label', 'fingerprint', 'mode', 'mode_detail')},
            'items': entries,
            'left_out': [i['id'] for i in pending['public']['items'] if i['available'] and i['id'] not in include],
            'not_available': [{'id': i['id'], 'reason': i['reason']} for i in pending['public']['items']
                              if not i['available']],
        }
        folder = self._root / FOLDER
        folder.mkdir(parents=True, exist_ok=True)
        label = re.sub(r'[^A-Za-z0-9_-]', '', (serial[-KEEP:] if mask else serial) if serial else '') or 'no-phone'
        stem = f'{datetime.now().strftime("%Y-%m-%d_%H%M")}_{label}' + ('_simulated' if self.simulated else '')
        target = next(p for p in (folder / (stem + suffix + '.zip') for suffix in ['', *(f'_{n}' for n in range(2, 1000))])
                      if not p.exists())
        part = target.with_name(target.name + '.part')
        try:
            with zipfile.ZipFile(part, 'w', zipfile.ZIP_DEFLATED) as bundle:
                bundle.writestr('bundle.json', json.dumps(manifest, indent=2, ensure_ascii=False))
                for name, data in files:
                    # A bugreport is a zip already.
                    bundle.writestr(name, data, zipfile.ZIP_STORED if name.endswith('.zip') else zipfile.ZIP_DEFLATED)
            if not IS_WINDOWS:
                os.chmod(part, 0o600)
            os.replace(part, target)
        except OSError as exc:
            part.unlink(missing_ok=True)
            raise ValueError(f'The bundle could not be saved in {folder}: {exc.strerror or exc}') from None
        digest = hashlib.sha256(target.read_bytes()).hexdigest()
        self.discard()
        return {'path': str(target), 'name': target.name, 'size': target.stat().st_size, 'sha256': digest,
                'items': len(entries), 'of': len(pending['public']['items']), 'masked': bool(mask),
                'os': device.get('os_family') if device.get('os_family') in SUPPORT_URLS else None}


def job_kinds(service, monitor):
    """Registry entry for support.collect (read-only, so no recovery lock). Params: {'bugreport': bool}."""
    from brax_snwriter.app.services.selection import selected_device

    def collect(ctx, params):
        return service.collect(ctx, selected_device(monitor), list(monitor.devices()) if monitor else [],
                               bugreport=params.get('bugreport', True) is not False)

    return {'support.collect': (collect, False)}
