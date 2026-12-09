"""Install OS: an iodéOS or Ubuntu Touch SP Flash package written to the phone with SP Flash Tool v6.

Flow: choose a package (the Brax catalog or a local zip) -> prepare (checksum, Brax signature, unpack,
read what it writes) -> review (checks, backup gate, keep or erase data) -> install -> first start.

What is written is exactly what the package's scatter file marks for download (the preloader
included), with its own images. The factory partitions (IMEI, MACs, calibration), the security
configuration and the partition table are never written (spflash_install.NEVER_WRITTEN).

Rules that block an install before the phone is touched:
  - the package has no matching checksum, or a signature that is not Brax's;
  - the phone is not a supported BraX3 in normal mode, or its active slot is not A;
  - no verified factory partitions backup exists for this serial;
  - another phone is connected (SP Flash Tool writes to the first phone that enters download mode);
  - changing the OS family without erasing the user's data, or with a package that does not mark every
    factory partition as kept in a firmware upgrade;
  - an older version than the installed one, chosen from the Brax downloads list (a downgrade is
    installed only from a package file the user chose, and always erases the data).

Method: the same OS is written with "Download only" (WRITE-PARTITIONS), another OS with "Firmware
upgrade" (FLASH-UPDATE), because the two OS have different partition tables.

The install job is a mutating job: once the tool has the phone, a failure leaves the recovery lock.
A refusal or a cancel before that point leaves none (NothingWritten).
"""
import hashlib
import json
import os
import re
import secrets
import shutil
import subprocess
import time
from pathlib import Path

from brax_snwriter import firmware_catalog, profiles, spflash_dump, spflash_install
from brax_snwriter.app.jobs import JobCancelled, NothingWritten
from brax_snwriter.app.paths import new_record_path
from brax_snwriter.app.services import dump as dump_service
from brax_snwriter.app.services.dump import ONLY_THIS_PHONE, POWER_HINT, _mark_failed, _now, _private
from brax_snwriter.app.services.meta import profile_for
from brax_snwriter.platform_support import IS_WINDOWS, NO_WINDOW
from brax_snwriter.serial_record import _save_exclusive

TITLE = 'Install OS'
FOLDER = 'installs'
PACKAGES = 'packages'
EXTRACTED = 'extracted'
PREPARE_STEPS = ('Check the package', 'Unpack', 'Read what it installs')
INSTALL_STEPS = ('Check everything again', 'Restart to download mode', 'Write the OS', 'First start')
WRITE_TIMEOUT = 3600
FIRST_BOOT_TIMEOUT = 420     # a first start after an install takes minutes
FAMILIES = {'iodeos': 'iodéOS', 'ubuntu-touch': 'Ubuntu Touch'}
# The 'package' path of a restore from a device image: no OS package, the files built into the app.
BACKUP_PATH = 'backup:'
MIN_BATTERY = 20
SPACE_MARGIN = 256 * 1024 * 1024
_PACKAGE = re.compile(r'(?P<os>[a-z]+)-(?P<version>[0-9][0-9a-z.]*(?:-beta|-rc[0-9]*)?)-(?P<date>[0-9]{8})-brax3-spflash\.zip')
ONLY_PHONE = ('Unplug every other phone before an install: SP Flash Tool writes to the first phone that enters '
              'download mode.')
NO_BACKUP = ('There is no verified factory partitions backup of this phone on this PC. Make one first on the '
             'Backup screen: it holds the IMEIs, MAC addresses and calibration, which no OS package can restore.')
# iodéOS and Ubuntu Touch use different partition tables (iodéOS has an mrdump partition). SP Flash Tool
# refuses "Download only" across them ("GPT layout change"), so another OS is installed with the tool's
# "Firmware upgrade", which rewrites the table and keeps the partitions the scatter marks as protected.
METHOD_LABELS = {spflash_install.DOWNLOAD: 'Download only', spflash_install.UPGRADE: 'Firmware upgrade'}
UPGRADE_UNSAFE = ('This package cannot be installed over {current}: its partition list does not mark {names} as '
                  'kept in a firmware upgrade, so the IMEIs and calibration could be lost. Nothing is installed.')
CUSTOM_UNSAFE = ('This package does not mark {names} as kept in a firmware upgrade, so it cannot be installed as a '
                 'custom ROM: the firmware upgrade would erase them.')
NO_OFFICIAL_DOWNGRADE = ('{label} {version} is older than the installed {installed}. Installing an older '
                         'version is blocked in this build.')
RESTORE_WORD = 'RESTORE'
IDENTITY_WORD = 'IDENTITY'
IDENTITY_STEPS = ('Check everything again', 'Restart to download mode', 'Write the identity', 'First start')
# A write of the factory partitions is undone with a backup of them as they are now: one this recent is required.
FRESH_BACKUP_HOURS = 24
# Tried on BraX320250600466 (2026-12-07): the download agent refuses a plain write of nvdata ('Security deny
# [nvdata] Signature(Entity) invalid') after writing proinfo and nvcfg. The identity is written over META
# mode (Write Identity), so the identity restore through SP Flash Tool is refused before anything is written.
IDENTITY_RESTORE_WORKS = False
IDENTITY_REFUSED = ('The identity cannot be written back with SP Flash Tool: the phone refuses a plain write of '
                    'nvdata. Use Write Identity (service mode, on Ubuntu Touch) to write the IMEIs, MAC addresses '
                    'and serial.')
RESTORE_ERASES = ('A restore from a device image erases the phone: the system of the backup is written with a firmware '
                  'upgrade. Your files are not in a device image; copy them back afterwards from a My data backup.')
OTHER_PHONE = ('This device image was made on another phone ({serial}). A device image is restored only to the phone '
               'it was made on.')
_BUILD = re.compile(r'/(\d+):[a-z]+/[a-z-]+$')
LAYOUT_CHANGE = 'GPT layout change'
LAYOUT_REFUSED = ('SP Flash Tool refused the install before writing: the package has another partition table than '
                  'the phone. Nothing was written to the phone. It is still in download mode: hold Power for '
                  '10–15 s to restart it.')
DO_NOT_UNPLUG = 'The phone is in download mode; writing the OS. Do not unplug the phone or close the app.'


class _InstallMode:
    """How the shared download-mode restart (DumpService._read) names an install."""
    name, title, what, timeout = 'install', TITLE, 'the OS', WRITE_TIMEOUT
    busy_log, busy_step = DO_NOT_UNPLUG, INSTALL_STEPS[2]


class _IdentityMode(_InstallMode):
    """The same for an identity restore."""
    what = 'the identity'
    busy_log = 'The phone is in download mode; writing the identity. Do not unplug the phone or close the app.'
    busy_step = 'Write the identity'     # IDENTITY_STEPS[2]


def _age_hours(created):
    """Hours since an ISO time (a record's 'created'); a large number when it cannot be read."""
    from datetime import datetime, timezone
    try:
        then = datetime.fromisoformat(created)
    except (TypeError, ValueError):
        return 1e9
    if then.tzinfo is None:
        then = then.replace(tzinfo=timezone.utc)
    return (datetime.now(timezone.utc) - then).total_seconds() / 3600


