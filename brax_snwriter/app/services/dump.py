"""Factory partitions backup and device image backup: read-only SP Flash Tool readbacks.

The factory partitions backup saves the 7 factory partitions into dumps/<record>. The device image
backup (level 2) saves every partition except user data (spflash_dump.image_partitions) into
images/<record>; it runs the same way and only takes longer. What follows holds for both.

The vendor SP Flash Tool reads the factory partitions (spflash_dump.FACTORY_PARTITIONS) while the
phone is in download mode. The tool waits for the phone; this job restarts it there with
`adb reboot`. Firmware without ADB in its profile (Ubuntu Touch) is restarted through its session
when developer mode makes it reachable over ADB and its screen is unlocked (services/restart);
otherwise, or when that restart is not confirmed, the user is asked to restart it by hand. The config holds
only reads and a final reboot, and the engine refuses anything else, so nothing is ever written to
the phone. The job is registered as read-only, so it leaves no recovery lock.

The record folder holds the partition images, the tool's own output (spflash.log, never the
activity log), the generated config, manifest.json and manifest.sha256. A dump that failed or was
cancelled has no manifest (so it is never listed as a backup) and holds FAILED.txt with the reason.

SP Flash reads whichever MediaTek phone enters download mode first, so the dump must be tied to the
selected phone: a phone restarted by hand must be the only one connected, and on a phone with ADB
the Bluetooth MAC read over ADB before the restart must match the one decoded from nvdata.
"""
import json
import hashlib
import os
import re
import shutil
import subprocess
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

from brax_snwriter import adb_identity, nv_macs, profiles, spflash_dump
from brax_snwriter.app.jobs import JobCancelled
from brax_snwriter.app.paths import new_record_path
from brax_snwriter.app.services import restart
from brax_snwriter.app.services.meta import monitor_paused, profile_for
from brax_snwriter.app.services.records import mask_mac
from brax_snwriter.app.services.selection import selected_device
from brax_snwriter.platform_support import IS_WINDOWS, NO_WINDOW
from brax_snwriter.serial_record import _save_exclusive

TITLE = 'Factory partitions backup'
IMAGE_TITLE = 'Device image backup'
READ_TIMEOUT = 600          # seconds SP Flash Tool may take for the factory partitions (about 230 MiB)
IMAGE_READ_TIMEOUT = 5400   # and for a device image (about 10.6 GiB)
SPACE_MARGIN = 64 * 1024 * 1024   # free disk space required on top of the size of the images


class Mode:
    """What one kind of readback saves: its title, record folder, partitions and time limit."""

    def __init__(self, name, title, folder, sizes_key, what, timeout):
        self.name, self.title, self.folder, self.sizes_key = name, title, folder, sizes_key
        self.what, self.timeout = what, timeout


FACTORY = Mode('factory', TITLE, 'dumps', 'partitions', 'the factory partitions', READ_TIMEOUT)
IMAGE = Mode('image', IMAGE_TITLE, 'images', 'image_partitions', 'the device image', IMAGE_READ_TIMEOUT)
DUMP_STEPS = ('Prepare SP Flash Tool', 'Restart to download mode', 'Read partitions', 'Verify & save',
              'Back to normal')
REBOOT_DELAY = 10       # seconds after the tool starts before `adb reboot` (ready after ~6 s; slower PCs)
CONNECT_TIMEOUT = 180   # seconds SP Flash Tool waits for the phone in download mode (the prompts count down)
BOOT_TIMEOUT = 180      # seconds to wait for the phone to finish starting again
BOOT_POLL = 3
ADB_TIMEOUT = 15
POWER_HINT = 'If the phone does not restart by itself, hold Power for 10–15 s.'
MANUAL_RESTART = 'Restart the phone now: hold Power until it turns off, then it starts again.'
TOOL_MISSING = 'SP Flash Tool not found — set its folder in Settings.'
ONLY_THIS_PHONE = ('Unplug every other phone before this backup: SP Flash reads the first phone that enters '
                   'download mode.')
