# iodéOS ADB identity backup and SP Flash factory-partition dump: implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: use superpowers:subagent-driven-development. Steps use checkboxes (`- [ ]`).

**Goal:** On iodéOS BraX3 phones, which have no META mode, back up the identity (serial, IMEI 1/2, Bluetooth MAC) through ADB. On any supported BraX3, back up the factory partitions (nvram, nvdata, nvcfg, protect1, protect2, proinfo, persist) read-only with the vendor SP Flash Tool, and decode the factory Wi‑Fi/BT MAC from the dump.

**Architecture:**
- Two new engine modules with no app imports:
  - `brax_snwriter/adb_identity.py`: ADB identity read.
  - `brax_snwriter/spflash_dump.py`: locates SP Flash, inspects packages, builds the read-only console config, runs the tool, parses progress and verifies outputs.
- A small pure-Python ext4 reader, `brax_snwriter/ext4_read.py`, plus `nv_macs.py` to decode MACs from the `nvdata` image.
- The app gets an ADB backup path inside `RecordsService` and a new read-only job, `records.dump`. Settings gain `spflash`. The Api gains package and tool helpers. UI work covers the Backup screen (dump card and record kinds), the Identity screen (read-only iodéOS view) and Settings (SP Flash path).

**Tech stack:** Python 3.12 stdlib only for the new engine code. Same Preact+htm UI and unittest suite as M1.

**Spec:** the user's instructions of 2026-12-03 in this session, plus the M1 design brief `docs/design/claude-design-prompt.md`.
1. "for devices with iodéOS: no META mode for now, it doesn't support it. Read all the IMEI, serial and MAC with ADB, plus dump the images with SP Flash."
2. Scope: both in this PR (release-0.1.0-beta).
3. Partitions: the factory/identity set.
4. Tool: the vendor SP Flash Tool.

## Hardware facts (verified 2026-12-03 on BraX320250600001, iodéOS 7.10, fingerprint build 130, locked, green)

**ADB, shell uid 2000, no root:**
- `ro.serialno` gives the serial (mixed case).
- `service call iphonesubinfo 4 i32 <slot> s16 com.android.shell` gives the IMEI for slot 0 and slot 1. The parcel is a UTF‑16 string of 15 digits, and both IMEIs are Luhn-valid. Transaction 4 is `getDeviceIdForPhone` on this Android 16 build, so it is pinned to the iodéOS profile.
- `settings get secure bluetooth_address` gives the BT MAC.
- The factory Wi‑Fi MAC can't be read: the sysfs read is denied and the netdev address is randomised.

**SP Flash Tool v6.2228 Linux:** `SPFlashToolV6.sh -i config.xml` with a `cflashtool-config` containing only `READ-PARTITION` commands plus `<REBOOT action="COLD-RESET"/>`, with `conn_stage="2nd DA"` and `com_port_type="USB-PCIE"`.
1. Start the tool.
2. About 6 s later, run `adb reboot`.
3. The tool logs `connect brom successed.`, reads all 7 partitions in about 60 s and exits 0.
4. The phone reboots to normal and verified boot stays green.

Progress lines look like `NN% of data readback to PC(about X.XXM)`. Each partition ends with `CMD:READ-PARTITION command execute successed.` and the reboot with `CMD:REBOOT command execute successed.`. The flash xml is `<package>/download_agent/flash.xml`, which references `DA_BR.bin` and `../MT6835_Android_scatter.xml`.

**Partition sizes in the iodéOS 7.10 scatter:**

| Partition | Size |
|---|---|
| nvram | 0x4000000 |
| nvdata | 0x4000000 |
| nvcfg | 0x2000000 |
| protect1 | 0x800000 |
| protect2 | 0x800000 |
| proinfo | 0x300000 |
| persist | 0x32f8000 |

The dumped files have exactly these sizes.