def describe(name):
    """{'family', 'os_label', 'version', 'date'} from a package file name, or None if it is not one."""
    match = _PACKAGE.fullmatch(name)
    family = spflash_install.os_family(name) if match else None
    if family not in FAMILIES:
        return None
    date = match.group('date')
    return {'family': family, 'os_label': FAMILIES[family], 'version': match.group('version'),
            'date': f'{date[:4]}-{date[4:6]}-{date[6:]}'}


def latest(rows):
    """The newest row of each OS family, newest first."""
    newest = {}
    for row in sorted(rows, key=lambda r: (r['date'], r['name']), reverse=True):
        newest.setdefault(row['family'], row)
    return list(newest.values())


def version_key(text):
    """(7, 10) from '7.10' or 'iodéOS 7.10'; (0, 9, 8) from '0.9.8-beta'; None when there is no version."""
    match = re.search(r'\d+(?:\.\d+)+', text or '')
    return tuple(int(part) for part in match.group(0).split('.')) if match else None


# Seen on BraX320250600466 (2026-12-07): after a write that stopped and a Rescue, the first start opened
# the recovery menu once; Reboot system now started the restored OS.
RECOVERY_HINT = ('If the phone opens its recovery screen instead (Reboot system now, Apply update, Factory reset), choose Reboot system now: a phone that failed to start before keeps that request once.')


