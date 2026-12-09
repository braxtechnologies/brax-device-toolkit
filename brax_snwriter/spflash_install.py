"""Install an OS package with the vendor SP Flash Tool v6 in console mode.

Two methods, each one command with an explicit list of every partition the package's own scatter
file marks for download (``is_download``) and its image file from the package, then a cold reset:

- ``download`` (the tool's "Download only"): WRITE-PARTITIONS. For a package with the partition table
  the phone already has (the same OS). The tool refuses it when the tables differ.
- ``upgrade`` (the tool's "Firmware upgrade"): FLASH-UPDATE. For a package with another partition
  table (another OS). The tool rewrites the table; the partitions the scatter marks PROTECTED or
  BINREGION (the factory partitions) are kept by the tool, which saves them in ``backup_dir`` first
  when it has to move them.

No FLASH-ALL, no format, no erase, no efuse.

No image of this module's list ever targets the factory partitions (IMEI, MACs, calibration), the
security configuration or the partition table. A package that marks one of them for download is
refused before the phone is touched, and the config is checked again right before the tool starts.
A package whose scatter does not mark every factory partition as kept is refused for ``upgrade``.

``userdata`` is written only when the caller asks to erase the user's data.
"""
import hashlib
import os
import struct
import queue
import re
import shutil
import subprocess
import tempfile
import threading
import time
import zipfile
from pathlib import Path
from xml.etree import ElementTree
from xml.sax.saxutils import escape, quoteattr

from brax_snwriter import minisign
from brax_snwriter.platform_support import IS_WINDOWS, NO_WINDOW
from brax_snwriter.spflash_dump import (BUILTIN_DIR, BUILTIN_FILES, FACTORY_PARTITIONS, SYSTEM_OS, USERDATA,
                                        DumpCancelled, DumpError,
                                        _CONNECT_ARGS, _GENERAL, _exact_attrs, _follow_tool_log, _is_connected,
                                        _kill_tree,
                                        _locate, _os_hint, _scatter_path, _unsafe_member, tool_command)

PLATFORM = 'MT6835'
STORAGE = 'EMMC'   # the BraX3 has eMMC storage
# Never written by an install. FACTORY_PARTITIONS hold the phone's identity and calibration.
NEVER_WRITTEN = frozenset(FACTORY_PARTITIONS) | frozenset((
    'protect_f', 'protect_s', 'seccfg', 'sec1', 'otp', 'efuse', 'flashinfo', 'pgpt', 'sgpt', 'frp'))
BRAX_KEY = 'RWTQa/3i/ubrt7fugND1hv/DPsIq8v9GlWzF4t8ZtAvuGD0q4Bn+nFTZ'
MAX_IMAGES = 80
_NAME = re.compile(r'[A-Za-z0-9_]+')
_FILE = re.compile(r'[A-Za-z0-9_.-]+')
# "4% of [super [24/25]] data has been sent (about 224.00M)"
_SENT = re.compile(r'(\d{1,3})% of \[([^\[\]]*?)(?:\s*\[\d+/\d+\])?\] data has been sent')
DOWNLOAD, UPGRADE = 'download', 'upgrade'
COMMANDS = {DOWNLOAD: 'WRITE-PARTITIONS', UPGRADE: 'FLASH-UPDATE'}
KEPT_BY_UPGRADE = ('PROTECTED', 'BINREGION')   # scatter operation_type the tool keeps in a firmware upgrade


def _done_marker(method):
    return f'CMD:{COMMANDS[method]} command execute successed'
_CHUNK = 1024 * 1024


class InstallError(DumpError):
    pass


class InstallCancelled(DumpCancelled):
    pass


# ---------------------------------------------------------------- package

def file_sha256(path):
    digest = hashlib.sha256()
    with open(path, 'rb') as f:
        while chunk := f.read(_CHUNK):
            digest.update(chunk)
    return digest.hexdigest()