**Contents of the dump:** nvdata, nvcfg, protect1, protect2 and persist are ext4. In nvdata:
- `/APCFG/APRDEB/BT_Addr` holds the BT MAC in bytes 0..5, which match the ADB value.
- `/APCFG/APRDEB/WIFI` holds the factory Wi‑Fi MAC in bytes 4..9 (header `02 01 03 00`).
- The IMEI files in `/md/NVRAM/NVD_IMEI` are encrypted and are not decoded.

## Global Constraints
- **Never write to the phone.** No write, erase, format, efuse or FLASH-ALL element may ever appear in a generated SP Flash config. A test asserts that the config's command children are exactly `READ-PARTITION`×N plus one `REBOOT`.
- **Partition allow-list:** `('proinfo','nvcfg','nvdata','nvram','protect1','protect2','persist')`. Anything else is refused.
- **Subprocesses** use argument lists, never `shell=True`. On Windows they use `platform_support.NO_WINDOW`. Paths that go into the XML are escaped with `xml.sax.saxutils.quoteattr`/`escape`.
- **Output is write-once:** `<data_root>/dumps/<new_record_path>`, folder mode 0o700, files written exclusively.
  - `manifest.json`: serial, fingerprint, profile, package path and its sha256 status, tool path, partitions with `{size, sha256}`, `macs`, started/finished UTC times.
  - `manifest.sha256`.
- **Identity snapshots from ADB** go in `<data_root>/snapshots/` as `snapshot.json` + `snapshot.sha256`, with the shape `{"serial", "fingerprint", "profile", "source": "adb", "values": {"imei1", "imei2", "bt_mac"}}`. Saved with `advanced_records.save_snapshot`.
- **Masking:** IMEIs and MACs never go into the activity log unmasked. Log only the last 4 digits of an IMEI and the last byte of a MAC. Full values live only in the record files and in UI result payloads.
- **Restore is out of scope:**
  - A dump is never written back.
  - An iodéOS ADB backup can't be restored (no META). `restore_plan` refuses with "Restore is not available on iodéOS: it has no service mode."
  - IMEI writing on iodéOS stays off (`IODEOS.operations` remains empty).
- **Unverified packages are allowed with a warning:** if a `.sha256` or `.md5` sidecar exists next to a chosen zip, it is checked, and a mismatch refuses. With no sidecar the dump goes ahead, but the result has `package_verified: false` and a warning is logged.
- **Copy:**
  - The dump step is called "Factory partitions backup".
  - Steps: `('Prepare SP Flash Tool','Restart to download mode','Read partitions','Verify & save','Back to normal')`.
- **Versions:** Python 3.12 stdlib only for the new modules; no new dependencies.

## Review Focus
1. **SP Flash never connects** (wrong tool path, missing MTK driver or udev rule, phone not restarted):
   - The job ends after a timeout (default 180 s for connection, plus 600 s overall).
   - The tool process is killed.
   - The message explains how to check the tool, the driver and the cable and to restart the phone, and the job is marked failed. No recovery lock is set (read-only).
2. **Tool exits 0 but a file is missing or the wrong size:** the job fails and nothing is saved as a verified dump.
3. **Package doesn't match the phone's OS or has no required partition:** a missing partition refuses before any reboot. An OS mismatch, judged by the package file name (`iode-` vs `ubuntutouchos-`) against the device profile, only warns.
4. **iodéOS with an unexpected Android build:** fails closed. `adb_identity` refuses unless `profiles.IODEOS.matches(fingerprint)`, and it checks Luhn on both IMEIs and the MAC format.
5. **Cancel during the read:** the tool is killed and the hint "hold Power for 10–15 s to restart the phone" is shown. A partial folder is never marked verified.

---

### Task 1: Engine: ADB identity read, ext4 reader and NV MAC decode
**Files:**
- Create: `brax_snwriter/adb_identity.py`, `brax_snwriter/ext4_read.py`, `brax_snwriter/nv_macs.py`
- Test: `tests/test_adb_identity.py`, `tests/test_ext4_read.py`