class InstallService:
    """Catalog, package preparation, review and the install job."""

    def __init__(self, data_root, adb_path=lambda: None, spflash_path=lambda: None, *, dump, records,
                 runner=subprocess.run, catalog=firmware_catalog.catalog, downloader=firmware_catalog.download,
                 fetch=firmware_catalog.fetch, boot_timeout=FIRST_BOOT_TIMEOUT, boot_poll=3):
        self._root = Path(data_root)
        self._adb_path, self._spflash_path = adb_path, spflash_path
        self._dump, self._records = dump, records
        self._runner = runner
        self._catalog, self._downloader, self._fetch = catalog, downloader, fetch
        self._boot_timeout, self._boot_poll = boot_timeout, boot_poll
        self._listed = None       # the catalog rows, once fetched
        self._prepared = {}       # package path -> prepared description

    @property
    def _packages(self):
        return self._root / PACKAGES

    # --- catalog ------------------------------------------------------------------------------

    def catalog(self, refresh=False):
        """The latest iodéOS and the latest Ubuntu Touch SP Flash package of the Brax downloads page.

        Older versions stay known (a local file of one is still checked against its published checksum)
        but are not offered.
        """
        if self._listed is None or refresh:
            try:
                rows = self._catalog()
            except (OSError, ValueError) as exc:
                raise ValueError(f'The Brax downloads page could not be read: {getattr(exc, "reason", None) or exc}. '
                                 'Check the internet connection, or use a package file you already have.') from None
            listed = []
            for row in rows:
                info = describe(row['name']) if row.get('format') == 'spflash' else None
                if info and row.get('sha256_url'):
                    listed.append({**info, 'name': row['name'], 'size': row['size'], 'url': row['url'],
                                   'sha256_url': row['sha256_url'], 'signed': bool(row.get('signature_available'))})
            self._listed = sorted(listed, key=lambda r: (r['date'], r['name']), reverse=True)
        return [{**{k: v for k, v in row.items() if k not in ('url', 'sha256_url')},
                 'path': str(self._packages / row['name']) if (self._packages / row['name']).is_file() else None}
                for row in latest(self._listed)]

    def download(self, ctx, name):
        """The download job: a catalog package with its checksum and signature files into packages/."""
        row = next((r for r in (self._listed or []) if r['name'] == name), None)
        if row is None:
            self.catalog(refresh=True)
            row = next((r for r in self._listed if r['name'] == name), None)
        if row is None:
            raise ValueError(f'{name} is not in the Brax catalog.')
        target = self._packages / name
        if target.is_file():
            return {'path': str(target), 'name': name}
        ctx.step('Download')
        self._packages.mkdir(parents=True, exist_ok=True)
        free = shutil.disk_usage(self._packages).free
        if free < row['size'] * 2.5 + SPACE_MARGIN:
            raise ValueError(f'Not enough free disk space: the package and its unpacked images need about '
                             f'{row["size"] * 2.5 / 2**30:.1f} GiB in {self._packages}, {free / 2**30:.1f} GiB are free.')
        partial = self._packages / (name + '.partial')
        partial.unlink(missing_ok=True)
        shown = [-1]

        def progress(done, total):
            if ctx.cancelled:
                raise JobCancelled()
            percent = int(100 * done / total) if total else 0
            if percent > shown[0]:
                shown[0] = percent
                ctx.progress(percent, 100, log=False)

        ctx.log({'msg': f'{TITLE}: downloading {name} ({row["size"] / 2**30:.2f} GiB) from download.os-source.co',
                 'level': 'info'})
        try:
            self._downloader(row, self._packages, progress)
            Path(str(target) + '.sha256').write_bytes(self._fetch(row['sha256_url'], 4096))
            if row['signed']:
                Path(str(target) + '.minisig').write_bytes(self._fetch(row['url'] + '.minisig', 4096))
        except JobCancelled:
            partial.unlink(missing_ok=True)
            raise
        except (OSError, ValueError) as exc:
            partial.unlink(missing_ok=True)
            target.unlink(missing_ok=True)
            raise ValueError(f'{name} could not be downloaded: {getattr(exc, "reason", None) or exc}') from None
        ctx.log({'msg': f'{TITLE}: {name} downloaded, checksum matched', 'level': 'ok'})
        return {'path': str(target), 'name': name}

    # --- prepare ------------------------------------------------------------------------------

    def prepare(self, ctx, path, official=False):
        """The prepare job: checksum, signature, unpack and what the package writes.

        official: the package was chosen from the Brax downloads list (not a file the user picked).
        """
        if not isinstance(path, str) or not path.strip():
            raise ValueError('Choose a package first.')
        path = Path(path.strip())
        if not path.is_file():
            raise ValueError(f'The package was not found: {path}')
        info = describe(path.name)
        if info is None:
            raise ValueError('This file is not an iodéOS or Ubuntu Touch SP Flash package for the BraX3 '
                             '(…-brax3-spflash.zip). Other packages are not installed by this version.')
        ctx.step(PREPARE_STEPS[0])
        published = None
        if not Path(str(path) + '.sha256').is_file():
            published = self._published_sha256(path.name)
            if published is None:
                raise ValueError(f'{path.name} has no checksum: put its .sha256 file next to it. A package '
                                 'without a matching checksum is not installed.')
        state = spflash_install.check_download(path, sha256=published)
        if ctx.cancelled:
            raise JobCancelled()
        ctx.step(PREPARE_STEPS[1])
        dest = self._packages / EXTRACTED / state['sha256'][:16]
        if not dest.is_dir():
            self._packages.mkdir(parents=True, exist_ok=True)
            free = shutil.disk_usage(self._packages).free
            if free < path.stat().st_size * 1.5 + SPACE_MARGIN:
                raise ValueError(f'Not enough free disk space to unpack the package in {self._root}.')
            spflash_install.extract(path, dest)
        ctx.step(PREPARE_STEPS[2])
        plan = spflash_install.read_plan(dest)
        prepared = {
            **info, 'path': str(path), 'name': path.name, 'size': path.stat().st_size, 'sha256': state['sha256'],
            'signature': state['signature'] is True,
            'trust': 'Verified by Brax' if state['signature'] else 'Checksum matched',
            'images': [{'partition': i['partition'], 'file': i['file'], 'size': i['size']} for i in plan['images']],
            'has_userdata': any(i['partition'] == spflash_dump.USERDATA for i in plan['images']),
        }
        self._prepared[str(path)] = {'public': prepared, 'plan': plan, 'extracted': str(dest),
                                     'official': bool(official)}
        ctx.log({'msg': f'{TITLE}: {path.name} checked ({prepared["trust"].lower()}), {len(plan["images"])} images',
                 'level': 'ok'})
        return prepared

    def _restore_entry(self, backup):
        """The prepared 'package' of a restore from a device image, under the path 'backup:<id>'.

        Nothing is downloaded: the partition table of the backup's OS, the first-stage loader and an empty
        data image are built into the app (spflash_install.restore_package); every other image comes from
        the backup (overlay_backup, in the review and again in the run).
        """
        row, _manifest = self._image_backup(backup)
        key = BACKUP_PATH + row['id']
        old = self._prepared.get(key)
        if old and Path(old['extracted']).is_dir():
            return key
        family = row.get('os')
        # Files assembled for an earlier restore that was not run (another session) are not needed.
        current = {e['extracted'] for e in self._prepared.values() if e.get('backup')}
        for stale in (self._packages / 'extracted').glob('restore-*'):
            if str(stale) not in current:
                shutil.rmtree(stale, ignore_errors=True)
        folder = spflash_install.restore_package(
            self._packages / 'extracted' / f'restore-{secrets.token_hex(6)}', family)
        plan = spflash_install.read_plan(folder, missing_ok=True)
        version = re.search(r'[0-9]+(?:\.[0-9]+)+', row.get('os_label') or '')
        public = {
            'family': family, 'os_label': FAMILIES[family], 'version': version.group(0) if version else '',
            'date': row['created'][:10], 'path': key, 'name': f'Device image of {row["created"][:10]}',
            'size': sum((p or {}).get('size', 0) for p in (_manifest.get('partitions') or {}).values()),
            'sha256': None, 'signature': True, 'trust': 'Your own backup',
            'images': [{'partition': i['partition'], 'file': i['file'], 'size': i['size']} for i in plan['images']],
            'has_userdata': True, 'from_backup': True}
        self._prepared[key] = {'public': public, 'plan': plan, 'extracted': str(folder), 'official': True,
                               'backup': row['id']}
        return key

    def _published_sha256(self, name):
        """The checksum the Brax catalog publishes for a file of this name, or None."""
        try:
            self.catalog()
        except ValueError:
            return None
        row = next((r for r in self._listed or [] if r['name'] == name), None)
        if row is None:
            return None
        try:
            words = self._fetch(row['sha256_url'], 4096).decode('ascii', 'replace').split()
        except (OSError, ValueError):
            return None
        return words[0].lower() if words and re.fullmatch(r'[0-9a-fA-F]{64}', words[0]) else None

    # --- review -------------------------------------------------------------------------------

    def review(self, device, connected, path, wipe=None, rescue=None, backup=None):
        """Everything the user confirms: checks, backup gate, data rule and what is written.

        wipe: True erases user data, False keeps it, None takes the default of the data rule.
        rescue: the serial Rescue saved a phone that does not start under (its factory partitions were
        read in download mode). The install then needs no running phone: see _rescue_review.
        backup: the id of a device image backup to restore: the package's install, with the system images
        taken from that backup (see _restore_review). Works with and without rescue.
        """
        if backup is not None:
            if path is None or str(path).startswith(BACKUP_PATH):
                if path is not None and str(path) != BACKUP_PATH + str(backup):
                    raise ValueError('This restore is for another device image backup.')
                path = self._restore_entry(backup)
            return self._restore_review(self.review(device, connected, path, True, rescue=rescue), device, path, backup)
        if rescue is not None:
            return self._rescue_review(connected, path, rescue)
        entry = self._prepared.get(str(path))
        if entry is None:
            raise ValueError('Check the package first.')
        package, plan = entry['public'], entry['plan']
        checks = []

        def add(level, text):
            checks.append({'level': level, 'text': text})

        if entry.get('backup'):
            add('pass', f'No download needed: the {package["os_label"]} partition table and the first-stage loader '
                        'are built into the app')
        else:
            add('pass', f'Package: {package["name"]} · {package["trust"].lower()}')
        if not package['signature']:
            add('warn', 'The package has no Brax signature file next to it; only its checksum was checked.')
        tool = self._spflash_path()
        add('pass', 'SP Flash Tool found') if tool else add('block', 'SP Flash Tool was not found. Install it on the Setup screen.')
        profile, serial = None, (device or {}).get('serial')
        if not device:
            add('block', 'Connect the BraX3 and start it normally.')
        elif not device.get('supported'):
            add('block', device.get('unsupported_reason') or 'This phone is not supported.')
        elif device.get('mode', 'normal') != 'normal':
            add('block', 'Start the phone normally. An install begins from a running phone.')
        else:
            try:
                profile = profile_for(device)
                add('pass', f'Phone: BraX3 running {device.get("os_label") or profile.label}')
            except ValueError:
                add('block', 'The OS build of this phone is not recognised.')
        if device and len(connected or []) != 1:
            add('block', ONLY_PHONE)
        backup = None
        if profile is not None:
            self._slot_check(device, profile, add)
            battery = device.get('battery')
            if isinstance(battery, int) and battery < MIN_BATTERY:
                add('block', f'The battery is at {battery} %. Charge it to at least {MIN_BATTERY} % first.')
            elif isinstance(battery, int):
                add('pass', f'Battery {battery} %')
            else:
                add('warn', 'The battery level could not be read. Make sure it is charged.')
            backup = next((r for r in self._records.list() if r['kind'] == 'dump' and r['serial'] == serial
                           and r['verified']), None)
            add('pass', 'A verified factory partitions backup of this phone exists') if backup else add('block', NO_BACKUP)

        current = profile.name if profile is not None else None
        switching = current is not None and current != package['family']
        custom = not entry.get('official')
        # Another OS, or a custom ROM (a package file): firmware upgrade. The same OS from the Brax list: download only.
        method = spflash_install.UPGRADE if switching or custom else spflash_install.DOWNLOAD
        downgrade = False
        older = current is not None and not switching and self._is_downgrade(device, package)
        if custom and not switching and not older:
            unsafe = spflash_install.unprotected_factory(plan)
            if unsafe:
                add('block', CUSTOM_UNSAFE.format(names=', '.join(unsafe)))
            else:
                add('warn', 'Custom ROM: installed with a firmware upgrade, which rewrites the partition table. '
                            'SP Flash Tool keeps the factory partitions (IMEIs, MAC addresses, calibration).')
            data = {'must_wipe': True, 'wipe': True,
                    'reason': 'This install erases your data, because a custom ROM is installed with a firmware upgrade.'}
        elif switching:
            unsafe = spflash_install.unprotected_factory(plan)
            if unsafe:
                add('block', UPGRADE_UNSAFE.format(current=FAMILIES.get(current, profile.label), names=', '.join(unsafe)))
            else:
                add('warn', f'Another OS: installed with a firmware upgrade, which rewrites the partition table. '
                            'SP Flash Tool keeps the factory partitions (IMEIs, MAC addresses, calibration).')
            data = {'must_wipe': True, 'wipe': True,
                    'reason': f'This install erases your data, because you are switching from {FAMILIES.get(current, profile.label)} to '
                              f'{package["os_label"]}.'}
        elif current is not None and self._is_downgrade(device, package):
            downgrade = True
            installed = device.get('os_label') or package['os_label']
            add('block', NO_OFFICIAL_DOWNGRADE.format(label=package['os_label'], version=package['version'],
                                                      installed=installed))
            data = {'must_wipe': True, 'wipe': True,
                    'reason': f'This install erases your data, because {package["os_label"]} {package["version"]} is '
                              f'older than the installed {installed}; an older version does not start with newer data.'}
        else:
            data = {'must_wipe': False, 'wipe': bool(wipe) if wipe is not None else False,
                    'reason': f'Your data can be kept: the phone stays on {package["os_label"]}. If it does not '
                              'start afterwards, install again and erase the data.'}
        if data['wipe'] and not package['has_userdata']:
            add('block', 'This package has no user data image, so it cannot erase the data.')
        images = spflash_install.selected(plan, wipe=data['wipe'])
        manual = profile is not None and not profile.adb
        return {'package': package, 'checks': checks, 'blocked': any(c['level'] == 'block' for c in checks),
                'data': data, 'backup': backup, 'serial': serial,
                'writes': [i['partition'] for i in images], 'bytes': sum(i['size'] for i in images),
                'never_written': sorted(spflash_dump.FACTORY_PARTITIONS),
                'method': method, 'method_label': METHOD_LABELS[method], 'downgrade': downgrade,
                'restart_needed': manual, 'confirm_word': 'INSTALL'}

    def _rescue_review(self, connected, path, rescue):
        """The review for a phone that does not start: firmware upgrade, data erased, restarted by hand."""
        entry = self._prepared.get(str(path))
        if entry is None:
            raise ValueError('Check the package first.')
        if not isinstance(rescue, str) or not rescue.strip():
            raise ValueError('Read the phone on the Rescue screen first.')
        serial = rescue.strip()
        package, plan = entry['public'], entry['plan']
        checks = []

        def add(level, text):
            checks.append({'level': level, 'text': text})

        add('pass', f'Package: {package["name"]} · {package["trust"].lower()}')
        if not package['signature']:
            add('warn', 'The package has no Brax signature file next to it; only its checksum was checked.')
        add('pass', 'SP Flash Tool found') if self._spflash_path() else add(
            'block', 'SP Flash Tool was not found. Install it on the Setup screen.')
        add('pass', f'Phone: {serial}, identified by its factory partitions on the Rescue screen')
        if len(connected or []) > 1:
            add('block', ONLY_PHONE)
        backup = next((r for r in self._records.list() if r['kind'] == 'dump' and r['serial'] == serial
                       and r['verified']), None)
        add('pass', 'A verified factory partitions backup of this phone exists') if backup else add(
            'block', 'There is no verified factory partitions backup of this phone. Read the phone on the Rescue '
                     'screen first.')
        unsafe = spflash_install.unprotected_factory(plan)
        if unsafe:
            add('block', CUSTOM_UNSAFE.format(names=', '.join(unsafe)).replace('as a custom ROM', 'on a phone that '
                                                                                'does not start'))
        else:
            add('warn', 'Installed with a firmware upgrade, which rewrites the partition table. SP Flash Tool keeps '
                        'the factory partitions (IMEIs, MAC addresses, calibration).')
        add('warn', 'The package installs slot A. A phone that last updated itself over the air may start from '
                    'slot B; this install may then not make it start.')
        data = {'must_wipe': True, 'wipe': True,
                'reason': 'This install erases everything on the phone: a phone that does not start is installed '
                          'with a firmware upgrade and fresh data.'}
        if not package['has_userdata']:
            add('block', 'This package has no user data image, so it cannot erase the data.')
        images = spflash_install.selected(plan, wipe=True)
        method = spflash_install.UPGRADE
        return {'package': package, 'checks': checks, 'blocked': any(c['level'] == 'block' for c in checks),
                'data': data, 'backup': backup, 'serial': serial, 'rescue': True,
                'writes': [i['partition'] for i in images], 'bytes': sum(i['size'] for i in images),
                'never_written': sorted(spflash_dump.FACTORY_PARTITIONS),
                'method': method, 'method_label': METHOD_LABELS[method], 'downgrade': False,
                'restart_needed': True, 'confirm_word': 'INSTALL'}

    def _image_backup(self, backup):
        """(records row, manifest) of a device image backup id. Raises ValueError."""
        row = next((r for r in self._records.list() if r['kind'] == 'image' and r['id'] == backup), None) \
            if isinstance(backup, str) else None
        if row is None:
            raise ValueError('The device image backup was not found on this PC.')
        try:
            manifest = json.loads((Path(row['path']) / 'manifest.json').read_text(encoding='utf-8'))
        except (OSError, ValueError):
            raise ValueError('The device image backup cannot be read.') from None
        return row, manifest

    def _restore_review(self, review, device, path, backup):
        """The review of a restore from a device image, made from the review of the package's own install.

        The package gives the partition table, the first-stage loader and an empty data partition; every
        other image the package installs is taken from the backup instead. Always a firmware upgrade that
        erases the data. Only for the phone the backup was made on, and never the factory partitions.
        """
        entry = self._prepared[str(path)]
        package = entry['public']
        row, manifest = self._image_backup(backup)
        checks = review['checks']

        def add(level, text):
            checks.append({'level': level, 'text': text})

        label = row.get('os_label') or 'the backup'
        add('pass', f'Device image of {row["created"][:10]} ({label}): manifest checksum matches') if row['verified'] \
            else add('block', 'The device image backup does not match its checksum. It is not restored.')
        if review.get('serial') and row['serial'] != review['serial']:
            add('block', OTHER_PHONE.format(serial=row['serial']))
        if row.get('os') != package['family']:
            add('block', f'The backup was made on {label}, but the package is {package["os_label"]}. Choose the '
                         f'{label} package: it gives the partition table the backup needs.')
        slot = spflash_install.backup_slot(row['path'])
        if slot == '_b':
            add('block', 'The backup was made while the phone started from slot B. This version restores slot A only.')
        elif slot is None:
            add('warn', 'The backup does not say which slot the phone started from. Slot A is restored.')
        plan = None
        try:
            plan = spflash_install.overlay_backup(entry['plan'], row['path'], manifest.get('partitions'))
        except ValueError as exc:
            add('block', str(exc))
        unsafe = spflash_install.unprotected_factory(entry['plan'])
        if unsafe and not any(', '.join(unsafe) in c['text'] for c in checks if c['level'] == 'block'):
            add('block', CUSTOM_UNSAFE.format(names=', '.join(unsafe)))
        # The same build as the package: its boot image is byte for byte the backup's.
        if plan is not None and not entry.get('backup'):
            boot = next((i for i in plan['images'] if i['partition'] == 'boot_a' and i['source'] == 'backup'), None)
            packaged = next((i for i in entry['plan']['images'] if i['partition'] == 'boot_a'), None)
            same = bool(boot and packaged and Path(packaged['path']).stat().st_size == boot['size']
                        and spflash_install.file_sha256(packaged['path']) == boot['sha256'])
            add('pass', f'The backup is the same build as {package["name"]}') if same else add(
                'warn', f'The backup is another build than {package["name"]}. The first-stage loader comes from the '
                        'package; a loader of another version may not start the restored system.')
        # Same OS on the phone now: an older build than the installed one is a downgrade, which is blocked.
        mine, theirs = _BUILD.search((device or {}).get('fingerprint') or ''), _BUILD.search(manifest.get('fingerprint') or '')
        if device and device.get('os_family') == row.get('os') and mine and theirs and int(theirs.group(1)) < int(mine.group(1)):
            add('block', f'The backup holds an older build ({theirs.group(1)}) than the phone runs now ({mine.group(1)}). '
                         'Going back to an older version is blocked in this build.')
        images = spflash_install.selected(plan, wipe=True) if plan is not None else []
        restored = [i['partition'] for i in images if i['source'] == 'backup']
        review.update(
            blocked=any(c['level'] == 'block' for c in checks),
            method=spflash_install.UPGRADE, method_label=METHOD_LABELS[spflash_install.UPGRADE], downgrade=False,
            data={'must_wipe': True, 'wipe': True, 'reason': RESTORE_ERASES},
            writes=[i['partition'] for i in images], bytes=sum(i['size'] for i in images),
            confirm_word=RESTORE_WORD,
            restore={'id': row['id'], 'created': row['created'], 'os_label': row.get('os_label'),
                     'from_backup': restored, 'without_package': bool(entry.get('backup')),
                     'from_package': [i['partition'] for i in images if i['source'] == 'package']})
        return review

    @staticmethod
    def _is_downgrade(device, package):
        """True when the package version is older than the one the phone reports (unknown: False)."""
        installed, wanted = version_key(device.get('os_label')), version_key(package['version'])
        return bool(installed and wanted and wanted < installed)

    def _slot_check(self, device, profile, add):
        adb = self._adb_path()
        slot = None
        if adb:
            try:
                done = self._runner([adb, '-s', device['serial'], 'shell', 'getprop', 'ro.boot.slot_suffix'],
                                    capture_output=True, text=True, timeout=15, creationflags=NO_WINDOW)
                slot = done.stdout.strip() if done.returncode == 0 else None
            except (OSError, subprocess.SubprocessError):
                slot = None
        if slot == '_a':
            add('pass', 'The phone starts from slot A, which the package installs')
        elif slot == '_b':
            add('block', 'The phone starts from slot B, but the package installs slot A. This version of the '
                         'toolkit does not switch slots, so the install is refused.')
        else:
            add('warn', 'The active slot could not be read' + ('' if profile.adb else ' (turn on Developer mode '
                        'to let the toolkit read it)') + '. The package installs slot A.')

    # --- install ------------------------------------------------------------------------------

    def run(self, ctx, device, connected, path, wipe, typed, rescue=None, backup=None):
        """The install job. rescue: the Rescue serial of a phone that does not start; backup: the device image
        backup to restore instead of the package's own system images (see review)."""
        ctx.step(INSTALL_STEPS[0])
        cut_dir = None
        try:
            if backup is not None and str(path).startswith(BACKUP_PATH):
                self._restore_entry(backup)            # no package: the app's restore files and the backup
            entry = self._prepared.get(str(path))
            if entry is None:
                raise ValueError('Check the package first.')
            review = self.review(device, connected, path, wipe, rescue=rescue, backup=backup)
            blocks = [c['text'] for c in review['checks'] if c['level'] == 'block']
            if blocks:
                raise ValueError(blocks[0])
            if review['data']['must_wipe'] and wipe is not True:
                raise ValueError(review['data']['reason'])
            if typed != review['confirm_word']:
                raise ValueError(f'Type {review["confirm_word"]} to confirm the {"restore" if backup is not None else "install"}.')
            package, plan = entry['public'], entry['plan']
            # The package on disk must still be the one that was checked.
            if entry.get('backup') and entry['backup'] != backup:
                raise ValueError('This restore is for another device image backup.')
            if not entry.get('backup') and spflash_install.file_sha256(path) != package['sha256']:
                raise ValueError('The package file changed since it was checked. Check it again.')
            plan = spflash_install.read_plan(entry['extracted'], missing_ok=bool(entry.get('backup')))
            if backup is not None:
                row, manifest = self._image_backup(backup)
                plan = spflash_install.overlay_backup(plan, row['path'], manifest.get('partitions'))
            images = spflash_install.selected(plan, wipe=review['data']['wipe'])
            for image in images:
                if image['partition_size'] and image['partition'] != spflash_dump.USERDATA \
                        and Path(image['path']).stat().st_size > max(image['partition_size'], 1) * 4:
                    raise ValueError(f'The image for {image["partition"]} is far larger than its partition.')
            if review.get('rescue'):
                profile, device = dump_service.RESCUE_PROFILE, {'serial': review['serial'], 'rescue': True}
            else:
                profile = profile_for(device)
            serial, tool = device['serial'], self._spflash_path()
            adb = self._adb_path() if profile.adb else None
            if profile.adb and not adb:
                raise ValueError('ADB was not found. Set it up on the Setup screen first.')
            if ctx.cancelled:
                raise JobCancelled()
            out_dir = new_record_path(self._root / FOLDER)
            out_dir.parent.mkdir(parents=True, exist_ok=True)
            out_dir.mkdir(mode=0o700)
            ctx.record_dir = out_dir
            log_dir = out_dir / 'spflash-logs'
            log_dir.mkdir(mode=0o700)
            if backup is not None:
                # Every backup file that is written must still be what the backup's manifest recorded; a
                # signed image is written cut to its real length (the phone refuses it with the padding).
                cut_dir = out_dir / 'restore-images'     # removed when the run ends
                cut_dir.mkdir(mode=0o700)
                plan = dict(plan, cut_images=str(cut_dir))
                checked = [n for n, i in enumerate(images) if i.get('source') == 'backup']
                ctx.log({'msg': f'{TITLE}: checking the {len(checked)} backup images against their checksums',
                         'level': 'info'})
                for done, index in enumerate(checked):
                    if ctx.cancelled:
                        raise JobCancelled()
                    ctx.progress(done, len(checked), log=False)
                    images[index] = spflash_install.cut_image(images[index], cut_dir)
                written = {i['partition']: i for i in images}
                plan['images'] = [written.get(i['partition'], i) for i in plan['images']]
            method, backup_dir = review['method'], None
            if method == spflash_install.UPGRADE:
                backup_dir = out_dir / 'tool-backup'     # where the tool saves the partitions it keeps
                backup_dir.mkdir(mode=0o700)
                backup_dir = str(backup_dir)
            config_path = out_dir / 'spflash-config.xml'
            config = spflash_install.build_config(plan, images, str(log_dir), method=method, backup_dir=backup_dir,
                                                  system_os='WINDOWS' if IS_WINDOWS else 'LINUX')
            _save_exclusive(config_path, config.encode('utf-8'))
            spflash_install.validate_config(config_path, plan, images, str(log_dir), method=method,
                                            backup_dir=backup_dir)
        except JobCancelled:
            if cut_dir is not None:
                shutil.rmtree(cut_dir, ignore_errors=True)
            raise
        except (ValueError, OSError, spflash_dump.DumpError) as exc:
            if cut_dir is not None:
                shutil.rmtree(cut_dir, ignore_errors=True)
            raise NothingWritten(f'{exc} Nothing was written to the phone.') from None

        started = _now()
        record = {'serial': serial, 'from': {'profile': profile.name, 'fingerprint': device.get('fingerprint')},
                  'package': {'name': package['name'], 'sha256': package['sha256'], 'signature': package['signature'],
                              'family': package['family'], 'version': package['version']},
                  'wipe': review['data']['wipe'], 'method': method, 'tool': str(tool), 'started': started,
                  'images': [{'partition': i['partition'], 'file': i['file'], 'size': i['size'],
                              **({'source': i['source']} if i.get('source') else {})} for i in images]}
        if backup is not None:
            record['restored_from'] = review['restore']['id']
        _save_exclusive(out_dir / 'plan.json', json.dumps(record, indent=2).encode('utf-8'))
        if backup is not None:
            ctx.log({'msg': f'{TITLE}: restoring the device image {review["restore"]["id"]}: '
                            f'{len(review["restore"]["from_backup"])} partitions from the backup, '
                            f'{len(review["restore"]["from_package"])} from the package', 'level': 'info'})
        ctx.log({'msg': f'{TITLE}: {package["name"]} on {serial}: {METHOD_LABELS[method].lower()}, {len(images)} partitions, '
                        f'{"data erased" if review["data"]["wipe"] else "data kept"}; record in {out_dir}',
                 'level': 'info'})

        # 1-2: Restart to download mode, Write the OS.
        ctx.step(INSTALL_STEPS[1])
        self._write_phone(ctx, tool=tool, config_path=config_path, plan=plan, images=images, log_dir=log_dir,
                          out_dir=out_dir, profile=profile, adb=adb, serial=serial, device=device, method=method,
                          backup_dir=backup_dir, cut_dir=cut_dir, what='install')
        ctx.progress(100, 100, log=False)
        ctx.log({'msg': f'{TITLE}: all {len(images)} partitions written; the phone restarts', 'level': 'ok'})

        # 3: First start.
        ctx.step(INSTALL_STEPS[3])
        first = self._first_start(ctx, serial, package, review['data']['wipe'])
        record.update(finished=_now(), first_start=first)
        payload = json.dumps(record, indent=2, sort_keys=True).encode('utf-8')
        _save_exclusive(out_dir / 'manifest.json', payload)
        _save_exclusive(out_dir / 'manifest.sha256', hashlib.sha256(payload).hexdigest().encode('ascii'))
        _private(out_dir)
        shutil.rmtree(entry['extracted'], ignore_errors=True)   # the zip stays; the unpacked images are not needed
        self._prepared.pop(str(path), None)
        return {'record_id': out_dir.name, 'path': str(out_dir), 'package': package['name'],
                'restored_from': review['restore']['id'] if backup is not None else None,
                'os_label': package['os_label'], 'version': package['version'], 'partitions': len(images),
                'wiped': review['data']['wipe'], 'method': method, 'first_start': first}

    # --- identity restore ---------------------------------------------------------------------

    def _dump_backup(self, backup):
        """(records row, manifest) of a factory partitions backup id. Raises ValueError."""
        row = next((r for r in self._records.list() if r['kind'] == 'dump' and r['id'] == backup), None) \
            if isinstance(backup, str) else None
        if row is None:
            raise ValueError('The factory partitions backup was not found on this PC.')
        try:
            manifest = json.loads((Path(row['path']) / 'manifest.json').read_text(encoding='utf-8'))
        except (OSError, ValueError):
            raise ValueError('The factory partitions backup cannot be read.') from None
        return row, manifest

    def identity_review(self, device, connected, backup):
        """Checks and partition list of an identity restore: the factory partitions of ``backup`` (a factory
        partitions backup) written back to the phone it was read from, with SP Flash Tool, nothing else.

        The phone must run normally (its OS gives the partition table), be the only phone connected, be the
        phone of the backup, and have a factory partitions backup at most FRESH_BACKUP_HOURS old, so the
        identity as it is now can be written back too.
        """
        row, manifest = self._dump_backup(backup)
        checks = []

        def add(level, text):
            checks.append({'level': level, 'text': text})

        if not IDENTITY_RESTORE_WORKS:
            add('block', IDENTITY_REFUSED)
        add('pass', 'SP Flash Tool found') if self._spflash_path() else add(
            'block', 'SP Flash Tool was not found. Install it on the Setup screen.')
        profile, serial = None, (device or {}).get('serial')
        if not device:
            add('block', 'Connect the BraX3 and start it normally.')
        elif not device.get('supported'):
            add('block', device.get('unsupported_reason') or 'This phone is not supported.')
        elif device.get('mode', 'normal') != 'normal':
            add('block', 'Start the phone normally: its OS tells which partition table to use.')
        else:
            try:
                profile = profile_for(device)
            except ValueError:
                profile = None
            if profile is None or profile.name not in FAMILIES:
                add('block', 'The identity is restored on a phone running iodéOS or Ubuntu Touch. Restore its system first.')
                profile = None
            else:
                add('pass', f'Phone: BraX3 running {device.get("os_label") or profile.label}')
        if device and len(connected or []) != 1:
            add('block', ONLY_PHONE.replace('an install', 'this write'))
        battery = (device or {}).get('battery')
        if profile is not None and isinstance(battery, int) and battery < MIN_BATTERY:
            add('block', f'The battery is at {battery} %. Charge it to at least {MIN_BATTERY} % first.')
        add('pass', f'Factory partitions backup of {row["created"][:10]}: manifest checksum matches') if row['verified'] \
            else add('block', 'The factory partitions backup does not match its checksum. It is not restored.')
        if serial and (row['serial'] != serial or manifest.get('serial') != serial):
            add('block', f'This backup was read from another phone ({row["serial"]}). The identity is restored only to '
                         'the phone it was read from.')
        elif serial:
            add('pass', f'The backup was read from this phone ({serial})')
        dumps = [r for r in self._records.list() if r['kind'] == 'dump' and r['serial'] == serial and r['verified']]
        newest = max(dumps, key=lambda r: r['created'], default=None)
        if serial and newest is not None and _age_hours(newest['created']) <= FRESH_BACKUP_HOURS:
            add('pass', f'The identity as it is now is backed up ({newest["created"][:16].replace("T", " ")} UTC)')
        elif serial:
            add('block', 'Make a factory partitions backup first, on the Backup screen: it keeps the identity as it is '
                         f'now, so this restore can be undone. The newest one must be under {FRESH_BACKUP_HOURS} hours old.')
        if newest is not None and newest['id'] != row['id']:
            try:
                _newest_row, newest_manifest = self._dump_backup(newest['id'])
            except ValueError:
                newest_manifest = {}
            if newest_manifest.get('macs') and manifest.get('macs') and newest_manifest['macs'] != manifest['macs']:
                add('warn', 'The MAC addresses in this backup differ from those in the newest backup: the identity '
                            'changed since, or one of them is damaged.')
        plan = None
        if profile is not None:
            folder = None
            try:
                folder = spflash_install.restore_package(
                    self._packages / 'extracted' / f'identity-{secrets.token_hex(6)}', profile.name)
                plan = spflash_install.identity_plan(folder, row['path'], manifest.get('partitions'))
            except ValueError as exc:
                add('block', str(exc))
            finally:
                if folder is not None:
                    shutil.rmtree(folder, ignore_errors=True)
        writes = [i['partition'] for i in plan['images']] if plan else list(spflash_dump.FACTORY_PARTITIONS)
        return {'checks': checks, 'blocked': any(c['level'] == 'block' for c in checks), 'serial': serial,
                'backup': {'id': row['id'], 'created': row['created'], 'macs': manifest.get('macs')},
                'family': profile.name if profile else None, 'writes': writes,
                'bytes': sum(i['size'] for i in plan['images']) if plan else 0,
                'method_label': 'Write partitions only', 'confirm_word': IDENTITY_WORD,
                'restart_needed': True}

    def identity_run(self, ctx, device, connected, backup, typed):
        """The identity restore job (see identity_review)."""
        ctx.step(IDENTITY_STEPS[0])
        package_dir = None
        try:
            review = self.identity_review(device, connected, backup)
            blocks = [c['text'] for c in review['checks'] if c['level'] == 'block']
            if blocks:
                raise ValueError(blocks[0])
            if typed != review['confirm_word']:
                raise ValueError(f'Type {review["confirm_word"]} to confirm the identity restore.')
            row, manifest = self._dump_backup(backup)
            profile = profile_for(device)
            serial, tool = device['serial'], self._spflash_path()
            adb = self._adb_path() if profile.adb else None
            if profile.adb and not adb:
                raise ValueError('ADB was not found. Set it up on the Setup screen first.')
            out_dir = new_record_path(self._root / FOLDER)
            out_dir.parent.mkdir(parents=True, exist_ok=True)
            out_dir.mkdir(mode=0o700)
            ctx.record_dir = out_dir
            log_dir = out_dir / 'spflash-logs'
            log_dir.mkdir(mode=0o700)
            package_dir = spflash_install.restore_package(out_dir / 'restore-files', profile.name)
            plan = spflash_install.identity_plan(package_dir, row['path'], manifest.get('partitions'))
            images = list(plan['images'])
            ctx.log({'msg': f'{TITLE}: checking the {len(images)} factory partitions of the backup against their '
                            'checksums', 'level': 'info'})
            for n, image in enumerate(images):
                if ctx.cancelled:
                    raise JobCancelled()
                ctx.progress(n, len(images), log=False)
                spflash_install.cut_image(image, out_dir)     # length = size: a checksum check, no copy
            config_path = out_dir / 'spflash-config.xml'
            config = spflash_install.build_config(plan, images, str(log_dir), method=spflash_install.DOWNLOAD,
                                                  system_os='WINDOWS' if IS_WINDOWS else 'LINUX')
            _save_exclusive(config_path, config.encode('utf-8'))
            spflash_install.validate_config(config_path, plan, images, str(log_dir), method=spflash_install.DOWNLOAD)
        except JobCancelled:
            raise
        except (ValueError, OSError, spflash_dump.DumpError) as exc:
            raise NothingWritten(f'{exc} Nothing was written to the phone.') from None

        record = {'kind': 'identity-restore', 'serial': serial, 'restored_from': row['id'],
                  'from': {'profile': profile.name, 'fingerprint': device.get('fingerprint')},
                  'method': spflash_install.DOWNLOAD, 'tool': str(tool), 'started': _now(),
                  'images': [{'partition': i['partition'], 'size': i['size'], 'sha256': i['sha256']} for i in images]}
        _save_exclusive(out_dir / 'plan.json', json.dumps(record, indent=2).encode('utf-8'))
        ctx.log({'msg': f'{TITLE}: restoring the identity of {serial} from the factory partitions backup {row["id"]}: '
                        f'{", ".join(i["partition"] for i in images)}; record in {out_dir}', 'level': 'info'})
        ctx.step(IDENTITY_STEPS[1])
        try:
            self._write_phone(ctx, tool=tool, config_path=config_path, plan=plan, images=images, log_dir=log_dir,
                              out_dir=out_dir, profile=profile, adb=adb, serial=serial, device=device,
                              method=spflash_install.DOWNLOAD, backup_dir=None, what='identity restore', mode=_IdentityMode,
                              failed_hint='Do not unplug the phone. Restore the identity again from your newest '
                                          'factory partitions backup, or open Rescue.')
        finally:
            shutil.rmtree(package_dir, ignore_errors=True)
        ctx.progress(100, 100, log=False)
        ctx.log({'msg': f'{TITLE}: the {len(images)} factory partitions are written; the phone restarts', 'level': 'ok'})
        ctx.step(IDENTITY_STEPS[3])
        first = self._first_start(ctx, serial, {'family': profile.name, 'os_label': FAMILIES[profile.name]}, False)
        record.update(finished=_now(), first_start=first)
        payload = json.dumps(record, indent=2, sort_keys=True).encode('utf-8')
        _save_exclusive(out_dir / 'manifest.json', payload)
        _save_exclusive(out_dir / 'manifest.sha256', hashlib.sha256(payload).hexdigest().encode('ascii'))
        _private(out_dir)
        return {'record_id': out_dir.name, 'path': str(out_dir), 'restored_from': row['id'],
                'partitions': [i['partition'] for i in images], 'first_start': first,
                'check': 'Check the IMEIs (dial *#06#), the Wi-Fi and Bluetooth addresses and the serial on the phone.'}

    def _write_phone(self, ctx, *, tool, config_path, plan, images, log_dir, out_dir, profile, adb, serial, device,
                     method, backup_dir, cut_dir=None, what='install', mode=_InstallMode,
                     failed_hint='The phone may not start. Do not unplug it; run the install again, or open Rescue.'):
        """Restarts the phone into download mode and runs the checked config. Raises NothingWritten when
        the tool never reached the phone, ValueError when it stopped after it did."""
        state = {'connected': False, 'shown': -1, 'file': None, 'index': 0}
        names = [i['partition'] for i in images]
        files = {i['file']: n for n, i in enumerate(images)}
        total = sum(i['size'] for i in images) or 1
        before = [sum(i['size'] for i in images[:n]) for n in range(len(images))]

        def on_progress(name, percent):
            base = os.path.basename(name.replace('\\', '/'))
            index = names.index(name) if name in names else files.get(base)
            if index is None:
                return
            if index != state['index'] or state['file'] is None:
                state['index'], state['file'] = index, name
                ctx.log({'msg': f'Writing {names[index]} ({index + 1} of {len(names)})', 'level': 'info'})
            overall = min(99, int(100 * (before[index] + images[index]['size'] * percent / 100) / total))
            if overall > state['shown']:
                state['shown'] = overall
                ctx.progress(overall, 100, log=False)

        def tool_run(on_started, on_connected, on_line, should_cancel):
            def connected_now():
                state['connected'] = True
                on_connected()

            spflash_install.run_install(tool, config_path, plan=plan, images=images, log_dir=str(log_dir),
                                        on_progress=on_progress, should_cancel=should_cancel,
                                        on_started=on_started, on_connected=connected_now, on_line=on_line,
                                        connect_timeout=dump_service.CONNECT_TIMEOUT, total_timeout=WRITE_TIMEOUT,
                                        method=method, backup_dir=backup_dir)

        auto = None
        if not adb:
            ut_adb = self._adb_path()
            if self._dump._restarter.applies(device, ut_adb):
                auto = (device, ut_adb)
        try:
            self._dump._read(ctx, tool, config_path, out_dir, log_dir, plan['flash_xml'], profile, adb, serial,
                             {n: 1 for n in names}, auto, mode, tool_run=tool_run)
        except JobCancelled:
            _mark_failed(out_dir, JobCancelled())
            if not state['connected']:
                raise NothingWritten(f'The {what} was cancelled before anything was written.') from None
            raise
        except spflash_dump.DumpError as exc:
            _mark_failed(out_dir, exc)
            if not state['connected']:
                raise NothingWritten(f'{exc} Nothing was written to the phone.') from None
            if LAYOUT_CHANGE in str(exc) and state['shown'] < 0:
                # The tool compares the partition tables first and stops there: no image was sent.
                raise NothingWritten(LAYOUT_REFUSED) from None
            raise ValueError(f'The {what} did not finish: {exc} ' + failed_hint) from None
        finally:
            if cut_dir is not None:
                shutil.rmtree(cut_dir, ignore_errors=True)   # the cut copies of backup images

    def _first_start(self, ctx, serial, package, wiped):
        """{'confirmed': True/False/None, 'fingerprint', 'message'}: whether the phone reported a finished start."""
        adb = self._adb_path()
        if wiped:
            # A phone with erased data has USB debugging / Developer mode off: it cannot answer.
            return {'confirmed': None, 'fingerprint': None,
                    'message': f'The install is written and the phone restarts. The first start of {package["os_label"]} '
                               'takes a few minutes; finish the setup on the phone. The toolkit sees it again once '
                               'USB debugging (iodéOS) or Developer mode (Ubuntu Touch) is turned on. ' + POWER_HINT + ' ' + RECOVERY_HINT}
        if not adb:
            return {'confirmed': None, 'fingerprint': None,
                    'message': f'The install is written. Watch the phone: the first start takes a few minutes. {POWER_HINT}'}
        ctx.log({'msg': 'Waiting for the first start; this takes a few minutes', 'level': 'info'})
        deadline = time.monotonic() + self._boot_timeout
        while time.monotonic() < deadline and not ctx.cancelled:
            if self._prop(adb, serial, 'sys.boot_completed') == '1' or self._prop(adb, serial, 'ro.build.fingerprint'):
                fingerprint = self._prop(adb, serial, 'ro.build.fingerprint')
                try:
                    family = profiles.by_fingerprint(fingerprint).name
                except ValueError:
                    family = None
                if family == package['family']:
                    ctx.log({'msg': f'The phone started {package["os_label"]}', 'level': 'ok'})
                    return {'confirmed': True, 'fingerprint': fingerprint,
                            'message': f'The phone started and reports {package["os_label"]}.'}
                if fingerprint:
                    return {'confirmed': False, 'fingerprint': fingerprint,
                            'message': f'The phone started, but does not report {package["os_label"]} '
                                       f'(build {fingerprint}).'}
            time.sleep(self._boot_poll)
        return {'confirmed': None, 'fingerprint': None,
                'message': 'The install is written, but the phone did not answer over USB within '
                           f'{self._boot_timeout // 60:g} minutes. Check its screen. {POWER_HINT}'}

    def _prop(self, adb, serial, name):
        try:
            done = self._runner([adb, '-s', serial, 'shell', 'getprop', name], capture_output=True, text=True,
                                timeout=15, creationflags=NO_WINDOW)
        except (OSError, subprocess.SubprocessError):
            return None
        return (done.stdout or '').strip() if done.returncode == 0 else None


def job_kinds(service, monitor):
    """install.download {name}, install.prepare {path} (no phone access), install.run {path, wipe, typed} and
    restore.identity {backup, typed}."""
    from brax_snwriter.app.services.selection import selected_device

    def download(ctx, params):
        return service.download(ctx, params.get('name'))

    def prepare(ctx, params):
        return service.prepare(ctx, params.get('path'), official=params.get('official') is True)

    def run(ctx, params):
        return service.run(ctx, selected_device(monitor), list(monitor.devices()) if monitor else [],
                           params.get('path'), params.get('wipe'), params.get('typed'), rescue=params.get('rescue'),
                           backup=params.get('backup'))

    def identity(ctx, params):
        return service.identity_run(ctx, selected_device(monitor), list(monitor.devices()) if monitor else [],
                                    params.get('backup'), params.get('typed'))

    return {'install.download': (download, False), 'install.prepare': (prepare, False), 'install.run': (run, True),
            'restore.identity': (identity, True)}