def check_download(path, *, sha256=None):
    """Checksum and signature state of a package zip: {'sha256', 'checksum', 'signature'}.

    checksum: True when the .sha256 next to the zip (or the given value) matches; a mismatch raises;
    None when there is nothing to compare with.
    signature: True when the .minisig next to the zip is a valid signature of the Brax key for this
    file name; an invalid one raises; None when there is none.
    """
    path = Path(path)
    actual = file_sha256(path)
    expected = sha256
    sidecar = Path(str(path) + '.sha256')
    if expected is None and sidecar.is_file():
        words = sidecar.read_text(errors='replace').split()
        expected = words[0] if words else ''
    if expected is not None and expected.lower() != actual:
        raise ValueError('The package does not match its published checksum. The download may be damaged; '
                         'get the package again.')
    signature = None
    minisig = Path(str(path) + '.minisig')
    if minisig.is_file():
        try:
            comment = minisign.verify(BRAX_KEY, minisig.read_text(errors='replace'), minisign.file_digest(path))
        except minisign.SignatureError as exc:
            raise ValueError(f'The signature next to the package is not a valid Brax signature: {exc}') from None
        named = re.search(r'(?:^|\t)file:([^\t]+)', comment)
        if named and named.group(1) != path.name:
            raise ValueError('The signature next to the package is for another file.')
        signature = True
    return {'sha256': actual, 'checksum': None if expected is None else True, 'signature': signature}


# The current packages unpack to under 10 GiB. A zip that claims more than this is not an OS package.
MAX_UNPACKED = 32 * 2**30
UNPACK_MARGIN = 2**30       # free disk space that must remain after unpacking


def extract(zip_path, dest):
    """Unpacks a whole package zip into dest (a new folder); unsafe paths are refused.

    The unpacked size is bounded: the sizes the zip declares must fit under MAX_UNPACKED and in the free
    disk space, and no file may unpack to more than it declares (a zip can lie about its sizes).
    """
    dest = Path(dest)
    if dest.is_dir():
        return
    with zipfile.ZipFile(zip_path) as z:
        members = z.infolist()
        if len(members) > 2000:
            raise ValueError('The package has too many files.')
        bad = [m.filename for m in members if _unsafe_member(m.filename)]
        if bad:
            raise ValueError(f'The package has an unsafe file path: {bad[0]}')
        declared = sum(m.file_size for m in members)
        if declared > MAX_UNPACKED:
            raise ValueError(f'The package would unpack to {declared / 2**30:.0f} GiB, more than any OS package. '
                             'It is not unpacked.')
        dest.parent.mkdir(parents=True, exist_ok=True)
        free = shutil.disk_usage(dest.parent).free
        if declared + UNPACK_MARGIN > free:
            raise ValueError(f'Not enough free disk space to unpack the package: it needs {declared / 2**30:.1f} GiB '
                             f'in {dest.parent}, {free / 2**30:.1f} GiB are free.')
        work = Path(tempfile.mkdtemp(prefix='.extract-', dir=dest.parent))
        try:
            root = work.resolve()
            for member in members:
                target = (work / member.filename).resolve()
                if root != target and root not in target.parents:
                    raise ValueError(f'The package has an unsafe file path: {member.filename}')
                if member.is_dir():
                    target.mkdir(parents=True, exist_ok=True)
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                written = 0
                with z.open(member) as src, open(target, 'xb') as out:
                    while chunk := src.read(_CHUNK):
                        written += len(chunk)
                        if written > member.file_size:
                            raise ValueError(f'{member.filename} unpacks to more than the package declares. '
                                             'The package is not used.')
                        out.write(chunk)
            os.replace(work, dest)
        except zipfile.BadZipFile as exc:   # also a file that unpacks to more than its header declares
            shutil.rmtree(work, ignore_errors=True)
            raise ValueError(f'The package is damaged ({exc}). It is not used.') from None
        except BaseException:
            shutil.rmtree(work, ignore_errors=True)
            raise