BT_MISMATCH = ('The dump does not match the selected phone (Bluetooth MAC differs). Nothing was saved as a '
               'verified backup.')
FAILED_NAME = 'FAILED.txt'
# identity_check in the manifest and the result: how the dump was tied to the selected phone.
#   bt_mac_matched: the Bluetooth MAC read over ADB before the restart matches the one in nvdata.
#   unavailable: one of the two MACs could not be read (a warning is logged).
#   single_phone: a phone restarted by hand, which is refused unless it is the only one connected.
CHECK_MATCHED, CHECK_UNAVAILABLE, CHECK_SINGLE = 'bt_mac_matched', 'unavailable', 'single_phone'

# Rescue: a phone that does not start. Its OS is not known and it has no ADB, so it is restarted by hand
# and told apart only by being the one phone connected; its factory MACs then say which phone it is.
RESCUE_TITLE = 'Rescue: read the phone'
RESCUE_PROFILE = profiles.FirmwareProfile(name='unknown', label='a phone that does not start', fingerprint='',
                                          meta_interface=0, adb=False, operations=frozenset())
RESCUE = Mode('rescue', RESCUE_TITLE, 'dumps', 'partitions', 'the factory partitions', READ_TIMEOUT)
RESCUE_STEPS = ('Prepare SP Flash Tool', 'Restart to download mode', 'Read partitions', 'Verify & save')
RESCUE_ONE_PHONE = ('Unplug every other phone first: SP Flash Tool reads the first phone that enters download '
                    'mode, and a phone that does not start cannot be told apart from another one.')


RESCUE_PREFIX = 'RESCUE-'


def rescue_serial(bt_mac, record_name):
    """The name a phone without a known serial is saved under: from its Bluetooth MAC, else from the record."""
    tail = re.sub(r'[^0-9A-Fa-f]', '', bt_mac or '').upper() or re.sub(r'[^0-9A-Za-z]', '', record_name)[-12:].upper()
    return RESCUE_PREFIX + tail


def _now():
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


def _private(folder):
    """Owner-only modes in a record folder (POSIX): 0700 folders, 0600 files, the tool's own included."""
    if IS_WINDOWS:
        return
    for path in [folder, *Path(folder).rglob('*')]:
        if path.is_symlink():
            continue
        try:
            os.chmod(path, 0o700 if path.is_dir() else 0o600)
        except OSError:
            pass


def _mark_failed(folder, exc):
    """FAILED.txt (0600) in a record folder that holds no verified backup, with the reason."""
    reason = 'The backup was cancelled.' if isinstance(exc, JobCancelled) else (str(exc) or type(exc).__name__)
    try:
        _save_exclusive(Path(folder) / FAILED_NAME,
                        f'This folder is not a verified backup.\n{_now()}: {reason}\n'.encode('utf-8'))
    except OSError:
        pass
    _private(folder)


def _with_hint(message):
    message = str(message).rstrip()
    if POWER_HINT in message:
        return message
    return f'{message.rstrip(".")}. {POWER_HINT}'