**Interfaces (produces):**
- `adb_identity.parse_parcel_string(text: str) -> str | None`: decodes `service call` output (a `Result: Parcel(...)` hex dump) into the string, or None for an empty or exception parcel. The leading status word must be `00000000`. A status like `fffffffe` raises ValueError with the decoded exception text.
- `adb_identity.read_identity(adb: str, serial: str, *, runner=subprocess.run) -> dict`, returning `{'serial','fingerprint','imei1','imei2','bt_mac'}`.
  - Validates the serial with `discovery.validate_device_serial`.
  - Requires `ro.serialno == serial` and `profiles.IODEOS.matches(ro.build.fingerprint)`; otherwise raises ValueError.
  - IMEIs go through `imei.validate_imei`. `imei2` may be None if slot 1 is empty.
  - `bt_mac` is uppercase `AA:BB:CC:DD:EE:FF`, or None when the value is `null` or empty.
  - Every adb call has `timeout=10`.
- `ext4_read.read_file(image_path: str, path: str) -> bytes`: a read-only reader of an ext4 image. It supports 4K/1K blocks, 64-bit and 32-bit group descriptors, extent trees (depth ≥ 0) and linear directory entries; it does not need htree hashing, a linear scan is fine. It raises FileNotFoundError for a missing path, and ValueError for a bad magic number or an unsupported feature (inline data, encrypted directory).
- `nv_macs.decode(nvdata_image: str) -> dict`: `{'wifi_mac': str|None, 'bt_mac': str|None}`.
  - WIFI: bytes 4..9 of `/APCFG/APRDEB/WIFI`.
  - BT: bytes 0..5 of `/APCFG/APRDEB/BT_Addr`.
  - All-zero or all-FF values become None.

- [ ] **Step 1: tests.**
  - `test_parse_parcel_imei`: use the real shape `"Result: Parcel(\n  0x00000000: 00000000 0000000f 00350033 00300030 '........3.5.0.0.'\n  0x00000010: ..."`, building a 15-digit test IMEI `356938035643809` and asserting the round trip.
  - `test_parse_parcel_exception_raises`.
  - `test_read_identity_happy` with a fake runner mapping argv to stdout, a mixed-case serial `BraX320250600001` and the 7.10 fingerprint from `tests/fixtures/devices/iodeos.json`.
  - `test_read_identity_refuses_unknown_fingerprint`, `test_read_identity_refuses_serial_mismatch`, `test_read_identity_rejects_bad_luhn`.
  - `test_ext4_read_file` and `test_nv_macs_decode`: build an image in a temp folder with `mkfs.ext4 -q -F -b 4096 -d <dir> img 4M` holding `APCFG/APRDEB/WIFI` (`020103000011223344AA` + zeros) and `BT_Addr` (`D83EEF0102B3` + zeros). Expect `00:11:22:33:44:AA` and `D8:3E:EF:01:02:B3`. Skip with `unittest.skipUnless(shutil.which('mkfs.ext4'))`. Add a second image with `-b 1024`, and one where a file larger than 4 blocks forces extents.
- [ ] **Step 2:** run them and confirm they fail. **Step 3:** implement. **Step 4:** run them and confirm they pass. **Step 5:** commit.

### Task 2: Engine: SP Flash runner (read-only dump)
**Files:**
- Create: `brax_snwriter/spflash_dump.py`
- Test: `tests/test_spflash_dump.py`