def read_plan(folder, missing_ok=False):
    """What an extracted package installs.

    missing_ok: an image the folder lacks gets 'path' None and 'size' 0 instead of an error (a restore from
    a device image, whose images come from the backup: see restore_package).

    {'flash_xml', 'scatter', 'package_dir', 'project', 'images': [{'partition', 'file', 'path', 'size',
    'region'}]} in scatter order, user data included. Raises ValueError for a package that is not for the
    BraX3 platform, marks a never-written partition for download, or lacks an image.
    """
    flash_xml, package_dir = _locate(folder)
    scatter = _scatter_path(flash_xml, package_dir)
    data = scatter.read_bytes()
    if len(data) > 4 * 1024 * 1024 or b'<!DOCTYPE' in data.upper() or b'<!ENTITY' in data.upper():
        raise ValueError('The scatter file of the package is not supported.')
    try:
        root = ElementTree.fromstring(data)
    except ElementTree.ParseError as exc:
        raise ValueError(f'The scatter file cannot be read: {exc}') from None
    platform = (root.findtext('./general/config_version/platform') or '').strip()
    if platform != PLATFORM:
        raise ValueError(f'This package is for {platform or "an unknown platform"}, not for the BraX3 ({PLATFORM}).')
    sections = [s for s in root.findall('storage_type') if s.get('name') == STORAGE]
    if len(sections) != 1:
        raise ValueError(f'The scatter file has no single {STORAGE} section.')
    images, seen, layout, kept = [], set(), [], []
    for node in sections[0].findall('partition_index'):
        name = (node.findtext('partition_name') or '').strip()
        flag = (node.findtext('is_download') or '').strip()
        if not name or name in seen or flag not in ('true', 'false'):
            raise ValueError(f'The scatter file has an unclear entry for partition {name or "?"}.')
        seen.add(name)
        layout.append(name)
        if (node.findtext('operation_type') or '').strip() in KEPT_BY_UPGRADE:
            kept.append(name)
        if flag == 'false':
            continue
        file_name = (node.findtext('file_name') or '').strip()
        if name in NEVER_WRITTEN:
            raise ValueError(f'This package would overwrite {name}, which holds the phone\'s own identity or '
                             'security data. It is refused.')
        if not _NAME.fullmatch(name) or not _FILE.fullmatch(file_name) or file_name in ('.', '..', 'NONE'):
            raise ValueError(f'The scatter file names an invalid image for {name}: {file_name!r}')
        path = package_dir / file_name
        present = path.is_file() and path.stat().st_size > 0
        if not present and not missing_ok:
            raise ValueError(f'The package lacks the image for {name}: {file_name}')
        try:
            limit = int((node.findtext('partition_size') or '0').strip(), 0)
        except ValueError:
            limit = 0
        images.append({'partition': name, 'file': file_name, 'path': str(path) if present else None,
                       'size': path.stat().st_size if present else 0,
                       'partition_size': limit, 'region': (node.findtext('region') or '').strip()})
    if not images or len(images) > MAX_IMAGES:
        raise ValueError('The package marks no images, or too many, for download.')
    return {'flash_xml': str(flash_xml), 'scatter': str(scatter), 'package_dir': str(package_dir),
            'project': (root.findtext('./general/config_version/project') or '').strip(), 'images': images,
            'layout': layout, 'kept_by_upgrade': kept}


def unprotected_factory(plan):
    """The factory partitions a firmware upgrade with this package would not keep (should be none)."""
    return sorted(set(FACTORY_PARTITIONS) - set(plan.get('kept_by_upgrade', FACTORY_PARTITIONS)))


def selected(plan, *, wipe):
    """The images an install writes: all of the plan, without user data unless ``wipe``."""
    return [image for image in plan['images'] if wipe or image['partition'] != USERDATA]


# In a restore from a device image these do not come from the backup: it does not hold the first-stage
# loader, and the user's data partition is not part of any backup (an empty one is written).
RESTORE_FROM_PACKAGE = ('preloader', 'preloader_backup', USERDATA)

# What a restore from a device image needs besides the backup, built into the app: the partition table of
# each OS and the first-stage loader, copied unchanged from the iodéOS 7.10 and Ubuntu Touch 0.9.8 SP Flash
# packages (the loader is the same file in both), next to the download agent of the factory backup.
# Source and checksums: assets/spflash/brax3/README.md.
RESTORE_DIR = BUILTIN_DIR / 'restore'
RESTORE_FILES = {
    'iodeos/MT6835_Android_scatter.xml': 'ce72e4febff2b80079007e22cff7a550afcc028d4dc6dcf1900eb19876617fd9',
    'ubuntu-touch/MT6835_Android_scatter.xml': 'a7816bbfa136af3901795cf4c9875c983f7112684092804db56ced392e6e9d5c',
    'preloader_k6835v1_64.bin': '90bbfd26658ff1612a8aa3b71253f5efd5e455a9f91d59f6a894098f63ea6ff2',
}
# The empty data partition: zeros, as the Ubuntu Touch package ships it. The OS creates its file system
# on the first start (Android: the data and metadata partitions are 'formattable').
EMPTY_USERDATA_SIZE = 8 * 1024 * 1024