class DumpService:
    """Runs the factory partitions backup. Every phone-facing call can be replaced in tests."""

    def __init__(self, data_root, adb_path=lambda: None, spflash_path=lambda: None, *, runner=subprocess.run,
                 reboot_delay=REBOOT_DELAY, boot_timeout=BOOT_TIMEOUT, boot_poll=BOOT_POLL, restarter=None):
        self._root = Path(data_root)
        self._adb_path = adb_path
        self._spflash_path = spflash_path
        self._runner = runner
        self._reboot_delay = reboot_delay
        self._boot_timeout = boot_timeout
        self._boot_poll = boot_poll
        self._restarter = restarter or restart.AutoRestart(runner)

    def tool(self):
        """The resolved SP Flash Tool launcher, or None."""
        return self._spflash_path()

    # --- support and package ----------------------------------------------------------------

    def support(self, device):
        """Whether the backup can run on a device snapshot, and why not."""
        tool = self.tool()

        def answer(reason, restart_needed=False):
            return {'supported': reason is None, 'reason': reason, 'tool': tool,
                    'partitions': list(spflash_dump.FACTORY_PARTITIONS), 'restart_needed': restart_needed}
        if not device:
            return answer('Connect a BraX3 to back up its factory partitions.')
        if not device.get('supported'):
            return answer(device.get('unsupported_reason') or 'This phone is not supported.')
        try:
            profile = profile_for(device)
        except ValueError:
            return answer('The OS build of this phone is not recognised.')
        if not tool:
            return answer(TOOL_MISSING, not profile.adb)
        if profile.adb and not self._adb_path():
            return answer('ADB was not found. Set it up on the Setup screen first.', False)
        return answer(None, not profile.adb)

    def inspect_package(self, path=None):
        """The package description for the UI: the files built into the app, or the package at ``path``.

        Raises ValueError when it cannot be used.
        """
        if path is None or (isinstance(path, str) and not path.strip()):
            info, path = spflash_dump.builtin_package(), None
        elif not isinstance(path, str):
            raise ValueError('The SP Flash package path is not valid.')
        else:
            path = path.strip()
            info = spflash_dump.inspect_package(path, self._root / 'cache' / 'packages')
        verified = info['verified']
        return {'path': path, 'builtin': path is None, 'package_name': info['package_name'],
                'os_hint': info['os_hint'], 'verified': verified, 'package_verified': verified is True,
                'warning': None if verified else ('This package has no checksum file next to it, so it is '
                                                  'not verified. The backup can still run.'),
                'partitions': {name: info['partitions'][name] for name in spflash_dump.FACTORY_PARTITIONS},
                'image_partitions': spflash_dump.image_partitions(info['partitions']),
                'flash_xml': info['flash_xml'], 'scatter': info['scatter']}

    # --- job --------------------------------------------------------------------------------

    def run(self, ctx, device, package_path=None, connected=None, mode=FACTORY):
        """The backup job, with the built-in package files unless ``package_path`` names a package.

        ``mode`` is FACTORY (the factory partitions) or IMAGE (every partition except user data).

        ``connected`` is the list of connected devices (monitor.devices()).
        """
        support = self.support(device)
        if not support['supported']:
            raise ValueError(support['reason'])
        profile = profile_for(device)
        serial = device['serial']
        adb = self._adb_path() if profile.adb else None
        tool = support['tool']
        started = _now()

        # 0: Prepare SP Flash Tool. Every refusal here comes before the phone is restarted.
        ctx.step(DUMP_STEPS[0])
        if not profile.adb and (connected is None or len(connected) != 1):
            # A phone restarted by hand can't be told apart from another one entering download mode.
            raise ValueError(ONLY_THIS_PHONE)
        package = self.inspect_package(package_path)
        if package['os_hint'] and package['os_hint'] != profile.name:
            ctx.log({'msg': f'This package looks like it is for {package["os_hint"]}, but the phone runs '
                            f'{profile.label}. Its partition sizes are used to check the backup.', 'level': 'warn'})
        if not package['package_verified']:
            ctx.log({'msg': package['warning'], 'level': 'warn'})
        phone_bt = self._phone_bt_mac(ctx, adb, serial) if adb else None
        sizes = package[mode.sizes_key]
        names = list(sizes)
        if ctx.cancelled:
            raise JobCancelled()
        out_dir = new_record_path(self._root / mode.folder)
        out_dir.parent.mkdir(parents=True, exist_ok=True)
        self._require_space(out_dir.parent, sum(sizes.values()), mode)
        out_dir.mkdir(mode=0o700)
        os.chmod(out_dir, 0o700)
        ctx.record_dir = out_dir
        try:
            outputs, macs, check = self._dump_into(ctx, tool, out_dir, package, device, profile, adb, serial, names,
                                                   sizes, phone_bt, mode)
            manifest = {'serial': serial, 'fingerprint': device.get('fingerprint'), 'profile': profile.name,
                        'os_label': device.get('os_label') or None,
                        'package': {'path': package['path'], 'name': package['package_name'],
                                    'builtin': package['builtin'],
                                    'sha256_verified': package['package_verified']},
                        'tool': str(tool), 'partitions': outputs, 'macs': macs, 'identity_check': check,
                        'started': started, 'finished': _now()}
            payload = json.dumps(manifest, indent=2, sort_keys=True).encode('utf-8')
            _save_exclusive(out_dir / 'manifest.json', payload)
            _save_exclusive(out_dir / 'manifest.sha256', hashlib.sha256(payload).hexdigest().encode('ascii'))
        except BaseException as exc:
            _mark_failed(out_dir, exc)
            raise
        if macs:
            ctx.log({'msg': f'Factory MACs: Wi-Fi {mask_mac(macs.get("wifi_mac"))}, '
                            f'Bluetooth {mask_mac(macs.get("bt_mac"))}', 'level': 'info'})
        ctx.log({'msg': f'{mode.title} saved: {len(outputs)} partitions in {out_dir}', 'level': 'ok'})

        # 4: Back to normal.
        ctx.step(DUMP_STEPS[4])
        if adb:
            normal = self._wait_normal(ctx, adb, serial)
            if not normal and ctx.cancelled:
                ctx.log({'msg': 'Stopped waiting for the phone to start. Check its screen.', 'level': 'warn'})
            elif not normal:
                ctx.log({'msg': f'The phone did not report a finished start within {self._boot_timeout:g} s. '
                                f'Check its screen. {POWER_HINT}', 'level': 'warn'})
        else:
            normal = None
            ctx.log({'msg': f'The phone restarts by itself. Normal start-up of {profile.label} cannot be '
                            f'confirmed from this PC; check the phone screen. {POWER_HINT}', 'level': 'warn'})
        return {'record_id': out_dir.name, 'path': str(out_dir), 'partitions': outputs, 'macs': macs,
                'package_verified': package['package_verified'], 'normal_confirmed': normal,
                'identity_check': check}

    def run_rescue(self, ctx, connected=None):
        """Reads the factory partitions of a phone that does not start (read-only), and says which phone it is.

        The phone is restarted by hand; ``connected`` (monitor.devices()) may hold at most that one phone.
        The record is a factory partitions backup. Its serial is the one of an earlier verified backup with
        the same Bluetooth MAC, or a name made from that MAC.
        """
        tool = self.tool()
        ctx.step(RESCUE_STEPS[0])
        if not tool:
            raise ValueError(TOOL_MISSING)
        if connected is not None and len(connected) > 1:
            raise ValueError(RESCUE_ONE_PHONE)
        package = self.inspect_package(None)
        sizes = package[RESCUE.sizes_key]
        names = list(sizes)
        started = _now()
        if ctx.cancelled:
            raise JobCancelled()
        out_dir = new_record_path(self._root / RESCUE.folder)
        out_dir.parent.mkdir(parents=True, exist_ok=True)
        self._require_space(out_dir.parent, sum(sizes.values()), RESCUE)
        out_dir.mkdir(mode=0o700)
        os.chmod(out_dir, 0o700)
        ctx.record_dir = out_dir
        device = {'serial': None, 'fingerprint': None, 'rescue': True}
        try:
            outputs, macs, check = self._dump_into(ctx, tool, out_dir, package, device, RESCUE_PROFILE, None, None,
                                                   names, sizes, None, RESCUE)
            bt_mac = (macs or {}).get('bt_mac')
            known = self.serial_for_mac(bt_mac, skip=out_dir.name)
            serial = known or rescue_serial(bt_mac, out_dir.name)
            manifest = {'serial': serial, 'fingerprint': None, 'profile': RESCUE_PROFILE.name, 'os_label': None,
                        'package': {'path': None, 'name': package['package_name'], 'builtin': True,
                                    'sha256_verified': package['package_verified']},
                        'tool': str(tool), 'partitions': outputs, 'macs': macs, 'identity_check': check,
                        'rescue': {'known_phone': known is not None}, 'started': started, 'finished': _now()}
            payload = json.dumps(manifest, indent=2, sort_keys=True).encode('utf-8')
            _save_exclusive(out_dir / 'manifest.json', payload)
            _save_exclusive(out_dir / 'manifest.sha256', hashlib.sha256(payload).hexdigest().encode('ascii'))
        except BaseException as exc:
            _mark_failed(out_dir, exc)
            raise
        if known:
            ctx.log({'msg': f'{RESCUE_TITLE}: this is {known}, the phone of an earlier backup (Bluetooth MAC '
                            f'{mask_mac(bt_mac)})', 'level': 'ok'})
        else:
            ctx.log({'msg': f'{RESCUE_TITLE}: no earlier backup of this phone was found; it is saved as {serial}',
                     'level': 'info'})
        ctx.log({'msg': f'{RESCUE_TITLE}: {len(outputs)} partitions saved in {out_dir}. Nothing was written to '
                        f'the phone. {POWER_HINT}', 'level': 'ok'})
        return {'record_id': out_dir.name, 'path': str(out_dir), 'serial': serial, 'known_phone': known is not None,
                'partitions': outputs, 'macs': macs, 'identity_check': check}

    def serial_for_mac(self, bt_mac, skip=None):
        """The serial of the newest verified factory backup with this Bluetooth MAC, or None."""
        if not bt_mac:
            return None
        folder = self._root / FACTORY.folder
        try:
            names = sorted((n for n in os.listdir(folder) if n != skip), reverse=True)
        except OSError:
            return None
        for name in names:
            try:
                payload = (folder / name / 'manifest.json').read_bytes()
                digest = (folder / name / 'manifest.sha256').read_text(encoding='ascii').strip()
                if hashlib.sha256(payload).hexdigest() != digest:
                    continue
                saved = json.loads(payload)
            except (OSError, ValueError):
                continue
            mac = (saved.get('macs') or {}).get('bt_mac') if isinstance(saved.get('macs'), dict) else None
            serial = saved.get('serial')
            if isinstance(mac, str) and mac.upper() == bt_mac.upper() and isinstance(serial, str) and serial \
                    and not serial.startswith(RESCUE_PREFIX):
                return serial
        return None

    @staticmethod
    def _require_space(folder, needed, mode):
        try:
            free = shutil.disk_usage(folder).free
        except OSError:
            return
        if free < needed + SPACE_MARGIN:
            raise ValueError(f'Not enough free disk space for {mode.what}: {needed / 2**30:.1f} GiB are needed '
                             f'in {folder}, {free / 2**30:.1f} GiB are free.')

    def _dump_into(self, ctx, tool, out_dir, package, device, profile, adb, serial, names, sizes, phone_bt,
                   mode=FACTORY):
        """Reads into out_dir and checks the images: (outputs, macs, identity_check). Raises on any mismatch."""
        log_dir = out_dir / 'spflash-logs'
        log_dir.mkdir(mode=0o700)
        os.chmod(log_dir, 0o700)
        config_path = out_dir / 'spflash-config.xml'
        config = spflash_dump.build_config(package['flash_xml'], str(out_dir), str(log_dir), names,
                                           system_os='WINDOWS' if IS_WINDOWS else 'LINUX', allowed=tuple(names))
        _save_exclusive(config_path, config.encode('utf-8'))
        ctx.log({'msg': f'{mode.title}: saving into {out_dir}', 'level': 'info'})

        # 1-2: Restart to download mode, Read partitions.
        ctx.step(DUMP_STEPS[1])
        auto = None
        if not adb:
            # Ubuntu Touch with ADB on restarts by itself once its screen is unlocked. The tool starts
            # first, so a Power restart while the job waits for the unlock is caught as well.
            ut_adb = self._adb_path()
            if self._restarter.applies(device, ut_adb):
                auto = (device, ut_adb)
        self._read(ctx, tool, config_path, out_dir, log_dir, package['flash_xml'], profile, adb, serial, sizes,
                   auto, mode)

        # 3: Verify & save.
        ctx.step(DUMP_STEPS[3])
        outputs = spflash_dump.verify_outputs(out_dir, sizes)
        try:
            macs = nv_macs.decode(str(out_dir / 'nvdata.img'))
        except Exception as exc:  # noqa: BLE001 - the MACs are a convenience; the images are the backup
            macs = None
            ctx.log({'msg': f'The factory MAC addresses could not be read from nvdata: {exc}', 'level': 'warn'})
        return outputs, macs, self._identity_check(ctx, profile, phone_bt, macs)

    def _phone_bt_mac(self, ctx, adb, serial):
        """The selected phone's Bluetooth MAC over ADB, read before the restart; None (with a warning) if unread."""
        try:
            mac = adb_identity.read_bt_mac(adb, serial, runner=self._runner)
        except ValueError as exc:
            ctx.log({'msg': f'The Bluetooth MAC could not be read from the phone ({exc}), so the dump could not '
                            'be matched to it.', 'level': 'warn'})
            return None
        if not mac:
            ctx.log({'msg': 'The phone reports no Bluetooth MAC, so the dump could not be matched to it.',
                     'level': 'warn'})
        return mac

    @staticmethod
    def _identity_check(ctx, profile, phone_bt, macs):
        if not profile.adb:
            return CHECK_SINGLE  # refused earlier unless it was the only phone connected
        dumped = (macs or {}).get('bt_mac')
        if not phone_bt or not dumped:
            if phone_bt:  # the phone side was read; a missing phone side was already reported
                ctx.log({'msg': 'The Bluetooth MAC was not found in the dump, so the dump could not be matched '
                                'to the selected phone.', 'level': 'warn'})
            return CHECK_UNAVAILABLE
        if phone_bt.upper() != dumped.upper():
            raise spflash_dump.DumpError(BT_MISMATCH)
        ctx.log({'msg': f'The dump matches the selected phone (Bluetooth MAC {mask_mac(dumped)})', 'level': 'ok'})
        return CHECK_MATCHED

    def _read(self, ctx, tool, config_path, out_dir, log_dir, flash_xml, profile, adb, serial, sizes, auto=None,
              mode=FACTORY, tool_run=None):
        """Runs the tool. auto=(device, adb) restarts a phone without ADB in its profile through its session.

        tool_run: for another tool run than the readback (the OS install): a callable taking on_started,
        on_connected, on_line and should_cancel, which runs the tool with them. It raises DumpCancelled or
        DumpError like run_dump. mode then names the run (title, what, timeout, busy_log, busy_step).
        """
        names = list(sizes)
        total = sum(sizes.values()) or 1
        state = {'done': 0, 'reading': False, 'restart_asked': False, 'waiting': False, 'shown': -1}
        # Guards reading/restart_asked/waiting between the tool's output and the adb reboot thread, so a
        # late reboot failure can never ask for a manual restart once the readback has started.
        lock = threading.Lock()
        stop = threading.Event()
        halt = threading.Event()   # the automatic restart stops: the read started, or the tool ended
        timer = []
        window = {}                # when the tool's connect timeout ends: 'ends' (monotonic), 'deadline' (epoch)

        def reading():
            """The tool has the phone (connected or reading): never ask for a restart from here on."""
            with lock:
                if state['reading']:
                    return
                state['reading'] = True
                halt.set()
                if state['waiting']:
                    state['waiting'] = False
                    ctx.awaiting_restart(False)
            ctx.log({'msg': getattr(mode, 'busy_log', None) or f'The phone is in download mode; reading {mode.what}',
                     'level': 'info'})
            ctx.step(getattr(mode, 'busy_step', None) or DUMP_STEPS[2])

        def report(percent):
            """Overall progress weighted by partition size, every 5 %; job events only, no activity lines."""
            done = min(state['done'], len(names))
            current = sizes[names[done]] * percent / 100 if done < len(names) else 0
            overall = min(100, int(100 * (sum(sizes[n] for n in names[:done]) + current) / total))
            if overall // 5 > state['shown'] // 5:
                state['shown'] = overall
                ctx.progress(overall, 100, log=False)

        def on_progress(percent):
            reading()
            if state['done'] < len(names):
                report(percent)

        def on_partition_done(index):
            reading()
            state['done'] = index + 1
            if index < len(names):
                ctx.log({'msg': f'Read {names[index]} ({index + 1} of {len(names)})', 'level': 'info'})
            report(0)

        def reboot_later():
            if stop.wait(self._reboot_delay):
                return
            with lock:
                if ctx.cancelled or stop.is_set() or state['reading']:
                    return
                state['restart_asked'] = True
                ctx.restart_requested()
            ctx.log({'msg': 'Restarting the phone into download mode', 'level': 'info'})
            try:
                done = self._runner([adb, '-s', serial, 'reboot'], capture_output=True, text=True,
                                    timeout=ADB_TIMEOUT, creationflags=NO_WINDOW)
                failed = done.returncode != 0
            except (OSError, subprocess.SubprocessError):
                failed = True
            with lock:
                # A late failure (e.g. a timeout after the phone already left USB) is ignored once
                # the readback has started: asking for Power then would cut the read short.
                if not failed or stop.is_set() or state['reading'] or ctx.cancelled:
                    return
                state['waiting'] = True
                ctx.log({'msg': f'adb reboot failed. {MANUAL_RESTART}', 'level': 'warn'})
                ctx.awaiting_restart(True, deadline=window.get('deadline'))

        def auto_restart_later():
            """Ubuntu Touch with ADB: the session restart once unlocked, else the manual prompt for the rest
            of the tool's window. Never once reading, after the tool ended or after a cancel."""
            device, ut_adb = auto
            deadline = window['deadline']

            def may_reboot():
                with lock:
                    if ctx.cancelled or stop.is_set() or state['reading']:
                        return False
                    state['restart_asked'] = True
                    return True

            def gone():
                with lock:
                    if state['reading']:
                        return True
                return self._restarter.adb_gone(ut_adb, serial)

            left = window['ends'] - time.monotonic()
            ok = self._restarter.wait_unlocked(ctx, ut_adb, serial,
                                               restart.unlock_time(left, reserve=self._reboot_delay),
                                               stop=halt, deadline=deadline)
            # The tool needs a few seconds after its start before it can catch the phone.
            if ok and not halt.wait(max(0.0, window['started'] + self._reboot_delay - time.monotonic())):
                ok = self._restarter.restart(ctx, device, ut_adb, gone=gone,
                                             confirm_timeout=restart.CONFIRM_TIMEOUT, may_reboot=may_reboot,
                                             stop=halt)
            if ok:
                return
            with lock:
                if ctx.cancelled or stop.is_set() or state['reading']:
                    return
                state['waiting'] = True
                ctx.restart_requested()
                ctx.log({'msg': MANUAL_RESTART, 'level': 'warn'})
                ctx.awaiting_restart(True, deadline=deadline)

        def on_started():
            now = time.monotonic()
            # on_started comes right after the tool's own start: a second earlier is kept as a margin.
            window.update(started=now, ends=now + CONNECT_TIMEOUT - 1,
                          deadline=time.time() + CONNECT_TIMEOUT - 1)
            if adb or auto:
                target = reboot_later if adb else auto_restart_later
                thread = threading.Thread(target=target, name='dump-reboot', daemon=True)
                timer.append(thread)
                thread.start()
            else:
                with lock:
                    state['restart_asked'] = state['waiting'] = True
                    ctx.restart_requested()
                    ctx.log({'msg': MANUAL_RESTART, 'level': 'warn'})
                    ctx.awaiting_restart(True, deadline=window['deadline'])

        def finish():
            """Stops the reboot thread and waits for it, so the restart state below is final."""
            stop.set()
            halt.set()
            for thread in timer:
                thread.join(timeout=ADB_TIMEOUT + 1)

        def restart_requested():
            with lock:
                return state['restart_asked'] or state['waiting']

        fd = os.open(out_dir / 'spflash.log', os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(fd, 'w', encoding='utf-8') as tool_log:
            def on_line(text):
                tool_log.write(text + '\n')
                tool_log.flush()

            try:
                if tool_run is not None:
                    tool_run(on_started=on_started, on_connected=reading, on_line=on_line,
                             should_cancel=lambda: ctx.cancelled)
                else:
                    spflash_dump.run_dump(tool, config_path, out_dir=out_dir, flash_xml=flash_xml, log_dir=log_dir,
                                          on_progress=on_progress, on_partition_done=on_partition_done,
                                          should_cancel=lambda: ctx.cancelled, on_started=on_started,
                                          on_connected=reading, on_line=on_line, connect_timeout=CONNECT_TIMEOUT,
                                          total_timeout=mode.timeout, allowed=tuple(names))
            except spflash_dump.DumpCancelled:
                finish()
                if restart_requested():
                    ctx.log({'msg': f'{mode.title} cancelled. {POWER_HINT}', 'level': 'warn'})
                raise JobCancelled() from None
            except spflash_dump.DumpError as exc:
                finish()
                # Only a phone that was (or was asked to be) restarted can be left in download mode.
                if restart_requested():
                    raise spflash_dump.DumpError(_with_hint(exc)) from exc
                raise
            finally:
                finish()
                with lock:
                    if state['waiting']:
                        state['waiting'] = False
                        ctx.awaiting_restart(False)
                _private(out_dir)

    def _adb(self, adb, serial, *args):
        try:
            done = self._runner([adb, '-s', serial, 'shell', *args], capture_output=True, text=True,
                                timeout=ADB_TIMEOUT, creationflags=NO_WINDOW)
        except (OSError, subprocess.SubprocessError):
            return None
        return done.stdout.strip() if done.returncode == 0 else None

    def _wait_normal(self, ctx, adb, serial):
        """True once the same phone reports a finished start over ADB, False after the timeout."""
        deadline = time.monotonic() + self._boot_timeout
        while not ctx.cancelled:
            if (self._adb(adb, serial, 'getprop', 'sys.boot_completed') == '1'
                    and self._adb(adb, serial, 'getprop', 'ro.serialno') == serial):
                ctx.log({'msg': 'The phone is back in normal mode', 'level': 'ok'})
                return True
            if time.monotonic() >= deadline:
                return False
            time.sleep(self._boot_poll)
        return False


def job_kinds(service, monitor):
    """Registry entries for records.dump and records.image (read-only, so no recovery lock).

    Params: {'package': str or None}; without a package the files built into the app are used.
    """
    def job(mode):
        def run(ctx, params):
            device = selected_device(monitor)
            connected = monitor.devices() if monitor else None
            with monitor_paused(monitor):
                return service.run(ctx, device, params.get('package'), connected=connected, mode=mode)
        return run

    def rescue(ctx, params):
        connected = monitor.devices() if monitor else None
        with monitor_paused(monitor):
            return service.run_rescue(ctx, connected=connected)

    return {'records.dump': (job(FACTORY), False), 'records.image': (job(IMAGE), False),
            'rescue.read': (rescue, False)}
