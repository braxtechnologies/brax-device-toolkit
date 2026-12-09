import hashlib
import re
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
import unittest
import zipfile
from pathlib import Path
from unittest import mock
from xml.etree import ElementTree

from brax_snwriter import spflash_dump
from brax_snwriter.spflash_dump import FACTORY_PARTITIONS, DumpCancelled, DumpError

SIZES = {'nvram': 0x4000000, 'nvdata': 0x4000000, 'nvcfg': 0x2000000, 'protect1': 0x800000,
         'protect2': 0x800000, 'proinfo': 0x300000, 'persist': 0x32f8000}
FLASH_XML = textwrap.dedent('''\
    <?xml version="1.0" encoding="UTF-8" ?>
    <flash-mode>
        <project>k6835v1_64</project>
        <dagent>DA_BR.bin</dagent>
        <scatter>../MT6835_Android_scatter.xml</scatter>
        <version>1.0</version>
    </flash-mode>
    ''')


def scatter_xml(sizes):
    parts = []
    for n, (name, size) in enumerate(sizes.items()):
        parts.append(f'''    <partition_index name="SYS{n}">
      <partition_name>{name}</partition_name>
      <file_name>NONE</file_name>
      <partition_size>{hex(size)}</partition_size>
    </partition_index>''')
    body = '\n'.join(parts)
    return (f'<?xml version="1.0" encoding="utf-8"?>\n<root>\n  <storage_type name="EMMC">\n{body}\n'
            f'  </storage_type>\n  <storage_type name="UFS">\n{body}\n  </storage_type>\n</root>\n')


def make_zip(path, sizes=SIZES, extra=()):
    root = 'iode-7.10-20261127-brax3-spflash'
    with zipfile.ZipFile(path, 'w') as z:
        z.writestr(root + '/download_agent/flash.xml', FLASH_XML)
        z.writestr(root + '/download_agent/DA_BR.bin', b'\x00' * 64)
        z.writestr(root + '/MT6835_Android_scatter.xml', scatter_xml(sizes))
        z.writestr(root + '/super.img', b'\x00' * (2 * 1024 * 1024))
        for name, data in extra:
            z.writestr(name, data)
    return root


class ConfigTests(unittest.TestCase):
    def test_build_config_is_read_only(self):
        out = '/data/dumps/rec/img'
        text = spflash_dump.build_config('/pkg/download_agent/flash.xml', out, '/data/dumps/rec/logs',
                                         FACTORY_PARTITIONS, system_os='LINUX')
        root = ElementTree.fromstring(text.encode())
        self.assertEqual(root.tag, 'cflashtool-config')
        commands = list(root.find('commands'))
        self.assertEqual([c.tag for c in commands], ['READ-PARTITION'] * 7 + ['REBOOT'])
        self.assertEqual(commands[-1].get('action'), 'COLD-RESET')
        self.assertEqual(tuple(c.get('partition') for c in commands[:-1]), FACTORY_PARTITIONS)
        for c in commands[:-1]:
            target = c.find('target-file')
            self.assertEqual(target.get('file_type'), 'LOCAL_FILE')
            self.assertEqual(os.path.dirname(target.get('file_name')), out)
            self.assertEqual(os.path.basename(target.get('file_name')), c.get('partition') + '.img')
        connect = root.find('general/connect-args')
        self.assertEqual(connect.get('timeout_ms'), '180000')
        self.assertEqual(connect.get('com_port_type'), 'USB-PCIE')
        self.assertEqual(connect.get('conn_stage'), '2nd DA')
        self.assertEqual(connect.find('flash-xml').text, '/pkg/download_agent/flash.xml')
        runtime = root.find('general/runtime-parameter')
        self.assertEqual(runtime.get('battery_status'), '2')
        self.assertEqual(runtime.get('system_os'), 'LINUX')
        self.assertEqual(root.find('general/log-info').get('log_path'), '/data/dumps/rec/logs')
        for word in ('WRITE', 'ERASE', 'FORMAT', 'EFUSE', 'FLASH-ALL', 'DOWNLOAD'):
            self.assertNotIn(word, text.upper().replace('DOWNLOAD_AGENT', ''))

    def test_build_config_rejects_other_partition(self):
        for parts in (('proinfo', 'boot'), ('preloader',), (), ('nvram', 'nvram')):
            with self.assertRaises(ValueError):
                spflash_dump.build_config('/p/flash.xml', '/o', '/l', parts, system_os='LINUX')
        with self.assertRaises(ValueError):
            spflash_dump.build_config('/p/flash.xml', '/o', '/l', ('nvram',), system_os='DOS')

    def test_build_config_escapes_paths(self):
        out = '/tmp/a&b "c" <d>'
        text = spflash_dump.build_config('/pk&g/"x"/flash.xml', out, '/l&"og', ('nvram',), system_os='WINDOWS')
        root = ElementTree.fromstring(text.encode())
        self.assertEqual(root.find('general/connect-args/flash-xml').text, '/pk&g/"x"/flash.xml')
        self.assertEqual(root.find('general/log-info').get('log_path'), '/l&"og')
        target = root.find('commands/READ-PARTITION/target-file').get('file_name')
        self.assertEqual(target, os.path.join(out, 'nvram.img'))


class PackageTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.cache = self.tmp / 'cache'

    def tearDown(self):
        self._tmp.cleanup()

    def test_inspect_package_zip_extracts_only_needed(self):
        zpath = self.tmp / 'iode-7.10-20261127-brax3-spflash.zip'
        root = make_zip(zpath)
        digest = hashlib.sha256(zpath.read_bytes()).hexdigest()
        (self.tmp / (zpath.name + '.sha256')).write_text(f'{digest}  {zpath.name}\n')
        info = spflash_dump.inspect_package(str(zpath), str(self.cache))
        base = self.cache / digest[:16]
        self.assertEqual(Path(info['flash_xml']), base / root / 'download_agent' / 'flash.xml')
        self.assertEqual(Path(info['scatter']), base / root / 'MT6835_Android_scatter.xml')
        self.assertTrue((base / root / 'download_agent' / 'DA_BR.bin').is_file())
        self.assertFalse((base / root / 'super.img').exists())
        self.assertEqual({k: info['partitions'][k] for k in SIZES}, SIZES)
        self.assertEqual(info['package_name'], 'iode-7.10-20261127-brax3-spflash')
        self.assertEqual(info['os_hint'], 'iodeos')
        self.assertIs(info['verified'], True)
        # A second call reuses the cache.
        marker = base / root / 'download_agent' / 'DA_BR.bin'
        os.utime(marker, (1, 1))
        again = spflash_dump.inspect_package(str(zpath), str(self.cache))
        self.assertEqual(again['flash_xml'], info['flash_xml'])
        self.assertEqual(marker.stat().st_mtime, 1)

    def test_concurrent_inspect_into_the_same_cache_folder(self):
        # Two inspections of one zip both extract; the one that loses the rename uses the winner's folder.
        zpath = self.tmp / 'iode-7.10-20261127-brax3-spflash.zip'
        make_zip(zpath)
        real_replace = os.replace
        raced = []

        def racing(src, dst):
            if not raced:
                raced.append(dst)
                spflash_dump._extract(zpath, dst)  # the other inspection finishes first
            return real_replace(src, dst)
        with mock.patch.object(spflash_dump.os, 'replace', side_effect=racing):
            info = spflash_dump.inspect_package(str(zpath), str(self.cache))
        self.assertTrue(raced)
        self.assertTrue(Path(info['flash_xml']).is_file())
        self.assertEqual([p.name for p in self.cache.iterdir()], [Path(raced[0]).name])  # no temp folder left

    def test_failed_cache_rename_without_a_finished_folder_raises(self):
        zpath = self.tmp / 'iode-7.10-20261127-brax3-spflash.zip'
        make_zip(zpath)
        with mock.patch.object(spflash_dump.os, 'replace', side_effect=OSError('disk full')):
            with self.assertRaisesRegex(OSError, 'disk full'):
                spflash_dump.inspect_package(str(zpath), str(self.cache))
        self.assertEqual(list(self.cache.iterdir()), [])

        def broken_winner(src, dst):
            Path(dst).mkdir()  # a folder appeared, but it is not a usable package
            raise OSError('exists')
        with mock.patch.object(spflash_dump.os, 'replace', side_effect=broken_winner):
            with self.assertRaisesRegex(ValueError, 'not an SP Flash package'):
                spflash_dump.inspect_package(str(zpath), str(self.cache))

    def test_inspect_package_md5_sidecar_and_none(self):
        zpath = self.tmp / 'ubuntu-touch-brax3-spflash.zip'
        make_zip(zpath)
        info = spflash_dump.inspect_package(str(zpath), str(self.cache))
        self.assertIsNone(info['verified'])
        self.assertEqual(info['os_hint'], 'ubuntu-touch')
        md5 = hashlib.md5(zpath.read_bytes()).hexdigest()
        (self.tmp / (zpath.name + '.md5')).write_text(md5 + '\n')
        self.assertIs(spflash_dump.inspect_package(str(zpath), str(self.cache))['verified'], True)

    def test_inspect_package_sidecar_mismatch_refuses(self):
        zpath = self.tmp / 'pkg.zip'
        make_zip(zpath)
        (self.tmp / 'pkg.zip.sha256').write_text('0' * 64 + '  pkg.zip\n')
        with self.assertRaisesRegex(ValueError, '(?i)checksum'):
            spflash_dump.inspect_package(str(zpath), str(self.cache))
        self.assertFalse(self.cache.exists() and any(self.cache.iterdir()))

    def test_inspect_package_missing_partition_refuses(self):
        zpath = self.tmp / 'pkg.zip'
        make_zip(zpath, sizes={k: v for k, v in SIZES.items() if k != 'persist'})
        with self.assertRaisesRegex(ValueError, 'persist'):
            spflash_dump.inspect_package(str(zpath), str(self.cache))

    def test_inspect_package_rejects_traversal(self):
        for evil in ('../evil/download_agent/x.bin', 'pkg/download_agent/../../../evil_Android_scatter.xml',
                     '/abs/download_agent/x.bin'):
            zpath = self.tmp / 'evil.zip'
            make_zip(zpath, extra=[(evil, b'x')])
            with self.assertRaises(ValueError, msg=evil):
                spflash_dump.inspect_package(str(zpath), str(self.cache))
        self.assertFalse((self.tmp / 'evil').exists())

    def test_user_data_is_never_readable(self):
        flash_xml = spflash_dump.BUILTIN_DIR / 'download_agent' / 'flash.xml'
        out, logs = self.tmp / 'out', self.tmp / 'logs'
        out.mkdir()
        logs.mkdir()
        with self.assertRaisesRegex(ValueError, 'cannot be read: userdata'):
            spflash_dump.build_config(flash_xml, str(out), str(logs), ['boot_a', 'userdata'], system_os='LINUX',
                                      allowed=('boot_a', 'userdata'))
        config = spflash_dump.build_config(flash_xml, str(out), str(logs), ['boot_a'], system_os='LINUX',
                                           allowed=('boot_a',))
        path = self.tmp / 'config.xml'
        path.write_text(config)
        self.assertEqual(spflash_dump._validate_config(path, out, flash_xml, logs, ('boot_a',)), 1)
        with self.assertRaisesRegex(DumpError, 'not on the allow-list'):
            spflash_dump._validate_config(path, out, flash_xml, logs)  # the factory allow-list
        path.write_text(config.replace('boot_a', 'userdata'))
        with self.assertRaisesRegex(DumpError, 'not on the allow-list'):
            spflash_dump._validate_config(path, out, flash_xml, logs, ('boot_a', 'userdata'))

    def test_builtin_package_matches_its_checksums(self):
        info = spflash_dump.builtin_package()
        self.assertEqual((info['verified'], info['os_hint'], info['package_name']),
                         (True, None, spflash_dump.BUILTIN_NAME))
        self.assertEqual({name: info['partitions'][name] for name in spflash_dump.FACTORY_PARTITIONS},
                         {'proinfo': 0x300000, 'nvcfg': 0x2000000, 'nvdata': 0x4000000, 'nvram': 0x4000000,
                          'protect1': 0x800000, 'protect2': 0x800000, 'persist': 0x32f8000})
        flash_xml = Path(info['flash_xml'])
        self.assertEqual(flash_xml, spflash_dump.BUILTIN_DIR / 'download_agent' / 'flash.xml')
        self.assertEqual(Path(info['scatter']), spflash_dump.BUILTIN_DIR / 'MT6835_Android_scatter.xml')
        self.assertTrue((flash_xml.parent / 'DA_BR.bin').is_file())

    def test_builtin_package_refuses_missing_or_damaged_files(self):
        copy = self.tmp / 'builtin'
        shutil.copytree(spflash_dump.BUILTIN_DIR, copy)
        (copy / 'MT6835_Android_scatter.xml').write_text('<scatter/>')
        with self.assertRaisesRegex(ValueError, r'damaged \(MT6835_Android_scatter.xml\)'):
            spflash_dump.builtin_package(copy)
        (copy / 'download_agent' / 'DA_BR.bin').unlink()
        with self.assertRaisesRegex(ValueError, r'missing \(download_agent/DA_BR.bin\)'):
            spflash_dump.builtin_package(copy)

    def test_inspect_package_folder(self):
        zpath = self.tmp / 'pkg.zip'
        root = make_zip(zpath)
        with zipfile.ZipFile(zpath) as z:
            z.extractall(self.tmp / 'x')
        for path in (self.tmp / 'x', self.tmp / 'x' / root):
            info = spflash_dump.inspect_package(str(path), str(self.cache))
            self.assertEqual(Path(info['flash_xml']), self.tmp / 'x' / root / 'download_agent' / 'flash.xml')
            self.assertIsNone(info['verified'])
            self.assertEqual(info['package_name'], root)
        with self.assertRaises(ValueError):
            spflash_dump.inspect_package(str(self.tmp / 'nothing'), str(self.cache))


class VerifyAndFindTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_verify_outputs(self):
        (self.tmp / 'nvram.img').write_bytes(b'a' * 10)
        (self.tmp / 'proinfo.img').write_bytes(b'b' * 4)
        result = spflash_dump.verify_outputs(str(self.tmp), {'nvram': 10, 'proinfo': 4})
        self.assertEqual(result['nvram'], {'size': 10, 'sha256': hashlib.sha256(b'a' * 10).hexdigest()})
        self.assertEqual(result['proinfo']['size'], 4)

    def test_verify_outputs_size_mismatch(self):
        (self.tmp / 'nvram.img').write_bytes(b'a' * 9)
        with self.assertRaisesRegex(DumpError, 'nvram'):
            spflash_dump.verify_outputs(str(self.tmp), {'nvram': 10})
        with self.assertRaisesRegex(DumpError, 'proinfo'):
            spflash_dump.verify_outputs(str(self.tmp), {'proinfo': 4})

    def test_find_tool_folder_and_file(self):
        name = 'SPFlashToolV6.exe' if os.name == 'nt' else 'SPFlashToolV6.sh'
        folder = self.tmp / 'SP_Flash_Tool_v6.2228_Linux'
        folder.mkdir()
        tool = folder / name
        tool.write_text('#!/bin/sh\n')
        self.assertEqual(spflash_dump.find_tool(str(folder)), str(tool))
        self.assertEqual(spflash_dump.find_tool(str(tool)), str(tool))
        self.assertIsNone(spflash_dump.find_tool(str(self.tmp / 'missing')))
        other = self.tmp / 'notes.txt'
        other.write_text('x')
        self.assertIsNone(spflash_dump.find_tool(str(other)))

    def test_find_tool_searches_known_places(self):
        name = 'SPFlashToolV6.exe' if os.name == 'nt' else 'SPFlashToolV6.sh'
        home = self.tmp / 'home'
        data = self.tmp / 'data'
        self.assertIsNone(spflash_dump.find_tool('', data_root=str(data), home=str(home)))
        tool = data / 'tools' / 'spflash' / name.lower()
        tool.parent.mkdir(parents=True)
        tool.write_text('x')
        self.assertEqual(spflash_dump.find_tool('', data_root=str(data), home=str(home)), str(tool))
        first = home / 'Programs' / 'SP_Flash_Tool_v6' / name
        first.parent.mkdir(parents=True)
        first.write_text('x')
        self.assertEqual(spflash_dump.find_tool('', data_root=str(data), home=str(home)), str(first))

    def test_find_tool_searches_only_home_and_data_root(self):
        home = self.tmp / 'home'
        data = self.tmp / 'data'
        for folder in (home / 'Programs' / 'a', home / 'SP_Flash_Tool_x', home / 'other',
                       data / 'tools' / 'b', self.tmp / 'SP_Flash_Tool_shared'):
            folder.mkdir(parents=True)
        searched = spflash_dump._search_folders(home, data)
        self.assertEqual(searched, [home / 'Programs' / 'a', home / 'SP_Flash_Tool_x', data / 'tools' / 'b'])
        self.assertEqual(spflash_dump._search_folders(home, None),
                         [home / 'Programs' / 'a', home / 'SP_Flash_Tool_x'])

    def test_find_tool_windows_user_places(self):
        home = self.tmp / 'home'
        local = home / 'AppData' / 'Local'
        elsewhere = self.tmp / 'shared'
        for folder in (local / 'Programs' / 'SP_Flash_Tool_v6', home / 'Downloads' / 'SP_Flash_Tool_v6.2228',
                       home / 'Downloads' / 'other', elsewhere / 'Programs' / 'x'):
            folder.mkdir(parents=True)
        expected = [local / 'Programs' / 'SP_Flash_Tool_v6', home / 'Downloads' / 'SP_Flash_Tool_v6.2228']
        with mock.patch.dict(os.environ, {'LOCALAPPDATA': str(local)}):
            self.assertEqual(spflash_dump._search_folders(home, None, windows=True), expected)
            self.assertEqual(spflash_dump._search_folders(home, None, windows=False), [])
        # A LOCALAPPDATA outside the user's home is not searched; the home's own AppData\Local is.
        with mock.patch.dict(os.environ, {'LOCALAPPDATA': str(elsewhere)}):
            self.assertEqual(spflash_dump._search_folders(home, None, windows=True), expected)
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(spflash_dump._search_folders(home, None, windows=True), expected)