def restore_package(folder, family):
    """Assembles in ``folder`` (new) the package files of a restore from a device image of ``family``.

    The download agent and the built-in restore files, each checked against its checksum, and the empty
    data image. The system images are not copied: they come from the backup (read_plan(folder,
    missing_ok=True), then overlay_backup). Returns the folder. Raises ValueError.
    """
    if family not in ('iodeos', 'ubuntu-touch'):
        raise ValueError('This backup does not say which OS it was made on, so its partition table is unknown.')
    sources = {name: BUILTIN_DIR / name for name in BUILTIN_FILES if name.startswith('download_agent/')}
    sources['MT6835_Android_scatter.xml'] = RESTORE_DIR / family / 'MT6835_Android_scatter.xml'
    sources['preloader_k6835v1_64.bin'] = RESTORE_DIR / 'preloader_k6835v1_64.bin'
    expected = {name: BUILTIN_FILES[name] for name in sources if name in BUILTIN_FILES}
    expected['MT6835_Android_scatter.xml'] = RESTORE_FILES[f'{family}/MT6835_Android_scatter.xml']
    expected['preloader_k6835v1_64.bin'] = RESTORE_FILES['preloader_k6835v1_64.bin']
    folder = Path(folder)
    folder.mkdir(mode=0o700, parents=True)
    (folder / 'download_agent').mkdir(mode=0o700)
    for name, source in sources.items():
        try:
            data = source.read_bytes()
        except OSError:
            raise ValueError(f'The restore files built into the app are missing ({name}). Install the app again.') from None
        if hashlib.sha256(data).hexdigest() != expected[name]:
            raise ValueError(f'The restore files built into the app are damaged ({name}). Install the app again.')
        (folder / name).write_bytes(data)
    with open(folder / 'userdata.img', 'xb') as f:
        f.truncate(EMPTY_USERDATA_SIZE)
    return folder


def backup_slot(folder):
    """'_a' or '_b': the slot a device image backup started from, read from its misc image; None if unknown.

    Android keeps its boot control block 2048 bytes into ``misc``: the active slot suffix, then the magic BCAB.
    """
    try:
        with open(Path(folder) / 'misc.img', 'rb') as f:
            f.seek(2048)
            block = f.read(8)
    except OSError:
        return None
    suffix = block[:2].decode('ascii', 'replace')
    return suffix if block[4:8] == b'BCAB' and block[2:4] == b'\0\0' and suffix in ('_a', '_b') else None


MTK_IMAGE_MAGIC = 0x58881688     # the header of a MediaTek-signed image part (lk, tee, md1img, scp ...)
AVB_MAGIC = b'AVB0'