**Interfaces (produces):**
- `FACTORY_PARTITIONS = ('proinfo','nvcfg','nvdata','nvram','protect1','protect2','persist')`
- `find_tool(configured: str = '') -> str | None`
  - On Linux it returns the path of `SPFlashToolV6.sh` (or `flash_tool.sh` / `SPFlashToolV6`). On Windows it returns `SPFlashToolV6.exe` (or `flash_tool.exe`).
  - `configured` may be the executable or its folder.
  - With nothing configured, it also searches `~/Programs/*/`, `~/SP_Flash_Tool*/`, `<data_root>/tools/*/`, and on Windows `C:\SP_Flash_Tool*\`. Patterns are case-insensitive and the first match wins.
- `inspect_package(path: str, cache_dir: str) -> dict`
  - `path` is an spflash `.zip` or an extracted folder.
  - For a zip, it extracts only `*/download_agent/*` and `*_Android_scatter.xml` into `cache_dir/<sha256-of-zip[:16]>/`, skipping if already there. Members are checked against path traversal.
  - It verifies a `.sha256` or `.md5` sidecar if present, and a mismatch raises ValueError.
  - Returns `{'flash_xml', 'scatter', 'partitions': {name: size_int}, 'package_name', 'os_hint': 'iodeos'|'ubuntu-touch'|None, 'verified': bool|None}`.
  - Raises ValueError if any of the FACTORY_PARTITIONS is missing from the scatter.
- `build_config(flash_xml: str, out_dir: str, log_dir: str, partitions: tuple, *, system_os: str) -> str`: the XML text, exactly as in the hardware-facts section, with `timeout_ms="180000"` and `battery_status="2"`. It refuses names outside FACTORY_PARTITIONS.
- `run_dump(tool: str, config_path: str, *, on_progress, on_partition_done, should_cancel, connect_timeout=180, total_timeout=600, popen=subprocess.Popen) -> None`
  - Starts the tool (`[tool, '-i', config_path]`, or `['sh', tool, '-i', config]` for a `.sh`) with its folder as cwd.
  - Reads its output line by line on a thread.
  - Calls `on_progress(percent)` and `on_partition_done(index)`.
  - Raises `DumpError` on a non-zero exit, on a connection timeout (no `connect brom successed` / `connect` success line in time), on the total timeout, on cancellation (raising `DumpCancelled` after it kills the process), or when the number of partitions done ≠ expected.
  - Also exposes `waiting_for_device()`: a callback or event set as soon as the process has started, about 3 s after launch, so the caller knows when to send `adb reboot`.
- `verify_outputs(out_dir, partitions: dict) -> dict`: `{name: {'size', 'sha256'}}`. Raises DumpError if a file is missing or its size differs from the scatter.

- [ ] **Step 1: tests.**
  - `test_build_config_is_read_only`: parse the XML and assert that the commands' children are exactly 7×READ-PARTITION plus one REBOOT with action COLD-RESET, and that the file names fall inside out_dir.
  - `test_build_config_rejects_other_partition`.
  - `test_build_config_escapes_paths`, with a path containing `&` and `"`.
  - `test_inspect_package_zip_extracts_only_needed`, using a temp zip with download_agent, a scatter, and a large `super.img` that must not be extracted.
  - `test_inspect_package_sidecar_mismatch_refuses`; `test_inspect_package_missing_partition_refuses`; `test_inspect_package_rejects_traversal`.
  - `test_run_dump_happy`, `test_run_dump_nonzero_exit`, `test_run_dump_connect_timeout`, `test_run_dump_cancel_kills`: use a fake tool, a Python script that prints the real lines (`connect brom successed.`, progress lines, `CMD:READ-PARTITION command execute successed.` ×7, `CMD:REBOOT command execute successed.`), run via `sys.executable`.
  - `test_verify_outputs_size_mismatch`, `test_find_tool_folder_and_file`.
- [ ] **Steps 2–5:** as in Task 1.

### Task 3: App services: iodéOS ADB backup, `records.dump` job, settings and Api
**Files:**
- Modify: `brax_snwriter/app/services/records.py`, `brax_snwriter/app/settings.py` (add `"spflash": ""` to DEFAULTS), `brax_snwriter/app/api.py`, `brax_snwriter/app/services_factory.py`, `brax_snwriter/app/mock.py`
- Create: `brax_snwriter/app/services/dump.py`
- Tests: `tests/test_app_records.py`, `tests/test_app_dump.py`, `tests/test_app_api.py`, `tests/test_app_settings.py`

**Consumes:** Tasks 1 and 2. M1's `JobContext` (`step`, `log`, `progress`, `cancelled`, `awaiting_restart`, `record_dir`), `selected_device`, `monitor_paused`, `nothing_written`, `service_mode_hint`.

**Produces:**
- `records.identity_support(device)` gains `method: 'meta'|'adb'`. For the iodéOS profile (profile name `iodeos`, `adb=True`) it returns `{'supported': True, 'method': 'adb', 'operations': ['imei','serial','bt_mac'], 'restart_needed': False, 'restore_supported': False}`. For a non-ADB snapshot, `restore_supported` is True.
- `RecordsService.backup_identity` with method `adb` uses the steps `('Read identity','Save backup')`. It calls `adb_identity.read_identity(adb, serial)`, then saves the snapshot shape from Global Constraints. There is no META entry and no reboot.
- `_fields` handles `source: 'adb'` snapshots: `serial`, `imei1`, `imei2`, plus `bt_mac` labelled "Bluetooth MAC". `latest_identity` and `list` work for both shapes.
- `build_plan` refuses for `source == 'adb'` snapshots or iodéOS devices, with the exact message from Global Constraints.
- `services/dump.py`:
  - `DumpService(data_root, adb_path, spflash_path)`.
  - `support(device) -> {'supported','reason','tool','partitions','restart_needed'}`. It needs a supported device and a tool found via `spflash_dump.find_tool(settings spflash)`. `restart_needed` is `not profile.adb`.
  - `inspect_package(path)`: wraps the engine function with cache_dir `<data_root>/cache/packages`.
  - `run(ctx, device, package_path)`.
  - Job kind `records.dump` is read-only (`mutating=False`). Params: `{'package': str}`.
- The `run` sequence:
  1. Step 0: inspect the package, refusing early; warn if `os_hint` ≠ the device profile; build the config inside the new record folder.
  2. Step 1: start `run_dump` in the job thread, and once `waiting_for_device` is set, run `adb -s <serial> reboot` when the profile has ADB. Otherwise set `ctx.awaiting_restart(True)` and log "Restart the phone now: hold Power until it turns off, then it starts again." Clear the flag on the first progress.
  3. Step 2: report progress across the partitions.
  4. Step 3: run `verify_outputs`, call `nv_macs.decode(nvdata)` (a failure gives macs None plus a warning), and write manifest.json and manifest.sha256.
  5. Step 4: with ADB, wait up to 180 s for `sys.boot_completed == 1` and the same serial, and report `normal_confirmed`. Without ADB, `normal_confirmed: None`.
  - Result: `{'record_id','path','partitions','macs','package_verified','normal_confirmed'}`.
  - On `DumpCancelled`, raise `JobCancelled` after logging the power-hold hint. On `DumpError`, re-raise with the hint appended.
- `RecordsService.list()` also lists `dumps/*/manifest.json` with `kind: 'dump'`, `verified` (manifest sha256 check) and `values` set to the masked-free MACs plus the partition count.
- Api additions:
  - `dump_support()`.
  - `dump_inspect_package(path)`.
  - `pick_package()`: uses `webview.windows[0].create_file_dialog(webview.OPEN_DIALOG, file_types=('SP Flash package (*.zip)', 'All files (*.*)'))` and returns the path or None; it is unavailable in mock and tests (injectable).
  - `update_settings` accepts `spflash` (str).
  - `get_state` includes `spflash_tool` (the resolved path or None).
- Mock: fake `records.dump` (scripted progress, fake MACs `D8:3E:EF:00:00:23` / `D8:3E:EF:00:00:B3`) and a fake iodéOS ADB backup.

- [ ] **Step 1: tests.**
  - `test_iodeos_support_is_adb_backup_only`; `test_adb_backup_saves_snapshot_without_meta` (fake read_identity, assert enter_meta is not called); `test_restore_plan_refuses_adb_snapshot`.
  - `test_dump_job_happy` (fake engine: run_dump calls the callbacks, files of the right size are written; assert the manifest and its sha, `adb reboot` called after waiting_for_device, and that no recovery marker was ever written); `test_dump_job_refuses_missing_partition_before_reboot`; `test_dump_job_without_adb_sets_awaiting_restart`; `test_dump_cancel_raises_jobcancelled_with_hint`; `test_dump_job_size_mismatch_fails_not_listed_verified`.
  - `test_records_list_includes_dumps`; `test_settings_spflash_roundtrip`; `test_api_update_settings_spflash`.
- [ ] **Steps 2–5.**

### Task 4: UI: Backup dump card, record kinds, iodéOS identity view, Settings
**Files:**
- Modify: `web/js/screens/Backup.js`, `web/js/screens/Identity.js`, `web/js/screens/Settings.js`, `web/js/mock.js`, `web/js/store.js` (if state fields are needed)
- Tests: `tests/test_web_assets.py`, plus the existing JS-module import checks.

**Requirements:**
- **Backup screen:**
  - **Identity backup card:** for `method: 'adb'` it says "Reads the identity over USB debugging; the phone does not restart." The restore button is disabled for adb snapshots with the refusal text.
  - **New "Factory partitions backup" card:** shows the tool status (found path, or "SP Flash Tool not found — set its folder in Settings" with a link), the package picker ("Choose SP Flash package…", which calls `pick_package`, then `dump_inspect_package`), and the package name, verified state (✓ checksum matched / ⚠ not verified) and partition list with sizes in MB.
  - **Before starting:** a ConfirmDialog with no typed word (read-only), whose text says the phone will restart into download mode, takes about 1–2 minutes, then restarts normally.
  - **Progress:** a Stepper with the 5 steps and a progress bar. `RestartHint` shows when `job.awaiting_restart` is set.
  - **Result:** the folder link, the partitions with a short sha256 (first 12 hex), and the factory Wi‑Fi MAC and BT MAC.
- **History list:** shows the kind ("Identity" / "Factory partitions") and the verified badge.
- **Identity screen on iodéOS:** instead of the META flow, a read-only panel, "Identity on iodéOS (read-only)". It shows the values from `latest_identity` (or a button "Read identity now", which runs `records.backup`) and the note "Writing identity is not available on iodéOS: it has no service mode. Keep this backup safe."
- **Settings:** an "SP Flash Tool folder" text field plus a "Detected:" line from `get_state.spflash_tool`, saved via `update_settings({spflash})`.
- **Style:** existing components and tokens only (Pill, Note, Stepper, ConfirmDialog, toolkit.css classes). Match the existing Backup card styling.

- [ ] **Step 1:** extend `tests/test_web_assets.py`. Every new or changed module must import-parse (the existing pattern), and grep assertions check that Backup.js references `records.dump`, `pick_package`, `dump_inspect_package` and `awaiting_restart`, and that Settings.js references `spflash`.
- [ ] **Step 2:** implement. **Step 3:** run the full suite. **Step 4:** run in mock mode (`python -m brax_snwriter.app --mock`) only if a display is available; take no screenshots. **Step 5:** commit.

### Task 5: Docs and hardware acceptance (controller-run)
- [ ] README.md, capabilities.json and LINUX.md: add iodéOS identity backup over ADB (read-only) and the factory partitions backup via SP Flash Tool (Linux verified; Windows untested), plus its requirements (SP Flash Tool v6, MTK driver on Windows, udev rules on Linux).
- [ ] Hardware run by the controller through the real `Api` (headless):
  - `records.backup` on iodéOS gives the ADB snapshot, and the IMEIs match the earlier probe.
  - `records.dump` with `/home/cherkashalex/Projects/ubtouch/flash-iode710-20261127/iode-7.10-20261127-brax3-spflash.zip` on iodéOS gives 7 partitions, macs decoded, and the phone back to normal and green.
  - Then the same `records.dump` on the Ubuntu Touch phone with the 0.9.8-beta spflash zip.