FAKE_TOOL = textwrap.dedent('''\
    import os, subprocess, sys, time
    mode = sys.argv[1]
    log = None
    if mode in ("logonly", "both"):
        # As SP Flash Tool V6 does: its own log in a SP_FT_V6_<command>_<time> folder under log_path.
        folder = os.path.join(sys.argv[2], "SP_FT_V6_Dump_12-09-2026-04-34-02")
        os.makedirs(folder)
        log = open(os.path.join(folder, "QT_FLASH_TOOL_V6.log"), "w", newline="")
    def say(line):
        if log:
            log.write("12/09/2026 04:34:28.498 SPFlashToolV6[9444][13000][D]: X::y(): " + line + "(X.cpp,1)\\r\\n")
            log.flush()
        if mode != "logonly":
            print(line, flush=True)
    if mode == "logonly":
        print("QObject::connect: signal not found in QThread", flush=True)
    say("validating XML schema...")
    say("XML schema validation passed!")
    say("QObject::connect: signal not found in QThread")
    if mode == "silent":
        time.sleep(60)
        sys.exit(0)
    if mode == "cancel":
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        with open(sys.argv[2], "w") as f:
            f.write(str(child.pid))
        say("scan device START.")
        time.sleep(60)
    say("scan device START.")
    say("connect brom START, connection options: ,\\tauth file: ,\\tcert file: .")
    say("connect brom successed.")
    say("13% of DA data has been sent(about 64.00K)")
    say("enter DA mode successed.")
    count = 5 if mode == "short" else 7
    for n in range(count):
        for pct in (6, 50, 100):
            say(f"{pct}% of data readback to PC(about {pct * 0.03:.2f}M)")
        say("CMD:READ-PARTITION command execute successed.")
    say("CMD:REBOOT command execute successed.")
    say("All command exec done!")
    sys.stdout.write("\\nLogger deinited.")
    sys.stdout.flush()
    sys.exit(3 if mode == "fail" else 0)
    ''')