def image_length(path, size):
    """(length, kind): how much of a whole-partition copy is the image itself.

    A device image backup holds each partition whole: the image, then zeros up to the partition's end.
    The phone checks the signature of a MediaTek-signed image at the end of what it receives, so such an
    image is refused when it is sent with that padding. kind 'mtk': the chain of MediaTek image headers
    gives the exact length; 'avb': a vbmeta image, its header gives the length (rounded up to 4 KiB, as the
    packages ship it); 'raw': any other image is written whole, as the partition was read.
    """
    with open(path, 'rb') as f:
        head = f.read(512)
        if len(head) >= 8 and struct.unpack_from('<I', head)[0] == MTK_IMAGE_MAGIC:
            offset = 0
            while offset + 512 <= size:
                f.seek(offset)
                header = f.read(512)
                magic, dsize = struct.unpack_from('<II', header)
                if magic != MTK_IMAGE_MAGIC:
                    break
                hdr_size, _version, _type, last, align = struct.unpack_from('<IIIII', header, 0x34)
                if hdr_size != 512:
                    break
                part = hdr_size + dsize
                if align:
                    part = -(-part // align) * align
                offset += part
                if last:
                    if offset <= size:
                        return offset, 'mtk'
                    break
            raise ValueError(f'{os.path.basename(path)} starts as a MediaTek-signed image, but its headers do not '
                             'describe a whole image. The backup cannot be written back.')
        if head[:4] == AVB_MAGIC and len(head) >= 28:
            auth, aux = struct.unpack_from('>QQ', head, 12)
            length = -(-(256 + auth + aux) // 4096) * 4096
            if length <= size:
                return length, 'avb'
            raise ValueError(f'{os.path.basename(path)} has a vbmeta header that does not fit its partition.')
    return size, 'raw'


def cut_image(image, folder):
    """Checks a backup image against its manifest checksum and, for a signed image, writes its real part.

    One read of the backup file serves both: the whole file is hashed, and when image['length'] is
    shorter than the file, the first image['length'] bytes go to folder/<file> and everything after them
    must be zero. Returns the image to write (its 'path', 'size' changed when it was cut). Raises ValueError.
    """
    length, size = image.get('length', image['size']), image['size']
    digest, out, tail_clean = hashlib.sha256(), None, True
    target = Path(folder) / image['file']
    try:
        if length < size:
            out = open(target, 'xb')
        done = 0
        with open(image['path'], 'rb') as f:
            while chunk := f.read(_CHUNK):
                digest.update(chunk)
                keep = max(0, min(len(chunk), length - done))
                if out is not None and keep:
                    out.write(chunk[:keep])
                if keep < len(chunk) and chunk[keep:].count(0) != len(chunk) - keep:
                    tail_clean = False
                done += len(chunk)
    finally:
        if out is not None:
            out.close()
    if digest.hexdigest() != image['sha256']:
        raise ValueError(f'The backup image of {image["partition"]} does not match its checksum. '
                         'The backup is damaged and is not restored.')
    if length >= size:
        return image
    if not tail_clean:
        raise ValueError(f'The backup of {image["partition"]} has data after the end of its image. '
                         'It is not written back.')
    return dict(image, path=str(target), size=length)


def overlay_backup(plan, folder, partitions):
    """The plan of a package with its system images replaced by those of a device image backup.

    folder: the backup's folder; partitions: its manifest's {name: {'size', 'sha256'}}. Every image of the
    plan except RESTORE_FROM_PACKAGE is taken from the backup and must fill its partition exactly as the
    package's scatter sizes it: that is what proves the backup and the package share one partition table.
    The factory partitions are not part of a plan, so they are not written here either.
    Each image gets 'source' ('backup' or 'package'); backup images also get 'sha256', and 'length' and
    'kind' from image_length: a signed image is written cut to its length (cut_image). Raises ValueError.
    """
    folder = Path(folder)
    images = []
    for image in plan['images']:
        name = image['partition']
        if name in RESTORE_FROM_PACKAGE:
            images.append(dict(image, source='package'))
            continue
        entry = (partitions or {}).get(name)
        path = folder / f'{name}.img'
        if not isinstance(entry, dict) or not isinstance(entry.get('size'), int) or not isinstance(entry.get('sha256'), str):
            raise ValueError(f'The backup has no image of {name}, which this OS package installs. '
                             'It cannot be restored with this package.')
        if not path.is_file() or path.stat().st_size != entry['size']:
            raise ValueError(f'The backup file of {name} is missing or has another size than its manifest says.')
        if not image.get('partition_size') or entry['size'] != image['partition_size']:
            raise ValueError(f'The backup of {name} does not fit the partition table of this OS package '
                             f'({entry["size"]} bytes, the package has {image.get("partition_size") or "no size"}). '
                             'Choose the package of the OS and version the backup was made on.')
        length, kind = image_length(path, entry['size'])
        images.append(dict(image, file=path.name, path=str(path), size=entry['size'], source='backup',
                           sha256=entry['sha256'], length=length, kind=kind))
    if not any(image['source'] == 'backup' for image in images):
        raise ValueError('Nothing of this backup would be restored with this package.')
    lacking = [image['partition'] for image in images if not image.get('path')]
    if lacking:
        raise ValueError(f'No image for {", ".join(lacking)}: the restore files are incomplete.')
    return dict(plan, images=images, backup_images=str(folder))


def scatter_sizes(scatter):
    """{partition: size} of every partition of the eMMC section of a scatter file."""
    root = ElementTree.fromstring(Path(scatter).read_bytes())
    sizes = {}
    for section in root.findall('storage_type'):
        if section.get('name') != STORAGE:
            continue
        for node in section.findall('partition_index'):
            try:
                sizes[(node.findtext('partition_name') or '').strip()] = int((node.findtext('partition_size') or '0').strip(), 0)
            except ValueError:
                pass
    return sizes


def identity_plan(package_folder, backup_folder, partitions):
    """The plan of an identity restore: the factory partitions of a factory backup, nothing else.

    package_folder: restore_package() of the OS the phone runs now (its partition table and download
    agent); backup_folder, partitions: the backup's folder and manifest partitions. Every factory
    partition must be in the backup, as a whole-partition image of the size the partition table gives.
    The plan is marked 'identity': only such a plan may list factory partitions (build_config,
    validate_config), and it is written with WRITE-PARTITIONS, which touches nothing else.
    """
    base = read_plan(package_folder, missing_ok=True)
    sizes = scatter_sizes(base['scatter'])
    folder, images = Path(backup_folder), []
    for name in FACTORY_PARTITIONS:
        entry = (partitions or {}).get(name)
        path = folder / f'{name}.img'
        if not isinstance(entry, dict) or not isinstance(entry.get('size'), int) or not isinstance(entry.get('sha256'), str):
            raise ValueError(f'The backup has no {name}. The identity is restored only from a complete factory '
                             'partitions backup.')
        if not path.is_file() or path.stat().st_size != entry['size']:
            raise ValueError(f'The backup file of {name} is missing or has another size than its manifest says.')
        if sizes.get(name) != entry['size']:
            raise ValueError(f'The backup of {name} does not fit this phone\'s partition table '
                             f'({entry["size"]} bytes, the partition has {sizes.get(name) or "no size"}).')
        images.append({'partition': name, 'file': path.name, 'path': str(path), 'size': entry['size'],
                       'partition_size': sizes[name], 'region': 'EMMC_USER', 'source': 'backup',
                       'sha256': entry['sha256']})
    return dict(base, images=images, identity=True, backup_images=str(folder))


def _writable(plan, name):
    """A partition the plan may write: never a factory or security one, except factory ones in an identity plan."""
    if plan.get('identity'):
        return name in FACTORY_PARTITIONS
    return name not in NEVER_WRITTEN


def os_family(name):
    """'iodeos', 'ubuntu-touch', 'baseos' or None, from a package name."""
    lower = name.lower()
    if lower.startswith('baseos'):
        return 'baseos'
    return _os_hint(name)


# ---------------------------------------------------------------- config

def build_config(plan, images, log_dir, *, system_os, method=DOWNLOAD, backup_dir=None):
    """The SP Flash console config: one command with an explicit list, then a cold reset.

    method DOWNLOAD writes WRITE-PARTITIONS; UPGRADE writes FLASH-UPDATE, with ``backup_dir`` as the
    folder where the tool saves the partitions it keeps.
    """
    images = list(images)
    _check_images(plan, images)
    if plan.get('identity') and method != DOWNLOAD:
        raise ValueError('An identity restore writes its partitions only (WRITE-PARTITIONS).')
    if system_os not in SYSTEM_OS:
        raise ValueError(f'Unknown system_os: {system_os!r}')
    if method not in COMMANDS:
        raise ValueError(f'Unknown install method: {method!r}')
    source = f'<source-file version="1.0" file_type="LOCAL_FILE" file_name={quoteattr(plan["scatter"])}/>\n'
    if method == UPGRADE:
        if not backup_dir:
            raise ValueError('A firmware upgrade needs a backup folder.')
        if unprotected_factory(plan):
            raise ValueError('This package does not mark ' + ', '.join(unprotected_factory(plan)) + ' as kept in a '
                             'firmware upgrade, so it cannot be installed over another OS.')
        separator = '\\' if system_os == 'WINDOWS' else '/'
        command = (f'<FLASH-UPDATE version="2.0" path_separator="{separator}">{source}'
                   f'<backup_folder>{escape(str(backup_dir))}</backup_folder>\n<flash_list>\n{{entries}}</flash_list>'
                   '</FLASH-UPDATE>\n')
        note = 'FLASH-UPDATE (firmware upgrade) for the listed partitions'
    else:
        command = f'<WRITE-PARTITIONS version="1.0">{source}<flash_list>\n{{entries}}</flash_list></WRITE-PARTITIONS>\n'
        note = 'WRITE-PARTITIONS for the listed partitions only'
    entries = ''.join(f'<pt name="{image["partition"]}">{escape(image["path"])}</pt>\n' for image in images)
    return (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        f'<!-- WRITES: {note}, then reboot. -->\n'
        '<cflashtool-config version="1.0"><general>\n'
        '<connect-args version="1.0" com_port_name="" baud_rate="" timeout_ms="180000" '
        'com_port_type="USB-PCIE" conn_stage="2nd DA">'
        f'<flash-xml>{escape(plan["flash_xml"])}</flash-xml><auth-file></auth-file><cert-file></cert-file>'
        '</connect-args>\n'
        f'<runtime-parameter version="1.0" da_log_level="INFO" system_os="{system_os}" battery_status="2" '
        'log_channel="UART" checksum_level="1" initialize_dram="YES"/>\n'
        f'<log-info version="1.0" log_path={quoteattr(str(log_dir))} clean_hours="0"/></general><commands>\n'
        + command.format(entries=entries) +
        '<REBOOT version="1.0" action="COLD-RESET"/></commands></cflashtool-config>\n')


def _check_images(plan, images):
    """Every image is one of the plan's, once, and none is a never-written partition."""
    if not images:
        raise ValueError('Nothing to install.')
    known = {(image['partition'], image['path']) for image in plan['images']}
    names = [image['partition'] for image in images]
    if len(set(names)) != len(names):
        raise ValueError('A partition is listed twice.')
    for image in images:
        if (image['partition'], image['path']) not in known or not _writable(plan, image['partition']):
            raise ValueError(f'{image["partition"]} is not an image of this package.')


def _refuse(reason):
    raise InstallError(f'The SP Flash config is not the reviewed install; refusing to run it ({reason}).')


def validate_config(config_path, plan, images, log_dir, *, method=DOWNLOAD, backup_dir=None):
    """Number of partitions a config writes, after checking it is exactly what build_config writes.

    The only shape accepted: ``general`` with the connection settings for the package's flash.xml, the
    runtime settings and logging into ``log_dir``, then ``commands`` holding the one command of
    ``method`` for the package's scatter file with exactly ``images`` (for UPGRADE also exactly
    ``backup_dir``) and one final COLD-RESET REBOOT. Anything else is refused before the tool starts.
    """
    if method not in COMMANDS:
        _refuse(f'unknown method {method!r}')
    if plan.get('identity') and method != DOWNLOAD:
        _refuse('an identity restore is written with WRITE-PARTITIONS only')
    tag = COMMANDS[method]
    try:
        root = ElementTree.parse(config_path).getroot()
    except (OSError, ElementTree.ParseError) as exc:
        raise InstallError(f'The SP Flash config cannot be read: {exc}') from None
    if root.tag != 'cflashtool-config' or [c.tag for c in root] != ['general', 'commands']:
        _refuse('unexpected root')
    general, commands = list(root)
    if [c.tag for c in general] != list(_GENERAL):
        _refuse('general must hold connect-args, runtime-parameter and log-info')
    connect, runtime, log_info = list(general)
    try:
        _exact_attrs(connect, ('version', 'com_port_name', 'baud_rate', 'timeout_ms', 'com_port_type',
                               'conn_stage'), com_port_name='', baud_rate='', com_port_type='USB-PCIE',
                     conn_stage='2nd DA')
        _exact_attrs(runtime, ('version', 'da_log_level', 'system_os', 'battery_status', 'log_channel',
                               'checksum_level', 'initialize_dram'),
                     da_log_level='INFO', system_os=SYSTEM_OS, battery_status='2', log_channel='UART',
                     checksum_level='1', initialize_dram='YES')
        _exact_attrs(log_info, ('version', 'log_path', 'clean_hours'), clean_hours='0')
    except DumpError as exc:
        _refuse(str(exc))
    if [c.tag for c in connect] != list(_CONNECT_ARGS) or any(len(c) or c.attrib for c in connect):
        _refuse('connect-args must hold flash-xml, auth-file and cert-file')
    if (connect[1].text or '').strip() or (connect[2].text or '').strip():
        _refuse('an auth or cert file is set')
    if os.path.realpath((connect[0].text or '').strip()) != os.path.realpath(plan['flash_xml']):
        _refuse('flash-xml is not the package\'s')
    if os.path.realpath(log_info.get('log_path')) != os.path.realpath(log_dir):
        _refuse('log_path is not the record\'s log folder')

    if [c.tag for c in commands] != [tag, 'REBOOT']:
        _refuse(f'commands must be one {tag} and one REBOOT: ' + ', '.join(c.tag for c in commands))
    write, reboot = list(commands)
    if reboot.attrib != {'version': '1.0', 'action': 'COLD-RESET'} or len(reboot):
        _refuse('the reboot is not a plain cold reset')
    if method == UPGRADE:
        if (set(write.attrib) != {'version', 'path_separator'} or write.get('version') != '2.0'
                or write.get('path_separator') not in ('/', '\\')
                or [c.tag for c in write] != ['source-file', 'backup_folder', 'flash_list']):
            _refuse('FLASH-UPDATE must hold source-file, backup_folder and flash_list')
        source, backup, listing = list(write)
        if (len(backup) or backup.attrib or not backup_dir
                or os.path.realpath((backup.text or '').strip()) != os.path.realpath(backup_dir)):
            _refuse('backup_folder is not the record\'s backup folder')
        if unprotected_factory(plan):
            _refuse('the package does not keep ' + ', '.join(unprotected_factory(plan)))
    else:
        if write.attrib != {'version': '1.0'} or [c.tag for c in write] != ['source-file', 'flash_list']:
            _refuse('WRITE-PARTITIONS must hold source-file and flash_list')
        source, listing = list(write)
    if (set(source.attrib) != {'version', 'file_type', 'file_name'} or source.get('file_type') != 'LOCAL_FILE'
            or os.path.realpath(source.get('file_name')) != os.path.realpath(plan['scatter']) or len(source)):
        _refuse('source-file is not the package\'s scatter file')
    wanted = [(image['partition'], os.path.realpath(image['path'])) for image in images]
    try:
        _check_images(plan, list(images))
    except ValueError as exc:
        _refuse(str(exc))
    found = []
    package_dir = os.path.realpath(plan['package_dir'])
    # A restore from a device image (overlay_backup) also lists files of that one backup folder.
    # Signed images of the backup are written from their cut copies (cut_image) in the install's record.
    image_dirs = {package_dir} | {os.path.realpath(plan[key]) for key in ('backup_images', 'cut_images') if plan.get(key)}
    for entry in listing:
        if entry.tag != 'pt' or set(entry.attrib) != {'name'} or len(entry):
            _refuse('flash_list holds something else than pt entries')
        name, path = entry.get('name'), os.path.realpath((entry.text or '').strip())
        if not _NAME.fullmatch(name or '') or not _writable(plan, name):
            _refuse(f'partition {name!r} is never written')
        if os.path.dirname(path) not in image_dirs or not os.path.isfile(path):
            _refuse(f'the image of {name} is not a file of the package or of the backup being restored')
        found.append((name, path))
    if found != wanted:
        _refuse('the partition list differs from the reviewed one')
    return len(found)


# ---------------------------------------------------------------- run

def run_install(tool, config_path, *, plan, images, log_dir, on_progress, should_cancel, on_started=None,
                on_connected=None, on_line=None, connect_timeout=180, total_timeout=3600,
                popen=subprocess.Popen, method=DOWNLOAD, backup_dir=None):
    """Runs SP Flash Tool on a validated install config and follows its output.

    ``on_started()`` right after the tool launches (the phone may then be restarted so the tool
    catches it); ``on_connected()`` once the tool has the phone: from then on the phone must not be
    restarted or unplugged. ``on_progress(name, percent)`` follows each "data has been sent" line,
    where name is what the tool names (a partition or an image file).

    Cancelling is honoured only until the tool has connected: a write that has started is never
    interrupted by this function, because a half-written phone may not start.

    The tool's output is read from its stdout and from its own log in ``log_dir``: on Windows the tool
    writes only the log (its stdout ends at once, while it is still waiting for the phone). The first of
    the two to report the connection, progress or the end of the write is followed from then on.
    """
    validate_config(config_path, plan, images, log_dir, method=method, backup_dir=backup_dir)
    done_marker = _done_marker(method)
    kwargs = dict(cwd=str(Path(tool).parent), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                  stderr=subprocess.STDOUT, text=True, encoding='utf-8', errors='replace', bufsize=1)
    if IS_WINDOWS:
        kwargs['creationflags'] = NO_WINDOW
    else:
        kwargs['start_new_session'] = True
    try:
        proc = popen(tool_command(tool, config_path), **kwargs)
    except OSError as exc:
        raise InstallError(f'SP Flash Tool could not start: {exc}') from None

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
    tail, connected, written, finished = [], False, False, False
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
            if line and source is None and (_is_connected(line) or _SENT.search(line) or done_marker in line):
                source = origin
            if line:
                tail = (tail + [line])[-15:]
                if on_line:
                    on_line(line)
                if not connected and _is_connected(line):
                    connected = True
                    if on_connected:
                        on_connected()
                match = _SENT.search(line)
                if match:
                    on_progress(match.group(2).strip(), min(int(match.group(1)), 100))
                if done_marker in line:
                    written = True
            elapsed = time.monotonic() - start
            if not connected:
                if should_cancel():
                    _kill_tree(proc)
                    raise InstallCancelled('The install was cancelled before anything was written.')
                if elapsed > connect_timeout:
                    _kill_tree(proc)
                    raise InstallError(f'The phone did not appear in download mode within {connect_timeout:g} s. '
                                       'Nothing was written. Check the USB cable and that the phone restarted.')
            elif elapsed > total_timeout:
                _kill_tree(proc)
                raise InstallError(f'SP Flash Tool did not finish within {total_timeout:g} s.')
        code = proc.wait(timeout=60)
        finished = True
    except subprocess.TimeoutExpired:
        raise InstallError('SP Flash Tool did not exit after its output ended.') from None
    finally:
        if not finished and proc.poll() is None:
            _kill_tree(proc)
        for thread in readers:
            thread.join(timeout=5)
        if proc.stdout:
            proc.stdout.close()
    if code != 0 or not written:
        raise InstallError((f'SP Flash Tool stopped with exit code {code}' if code else
                            'SP Flash Tool ended without reporting the write as done')
                           + ('. Last output: ' + ' | '.join(tail[-5:]) if tail else '.'))
    return {'connected': connected}