class _Recorder(list):
    """A list whose append also notes the call in a shared event list."""

    def __init__(self, events, name):
        super().__init__()
        self._events, self._name = events, name

    def append(self, value):
        self._events.append((self._name, value))
        super().append(value)


class RunDumpTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.fake = self.tmp / 'fake_tool.py'
        self.fake.write_text(FAKE_TOOL)
        self.tool = self.tmp / 'SPFlashToolV6.sh'
        self.tool.write_text('#!/bin/sh\nexit 99\n')
        self.flash_xml = self.tmp / 'pkg' / 'download_agent' / 'flash.xml'
        self.flash_xml.parent.mkdir(parents=True)
        self.flash_xml.write_text(FLASH_XML)
        self.config = self.tmp / 'config.xml'
        self.config.write_text(spflash_dump.build_config(
            str(self.flash_xml), str(self.tmp / 'img'), str(self.tmp / 'logs'),
            FACTORY_PARTITIONS, system_os='LINUX'))
        self.progress, self.done, self.started, self.argvs = [], [], [], []

    def tearDown(self):
        self._tmp.cleanup()

    def popen(self, *mode):
        def launch(argv, **kwargs):
            self.argvs.append((argv, kwargs))
            return subprocess.Popen([sys.executable, str(self.fake), *mode], **kwargs)
        return launch

    def run_dump(self, *mode, should_cancel=lambda: False, **kwargs):
        return spflash_dump.run_dump(
            str(self.tool), str(self.config), on_progress=self.progress.append,
            on_partition_done=self.done.append, should_cancel=should_cancel,
            on_started=lambda: self.started.append(time.monotonic()), popen=self.popen(*mode),
            out_dir=kwargs.pop('out_dir', str(self.tmp / 'img')),
            flash_xml=kwargs.pop('flash_xml', str(self.flash_xml)),
            log_dir=kwargs.pop('log_dir', str(self.tmp / 'logs')), **kwargs)

    def assert_refused(self, text, why=''):
        self.config.write_text(text)
        self.argvs.clear()
        with self.assertRaises(DumpError, msg=why) as caught:
            self.run_dump('ok')
        self.assertNotIsInstance(caught.exception, DumpCancelled)
        self.assertEqual(self.argvs, [], why)

    def test_run_dump_refuses_bad_structure(self):
        good = self.config.read_text()
        read = '<READ-PARTITION version="1.0" partition="nvram"><target-file version="1.0" ' \
               f'file_type="LOCAL_FILE" file_name="{self.tmp / "img" / "nvram.img"}"/></READ-PARTITION>'
        cases = {
            'second commands': good.replace('</cflashtool-config>', '<commands><REBOOT version="1.0" '
                                            'action="COLD-RESET"/></commands></cflashtool-config>'),
            'command at root': good.replace('</cflashtool-config>',
                                            '<ERASE-PARTITION version="1.0" partition="nvram"/></cflashtool-config>'),
            'command in general': good.replace('</general>', '<FORMAT version="1.0"/></general>'),
            'commands in general': good.replace('</general>', '<commands/></general>'),
            'command in connect-args': good.replace('<auth-file>', '<WRITE-EFUSE/><auth-file>'),
            'child in log-info': good.replace('clean_hours="0"/>', 'clean_hours="0"><commands/></log-info>'),
            'nested command': good.replace('</READ-PARTITION>', '<ERASE-PARTITION/></READ-PARTITION>', 1),
            'outside out_dir (..)': good.replace(str(self.tmp / 'img' / 'proinfo.img'),
                                                 str(self.tmp / 'img' / '..' / 'proinfo.img')),
            'outside out_dir (relative)': good.replace(str(self.tmp / 'img' / 'proinfo.img'), '../proinfo.img'),
            'outside out_dir (absolute)': good.replace(str(self.tmp / 'img' / 'proinfo.img'), '/etc/proinfo.img'),
            'wrong basename': good.replace(str(self.tmp / 'img' / 'proinfo.img'), str(self.tmp / 'img' / 'x.img')),
            'reboot action': good.replace('COLD-RESET', 'WARM-RESET'),
            'reboot child': good.replace('action="COLD-RESET"/>', 'action="COLD-RESET"><x/></REBOOT>'),
            'command after reboot': good.replace('</commands>', read + '</commands>'),
            'no reboot': good.replace('<REBOOT version="1.0" action="COLD-RESET"/>', ''),
            'only reboot': re.sub(r'<READ-PARTITION.*?</READ-PARTITION>\n', '', good),
            'not allow-listed': good.replace('partition="proinfo"', 'partition="preloader"'),
            'duplicate partition': good.replace('<REBOOT', read + '<REBOOT'),
            'extra read attribute': good.replace('partition="proinfo"', 'partition="proinfo" offset="0"'),
            'extra target attribute': good.replace('file_type="LOCAL_FILE"', 'file_type="LOCAL_FILE" x="1"', 1),
            'file type': good.replace('file_type="LOCAL_FILE"', 'file_type="REMOTE"', 1),
            'extra reboot attribute': good.replace('action="COLD-RESET"', 'action="COLD-RESET" x="1"'),
            'two targets': good.replace('</READ-PARTITION>', '<target-file version="1.0" file_type="LOCAL_FILE" '
                                        f'file_name="{self.tmp / "img" / "proinfo.img"}"/></READ-PARTITION>', 1),
            'wrong root': good.replace('cflashtool-config', 'other-config'),
        }
        for why, text in cases.items():
            self.assertNotEqual(text, good, why)
            self.assert_refused(text, why)
        self.config.write_text(good)
        with self.assertRaises(DumpError):
            self.run_dump('ok', out_dir=str(self.tmp / 'elsewhere'))

    def test_run_dump_refuses_bad_general(self):
        good = self.config.read_text()
        flash = str(self.flash_xml)
        other = self.tmp / 'other' / 'flash.xml'
        other.parent.mkdir()
        other.write_text(FLASH_XML)
        logs = str(self.tmp / 'logs')
        cases = {
            'da-file': good.replace('<cert-file></cert-file>', '<cert-file></cert-file><da-file></da-file>'),
            'flash-xml elsewhere': good.replace(flash, str(other)),
            'flash-xml missing file': good.replace(flash, str(self.tmp / 'nope.xml')),
            'auth-file not empty': good.replace('<auth-file></auth-file>', '<auth-file>/x/auth</auth-file>'),
            'cert-file not empty': good.replace('<cert-file></cert-file>', '<cert-file>c</cert-file>'),
            'connect-args order': good.replace('<auth-file></auth-file><cert-file></cert-file>',
                                               '<cert-file></cert-file><auth-file></auth-file>'),
            'general order': good.replace('<log-info', '<x').replace(
                '<runtime-parameter', '<log-info').replace('<x', '<runtime-parameter'),
            'missing log-info': re.sub(r'<log-info[^>]*/>', '', good),
            'wrong log_path': good.replace(f'log_path="{logs}"', f'log_path="{self.tmp / "elsewhere"}"'),
            'clean_hours': good.replace('clean_hours="0"', 'clean_hours="24"'),
            'text in log-info': good.replace('clean_hours="0"/>', 'clean_hours="0">x</log-info>'),
            'text in general': good.replace('<general>', '<general>hello'),
            'text in commands': good.replace('<commands>', '<commands>hello'),
            'system_os': good.replace('system_os="LINUX"', 'system_os="MACOS"'),
            'da_log_level': good.replace('da_log_level="INFO"', 'da_log_level="TRACE"'),
            'battery_status': good.replace('battery_status="2"', 'battery_status="3"'),
            'log_channel': good.replace('log_channel="UART"', 'log_channel="JTAG"'),
            'checksum_level': good.replace('checksum_level="1"', 'checksum_level="3"'),
            'initialize_dram': good.replace('initialize_dram="YES"', 'initialize_dram="MAYBE"'),
            'timeout_ms': good.replace('timeout_ms="180000"', 'timeout_ms="1e9"'),
            'com_port_name': good.replace('com_port_name=""', 'com_port_name="COM3"'),
            'baud_rate': good.replace('baud_rate=""', 'baud_rate="921600"'),
            'com_port_type': good.replace('com_port_type="USB-PCIE"', 'com_port_type="UART"'),
            'conn_stage': good.replace('conn_stage="2nd DA"', 'conn_stage="BROM"'),
            'extra connect-args attr': good.replace('conn_stage="2nd DA"', 'conn_stage="2nd DA" x="1"'),
            'extra runtime attr': good.replace('initialize_dram="YES"', 'initialize_dram="YES" x="1"'),
            'extra log-info attr': good.replace('clean_hours="0"', 'clean_hours="0" x="1"'),
            'extra flash-xml attr': good.replace('<flash-xml>', '<flash-xml x="1">'),
            'extra general attr': good.replace('<general>', '<general x="1">'),
            'extra root attr': good.replace('<cflashtool-config version="1.0">',
                                            '<cflashtool-config version="1.0" x="1">'),
        }
        for why, text in cases.items():
            self.assertNotEqual(text, good, why)
            self.assert_refused(text, why)
        self.config.write_text(good)
        for kwargs in ({'flash_xml': str(other)}, {'log_dir': str(self.tmp / 'elsewhere')}):
            with self.assertRaises(DumpError, msg=kwargs):
                self.run_dump('ok', **kwargs)

    def test_is_connected(self):
        yes = ('connect brom successed.', 'Connect BROM successed', 'connect da success',
               'device connect: success')
        no = ('connect brom START, connection options: ,', 'QObject::connect: signal not found in QThread',
              'disconnect success', 'connect unsuccessful', 'reconnected successfully', 'connection success',
              'enter DA mode successed.')
        for line in yes:
            self.assertTrue(spflash_dump._is_connected(line), line)
        for line in no:
            self.assertFalse(spflash_dump._is_connected(line), line)

    def test_run_dump_happy(self):
        self.assertIsNone(self.run_dump('ok', connect_timeout=20, total_timeout=60))
        self.assertEqual(self.done, list(range(7)))
        self.assertEqual(self.progress[:3], [6, 50, 100])
        self.assertEqual(len(self.progress), 21)
        self.assertEqual(len(self.started), 1)
        argv, kwargs = self.argvs[0]
        self.assertEqual(argv, ['sh', str(self.tool), '-i', str(self.config)])
        self.assertEqual(kwargs['cwd'], str(self.tmp))
        self.assertNotIn('shell', kwargs)
        if os.name != 'nt':
            self.assertTrue(kwargs['start_new_session'])

    def test_run_dump_follows_the_tool_log_when_stdout_is_silent(self):
        # SPFlashToolV6.exe on Windows is a GUI program: its console mode writes only its own log.
        logs = self.tmp / 'logs'
        logs.mkdir()
        connected = []
        self.assertIsNone(self.run_dump('logonly', str(logs), connect_timeout=20, total_timeout=60,
                                        on_connected=lambda: connected.append(True)))
        self.assertEqual(self.done, list(range(7)))
        self.assertEqual(len(self.progress), 21)
        self.assertEqual(connected, [True])

    def test_run_dump_counts_a_tool_that_writes_stdout_and_its_log_once(self):
        logs = self.tmp / 'logs'
        logs.mkdir()
        self.assertIsNone(self.run_dump('both', str(logs), connect_timeout=20, total_timeout=60))
        self.assertEqual(self.done, list(range(7)))
        self.assertEqual(len(self.progress), 21)

    def test_follow_tool_log_reads_to_the_end_once_the_tool_exits(self):
        folder = self.tmp / 'logs' / 'SP_FT_V6_Dump_x'
        folder.mkdir(parents=True)
        (folder / 'QT_FLASH_TOOL_V6.log').write_bytes(b'one\r\ntwo\r\nlast without newline')

        class Exited:
            def poll(self):
                return 0
        got = []
        spflash_dump._follow_tool_log(self.tmp / 'logs', Exited(), got.append, poll=0)
        self.assertEqual(got, ['one', 'two', 'last without newline'])
        got.clear()
        spflash_dump._follow_tool_log(self.tmp / 'missing', Exited(), got.append, poll=0)
        self.assertEqual(got, [])

    def test_run_dump_reports_connection_once(self):
        # on_connected runs once, on the caller's thread, at the first connect line, before any progress.
        events = []
        caller = threading.get_ident()
        self.progress = _Recorder(events, 'progress')
        self.run_dump('ok', connect_timeout=20, total_timeout=60,
                      on_connected=lambda: events.append(('connected', threading.get_ident())))
        connected = [e for e in events if e[0] == 'connected']
        self.assertEqual(connected, [('connected', caller)])
        self.assertEqual(events[0][0], 'connected')

    def test_run_dump_nonzero_exit(self):
        with self.assertRaisesRegex(DumpError, '3'):
            self.run_dump('fail', connect_timeout=20, total_timeout=60)

    def test_run_dump_partition_count_mismatch(self):
        with self.assertRaisesRegex(DumpError, '5'):
            self.run_dump('short', connect_timeout=20, total_timeout=60)

    def test_run_dump_connect_timeout(self):
        start = time.monotonic()
        with self.assertRaisesRegex(DumpError, '(?i)download mode|connect') as caught:
            self.run_dump('silent', connect_timeout=1, total_timeout=60)
        self.assertNotIsInstance(caught.exception, DumpCancelled)
        self.assertLess(time.monotonic() - start, 15)

    def test_run_dump_total_timeout(self):
        with self.assertRaisesRegex(DumpError, 'did not finish'):
            self.run_dump('cancel', str(self.tmp / 'pid'), connect_timeout=60, total_timeout=1)

    @unittest.skipIf(os.name == 'nt', 'process groups are POSIX')
    def test_run_dump_cancel_kills(self):
        pid_file = self.tmp / 'child.pid'
        cancel = threading.Event()

        def should_cancel():
            if pid_file.exists() and pid_file.read_text():
                cancel.set()
            return cancel.is_set()

        with self.assertRaises(DumpCancelled):
            self.run_dump('cancel', str(pid_file), should_cancel=should_cancel,
                          connect_timeout=60, total_timeout=60)
        child = int(pid_file.read_text())
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            try:
                os.kill(child, 0)
            except ProcessLookupError:
                break
            time.sleep(0.05)
        else:
            self.fail('the tool\'s child process is still running')

    def test_run_dump_refuses_writing_config(self):
        self.config.write_text(self.config.read_text().replace(
            '<REBOOT', '<ERASE-PARTITION version="1.0" partition="nvram"/><REBOOT'))
        with self.assertRaisesRegex(DumpError, '(?i)read-only|ERASE'):
            self.run_dump('ok')
        self.assertEqual(self.argvs, [])

    def test_command_for_tool(self):
        self.assertEqual(spflash_dump.tool_command('/t/SPFlashToolV6.sh', '/c.xml'),
                         ['sh', '/t/SPFlashToolV6.sh', '-i', '/c.xml'])
        self.assertEqual(spflash_dump.tool_command('C:/t/SPFlashToolV6.exe', 'C:/c.xml'),
                         ['C:/t/SPFlashToolV6.exe', '-i', 'C:/c.xml'])


if __name__ == '__main__':
    unittest.main()
