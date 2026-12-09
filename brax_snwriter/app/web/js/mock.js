// Built-in stand-in for the Python Api, used only when the page URL asks for it with ?mock
// (a preview in a plain browser; the app shows a "Preview" banner). It mirrors the Api method
// names and the DeviceSnapshot field names. Like BX_MOCK in app/mock.py,
// ?mock=normal|none|chip|unauthorized|baseos|recovery|ubuntu|notool picks the state (normal by default):
// ubuntu is an Ubuntu Touch phone (service mode identity), notool has no SP Flash Tool. Like the Python mock,
// the Ubuntu Touch phone has ADB on, so it restarts by itself after a short wait for its screen to be
// unlocked (awaiting_unlock); only the restart right after leaving service mode is by hand.
// Jobs (records.backup, records.restore, records.dump) are scripted; values are fake. Like the real
// app, activity lines mask IMEIs and MACs; only result payloads carry them in full.

const MOCK_DEVICE = {
  serial: 'BX3TEST000000001',
  mode: 'normal',
  mode_detail: 'ADB',
  model: 'BraX3',
  os_family: 'iodeos',
  os_label: 'iodéOS 7.10',
  fingerprint: 'BraX/lineage_brax3/brax3:16/BP4A.251205.006/130:user/release-keys',
  profile: 'iodeos',
  supported: true,
  unsupported_reason: null,
  bootloader: 'locked',
  battery: 82,
  usb_location: null,
  port: null,
  chip: null,
};

const NO_OS = { model: null, os_family: 'unknown', os_label: '', fingerprint: null, profile: null, supported: false,
  bootloader: 'unknown', battery: null };
const UBUNTU_DEVICE = { ...MOCK_DEVICE, serial: 'BX3TEST000000002', os_family: 'ubuntu-touch', os_label: 'Ubuntu Touch',
  fingerprint: 'alps/vext_k6835v1_64/k6835v1_64:13/TQ3A.230901.001/1107:userdebug/test-keys', profile: 'ubuntu-touch' };
const SCENARIOS = {
  normal: [MOCK_DEVICE],
  none: [],
  chip: [{ ...MOCK_DEVICE, ...NO_OS, serial: null, mode: 'flash', mode_detail: 'BROM', port: '/dev/ttyACM0', chip: 'MT6835',
    unsupported_reason: 'The OS is identified when an operation connects to the phone.' }],
  unauthorized: [{ ...MOCK_DEVICE, ...NO_OS, mode: 'unauthorized',
    unsupported_reason: 'The phone has not allowed USB debugging for this PC yet.' }],
  baseos: [{ ...MOCK_DEVICE, os_family: 'baseos', os_label: 'BaseOS build 58', profile: null, supported: false,
    unsupported_reason: 'BaseOS is not supported in this beta' }],
  recovery: [MOCK_DEVICE],
  ubuntu: [UBUNTU_DEVICE],
  two: [UBUNTU_DEVICE, MOCK_DEVICE],
  notool: [MOCK_DEVICE],
};
const MOCK_RECOVERY = { job_id: 'mock00000001', kind: 'identity.write', started: '2026-12-03T09:41:52+00:00', record_dir: null };

// Must match the step names in app/services/records.py and app/services/dump.py.
const BACKUP_STEPS = ['Enter service mode', 'Read identity', 'Save backup', 'Back to normal'];
const ADB_BACKUP_STEPS = ['Read identity', 'Save backup'];
const RESTORE_STEPS = ['Enter service mode', 'Write & read back', 'Restart & verify', 'Back to normal'];
const DUMP_STEPS = ['Prepare SP Flash Tool', 'Restart to download mode', 'Read partitions', 'Verify & save', 'Back to normal'];
const PARTITIONS = { proinfo: 0x300000, nvcfg: 0x2000000, nvdata: 0x4000000, nvram: 0x4000000,
  protect1: 0x800000, protect2: 0x800000, persist: 0x32f8000 };
// The device image of the simulated phone: the factory partitions plus the rest, without user data.
const IMAGE_PARTITIONS = { ...PARTITIONS, expdb: 0x8000000, md1img_a: 0xc800000, boot_a: 0x4000000, vendor_boot_a: 0x4000000,
  lk_a: 0x1000000, tee_a: 0x500000, logo_a: 0x1300000, md1img_b: 0xc800000, boot_b: 0x4000000, super: 0x240000000 };
const DATA_STEPS = ['Check the phone', 'List files', 'Copy files', 'Verify & save'];
const MOCK_TOOL = '~/Programs/SP_Flash_Tool_v6.2228/SPFlashToolV6.sh';
const MOCK_PACKAGE = '/home/user/Downloads/iode-7.10-20261127-brax3-spflash.zip';
const WIFI_MAC = 'D8:3E:EF:00:00:23';
const BT_MAC = 'D8:3E:EF:00:00:B3';
const IMEI1 = '490154203237518';
const IMEI2 = '356938035643809';
const STEP_MS = 900;
const IODEOS_RESTORE = 'Restore is not available on iodéOS: it has no service mode.';
const TOOL_MISSING = 'SP Flash Tool not found — set its folder in Settings.';
const UNLOCK_MESSAGE = "Unlock the phone's screen and it restarts by itself, or hold Power to restart it now.";
// How long the real jobs wait for the phone (app/services/meta.META_WINDOW, dump.CONNECT_TIMEOUT).
const META_WINDOW = 120;
const CONNECT_TIMEOUT = 180;
const deadline = (seconds) => Date.now() / 1000 + seconds;
// Must match ONLY_THIS_PHONE in app/services/dump.py.
const ONLY_THIS_PHONE = 'Unplug every other phone before this backup: SP Flash reads the first phone that enters download mode.';

function scenario() {
  const name = new URLSearchParams(window.location.search).get('mock') || 'normal';
  return SCENARIOS[name] ? name : 'normal';
}

function clock() {
  return new Date().toTimeString().slice(0, 8);
}

function stamp(date) {
  return date.toISOString().replace(/[-:]/g, '').replace(/\.\d+/, '');
}

function fakeSha(seed) {
  let h = 0x811c9dc5;
  let out = '';
  for (let round = 0; out.length < 64; round += 1) {
    for (const c of `${seed}:${round}`) h = Math.imul(h ^ c.charCodeAt(0), 0x01000193) >>> 0;
    out += h.toString(16).padStart(8, '0');
  }
  return out.slice(0, 64);
}

class Cancelled extends Error {}

export function createMockApi(emit) {
  const name = scenario();
  const devices = SCENARIOS[name];
  const state = {
    app: { version: '0.1.0', platform: 'Preview without Python', theme: 'light', first_run_done: true, adb: '',
      spflash: '', data_dir: '~/BraxDeviceToolkit', simulated: true, auto_update: true },
    device: devices[0] || null,
    devices,
    adb_error: null,
    pending_verify: null,
    job: null,
    recovery: name === 'recovery' ? MOCK_RECOVERY : null,
  };
  const activity = [
    { ts: clock(), msg: 'Running with the built-in preview device — no phone is connected', level: 'info' },
  ];
  if (devices[0] && devices[0].supported) {
    activity.push({ ts: clock(), msg: `Read device info: BraX3 · ${devices[0].os_label} · bootloader locked · battery ${devices[0].battery}%`, level: 'ok' });
  }
  const records = [
    { id: '20261130T180200Z-mock00000001', kind: 'identity', serial: 'BX3TEST000000002', os: 'ubuntu-touch', os_label: 'Ubuntu Touch', created: '2026-11-30T18:02:00+00:00',
      verified: true, path: '~/BraxDeviceToolkit/snapshots/20261130T180200Z-mock00000001',
      values: { 'Serial number': 'BX3TEST000000002', 'IMEI · SIM 1': IMEI1, 'IMEI · SIM 2': IMEI2 } },
    { id: '20261102T211200Z-mock00000002', kind: 'identity', serial: 'BX3TEST000000009', os: 'ubuntu-touch', os_label: 'Ubuntu Touch', created: '2026-11-02T21:12:00+00:00',
      verified: true, path: '~/BraxDeviceToolkit/snapshots/20261102T211200Z-mock00000002',
      values: { 'Serial number': 'BX3TEST000000009', 'IMEI · SIM 1': '352099001761481', 'IMEI · SIM 2': '358240051111110' } },
  ];
  let cancel = null;

  const log = (msg, level = 'info') => {
    const entry = { ts: clock(), msg, level };
    activity.push(entry);
    emit({ type: 'activity', ...entry });
  };
  const emitJob = () => emit(structuredClone(state.job));

  const tool = () => (name === 'notool' ? null : state.app.spflash || MOCK_TOOL);
  const profile = () => (state.device && state.device.supported ? state.device.profile : null);

  function recordsSupport() {
    const refused = (reason) => ({ supported: false, reason, method: null, operations: [], restart_needed: false,
      restore_supported: false });
    if (!state.device) return refused('Connect a BraX3 to back up its identity.');
    if (!state.device.supported) return refused(state.device.unsupported_reason || 'This phone is not supported.');
    if (profile() === 'iodeos') {
      return { supported: true, reason: null, method: 'adb', operations: ['imei', 'serial', 'bt_mac'], restart_needed: false,
        restore_supported: false };
    }
    return { supported: true, reason: null, method: 'meta', operations: ['imei', 'serial'], restart_needed: true,
      restore_supported: true };
  }

  function dumpSupport() {
    const answer = (reason, restartNeeded = false) => ({ supported: reason === null, reason, tool: tool(),
      partitions: Object.keys(PARTITIONS), restart_needed: restartNeeded });
    if (!state.device) return answer('Connect a BraX3 to back up its factory partitions.');
    if (!state.device.supported) return answer(state.device.unsupported_reason || 'This phone is not supported.');
    const manual = profile() !== 'iodeos';
    if (!tool()) return answer(TOOL_MISSING, manual);
    return answer(null, manual);
  }

  function inspect(path) {
    // Without a path: the package files built into the app.
    if (typeof path !== 'string' || !path.trim()) {
      return { path: null, builtin: true, package_name: 'Built into the app (BraX3 · MT6835)', os_hint: null,
        verified: true, package_verified: true, warning: null, partitions: { ...PARTITIONS },
        image_partitions: { ...IMAGE_PARTITIONS }, flash_xml: null, scatter: null };
    }
    let packageName = path.trim().replace(/\\/g, '/').split('/').pop();
    if (packageName.toLowerCase().endsWith('.zip')) packageName = packageName.slice(0, -4);
    const lower = packageName.toLowerCase();
    return { path: path.trim(), builtin: false, package_name: packageName,
      os_hint: lower.includes('iode') ? 'iodeos' : lower.includes('ubuntu') || lower.includes('ubports') ? 'ubuntu-touch' : null,
      verified: null, package_verified: false,
      warning: 'This package has no checksum file next to it, so it is not verified (simulated).',
      partitions: { ...PARTITIONS }, image_partitions: { ...IMAGE_PARTITIONS }, flash_xml: null, scatter: null };
  }

  // Runs a scripted job: fn gets {step, sleep, progress, restart} and returns the result.
  function runJob(kind, fn) {
    if (state.job && state.job.state === 'running') throw { code: 'busy', message: 'Another job is already running' };
    const id = Math.random().toString(16).slice(2, 14).padEnd(12, '0');
    const token = { cancelled: false };
    cancel = { id, token };
    // awaiting_unlock, restart_deadline, restart_requested and record_dir as in app/jobs.py: awaiting_unlock and
    // restart_deadline (epoch seconds, set with either prompt) are cleared with the prompt and when the
    // job ends, restart_requested stays set once the job ends, record_dir is filled in when it ends.
    state.job = { type: 'job', id, kind, state: 'running', step: null, done: null, total: null, result: null, error: null,
      awaiting_restart: false, awaiting_unlock: false, restart_deadline: null, restart_requested: false,
      record_dir: null };
    let recordDir = null;
    emitJob();
    log(`Started ${kind}`);
    const ctx = {
      step(label) { state.job.step = label; emitJob(); log(label); },
      async sleep(ms = STEP_MS) {
        await new Promise((resolve) => setTimeout(resolve, ms));
        if (token.cancelled) throw new Cancelled();
      },
      progress(done, total) { state.job.done = done; state.job.total = total; emitJob(); },
      restart(on, until = null) {
        state.job.awaiting_restart = on; state.job.restart_deadline = on ? until : null; emitJob();
      },
      unlock(on, until = null) {
        state.job.awaiting_unlock = on; state.job.restart_deadline = on ? until : null; emitJob();
      },
      restartRequested() { state.job.restart_requested = true; emitJob(); },
      setRecordDir(path) { recordDir = path; },
    };
    (async () => {
      try {
        state.job.result = await fn(ctx);
        state.job.state = 'done';
        log(`Finished ${kind}`, 'ok');
      } catch (err) {
        if (err instanceof Cancelled) {
          state.job.state = 'cancelled';
          log(`Cancelled ${kind}`, 'warn');
        } else {
          state.job.state = 'failed';
          state.job.error = (err && err.message) || String(err);
          if (err && err.nothing_written) state.job.nothing_written = true;
          log(`Failed ${kind}: ${state.job.error}`, 'error');
        }
      }
      state.job.awaiting_restart = false;
      state.job.awaiting_unlock = false;
      state.job.restart_deadline = null;
      state.job.record_dir = recordDir;
      cancel = null;
      emitJob();
    })();
    return id;
  }

  // The Ubuntu Touch phone (ADB on) restarts by itself: a short wait for its unlock, then the restart.
  async function autoRestart(ctx, window = META_WINDOW) {
    log(`${UNLOCK_MESSAGE} (simulated)`, 'warn');
    ctx.unlock(true, deadline(window));
    try { await ctx.sleep(); } finally { ctx.unlock(false); }
    ctx.restartRequested();
    log('Restarting the phone (simulated)');
  }

  async function backup(ctx) {
    const support = recordsSupport();
    if (!support.supported) throw { message: support.reason, nothing_written: true };
    const serial = state.device.serial;
    const now = new Date();
    const id = `${stamp(now)}-mock${String(now.getTime()).slice(-8)}`;
    if (support.method === 'adb') {
      for (const label of ADB_BACKUP_STEPS) { ctx.step(label); await ctx.sleep(); }
      log(`Identity read over ADB: IMEI SIM 1 …${IMEI1.slice(-4)}, SIM 2 …${IMEI2.slice(-4)}, Bluetooth MAC …:${BT_MAC.slice(-2)} (simulated)`);
      const values = { 'Serial number': serial, 'IMEI · SIM 1': IMEI1, 'IMEI · SIM 2': IMEI2, 'Bluetooth MAC': BT_MAC };
      records.unshift({ id, kind: 'identity', serial, os: state.device.profile, os_label: state.device.os_label, created: now.toISOString().replace(/\.\d+Z$/, '+00:00'), verified: true,
        path: `~/BraxDeviceToolkit/snapshots/${id}`, values });
      return { record_id: id, path: `~/BraxDeviceToolkit/snapshots/${id}`, serial, values, method: 'adb', normal_confirmed: true };
    }
    for (const label of BACKUP_STEPS) {
      ctx.step(label);
      if (label === BACKUP_STEPS[0]) await autoRestart(ctx);
      await ctx.sleep();
    }
    records.unshift({ id, kind: 'identity', serial, os: state.device.profile, os_label: state.device.os_label, created: now.toISOString().replace(/\.\d+Z$/, '+00:00'), verified: true,
      path: `~/BraxDeviceToolkit/snapshots/${id}`, values: { 'Serial number': serial, 'IMEI · SIM 1': IMEI1, 'IMEI · SIM 2': IMEI2 } });
    return { record_id: id, method: 'meta', normal_confirmed: false };
  }

  async function dump(ctx, params, image = false) {
    const folder = image ? 'images' : 'dumps';
    const sizes = image ? IMAGE_PARTITIONS : PARTITIONS;
    const support = dumpSupport();
    ctx.step(DUMP_STEPS[0]);
    if (!support.supported) throw { message: support.reason };
    // A phone restarted by hand must be the only one connected (SP Flash reads the first one it sees).
    if (support.restart_needed && state.devices.length !== 1) throw { message: ONLY_THIS_PHONE };
    const pkg = inspect(params && params.package);
    if (pkg.warning) log(pkg.warning, 'warn');
    await ctx.sleep();
    const started = new Date();
    const id = `${stamp(started)}-mockdump${String(started.getTime()).slice(-4)}`;
    ctx.setRecordDir(`~/BraxDeviceToolkit/${folder}/${id}`);
    ctx.step(DUMP_STEPS[1]);
    if (support.restart_needed) {
      await autoRestart(ctx, CONNECT_TIMEOUT);
    } else {
      ctx.restartRequested();
      log('Restarting the phone into download mode (simulated)');
    }
    await ctx.sleep();
    ctx.step(DUMP_STEPS[2]);
    const names = Object.keys(sizes);
    const total = names.reduce((n, p) => n + sizes[p], 0);
    let read = 0;
    for (const [i, part] of names.entries()) {
      await ctx.sleep(STEP_MS / 2);
      read += sizes[part];
      log(`Read ${part} (${i + 1} of ${names.length})`);
      ctx.progress(Math.round((100 * read) / total), 100);
    }
    ctx.step(DUMP_STEPS[3]);
    await ctx.sleep();
    const identityCheck = support.restart_needed ? 'single_phone' : 'bt_mac_matched';
    if (identityCheck === 'bt_mac_matched') log(`The dump matches the selected phone (Bluetooth MAC …:${BT_MAC.slice(-2)}) (simulated)`, 'ok');
    log(`Factory MACs: Wi-Fi …:${WIFI_MAC.slice(-2)}, Bluetooth …:${BT_MAC.slice(-2)} (simulated)`);
    const now = new Date();
    const serial = state.device.serial;
    records.unshift({ id, kind: image ? 'image' : 'dump', serial, os: state.device.profile, os_label: state.device.os_label, created: now.toISOString().replace(/\.\d+Z$/, '+00:00'), verified: true,
      path: `~/BraxDeviceToolkit/${folder}/${id}`,
      values: image ? { Partitions: String(names.length), Size: `${(total / 2 ** 30).toFixed(1)} GiB` }
        : { 'Wi-Fi MAC': WIFI_MAC, 'Bluetooth MAC': BT_MAC, Partitions: String(names.length) } });
    ctx.step(DUMP_STEPS[4]);
    await ctx.sleep();
    const partitions = {};
    for (const part of names) partitions[part] = { size: sizes[part], sha256: fakeSha(`${id}/${part}`) };
    return { record_id: id, path: `~/BraxDeviceToolkit/${folder}/${id}`, partitions,
      macs: { wifi_mac: WIFI_MAC, bt_mac: BT_MAC }, package_verified: pkg.package_verified,
      normal_confirmed: support.restart_needed ? null : true, identity_check: identityCheck };
  }

  // My data: iodéOS copies shared storage; Ubuntu Touch its user folders (Developer mode is taken as on).
  function dataSupport() {
    const answer = (reason, copies = null, root = null) => ({ supported: reason === null, reason, copies, root });
    if (!state.device) return answer('Connect a BraX3 to back up your data.');
    if (!state.device.supported) return answer(state.device.unsupported_reason || 'This phone is not supported.');
    return profile() === 'iodeos'
      ? answer(null, 'Shared storage (photos, downloads, documents, music), without the Android folder of app caches', '/sdcard')
      : answer(null, 'Documents, Downloads, Music, Pictures and Videos', '/home/phablet');
  }

  async function data(ctx) {
    const support = dataSupport();
    if (!support.supported) throw { message: support.reason };
    const started = new Date();
    const id = `${stamp(started)}-mockdata${String(started.getTime()).slice(-4)}`;
    for (const [i, label] of DATA_STEPS.entries()) {
      ctx.step(label);
      for (let part = 1; part <= 4; part += 1) {
        await ctx.sleep(STEP_MS / 4);
        if (i === 2) ctx.progress(part * 25, 100);
      }
    }
    const files = 1284;
    const bytes = 3420000000;
    records.unshift({ id, kind: 'data', serial: state.device.serial, os: state.device.profile, os_label: state.device.os_label, created: new Date().toISOString().replace(/\.\d+Z$/, '+00:00'),
      verified: true, path: `~/BraxDeviceToolkit/mydata/${id}`,
      values: { Files: String(files), Size: `${(bytes / 2 ** 20).toFixed(1)} MiB`, 'Apps listed': '23' } });
    log(`My data backup saved: ${files} files (simulated)`, 'ok');
    return { record_id: id, path: `~/BraxDeviceToolkit/mydata/${id}`, files, bytes, apps: 23,
      folders: profile() === 'iodeos' ? ['DCIM', 'Documents', 'Download', 'Music', 'Pictures'] : ['Documents', 'Pictures'] };
  }

  // Full backup and restore of an Ubuntu Touch phone (app/services/fulldata.py). The passcode 0000 is refused.
  const FULL_WRONG = 'The phone did not accept the passcode. Nothing was changed.';
  function fullSupport() {
    const answer = (reason) => ({ supported: reason === null, reason, root: '/userdata', excluded: ['cache', 'lost+found'],
      copies: 'Everything in the data partition: apps, app data, settings and your files' });
    if (!state.device) return answer('Connect a BraX3 with Ubuntu Touch to make a full backup.');
    if (!state.device.supported) return answer(state.device.unsupported_reason || 'This phone is not supported.');
    if (profile() !== 'ubuntu-touch') return answer('A full backup is available on Ubuntu Touch only: iodéOS encrypts its data so that only the phone itself can read it. Use My data for your files.');
    return answer(null);
  }
  function fullPasscode(value) {
    if (typeof value !== 'string' || !value) throw { message: 'Type the passcode of the phone (the one that unlocks its screen).', nothing_written: true };
    if (value === '0000') throw { message: FULL_WRONG, nothing_written: true };
  }
  async function fullSteps(ctx, steps, busy) {
    for (const [i, label] of steps.entries()) {
      ctx.step(label);
      for (let part = 1; part <= 4; part += 1) {
        await ctx.sleep(STEP_MS / 4);
        if (i === busy) ctx.progress(part * 25, 100);
      }
    }
  }
  async function full(ctx, params) {
    const support = fullSupport();
    if (!support.supported) throw { message: support.reason };
    fullPasscode(params && params.passcode);
    const started = new Date();
    const id = `${stamp(started)}-mockfull${String(started.getTime()).slice(-4)}`;
    await fullSteps(ctx, ['Check the phone', 'Copy everything', 'Verify & save'], 1);
    const files = 48211;
    const bytes = 7840000000;
    records.unshift({ id, kind: 'full', serial: state.device.serial, os: state.device.profile, os_label: state.device.os_label, created: new Date().toISOString().replace(/\.\d+Z$/, '+00:00'),
      verified: true, path: `~/BraxDeviceToolkit/fulldata/${id}`, values: { Files: String(files), Size: `${(bytes / 2 ** 30).toFixed(2)} GiB` } });
    log(`Full backup saved: ${files} files (simulated)`, 'ok');
    return { record_id: id, path: `~/BraxDeviceToolkit/fulldata/${id}`, files, bytes, folders: ['android-data', 'system-data', 'user-data'], changed_while_read: false };
  }
  function fullRestorePlan(id) {
    const record = records.find((r) => r.id === id && r.kind === 'full');
    if (!record) throw { code: 'restore_refused', message: 'Choose a full backup first.' };
    const support = fullSupport();
    let reason = support.supported ? null : support.reason;
    if (!reason && record.serial !== state.device.serial) reason = `This full backup was made on ${record.serial}. It holds that phone's system settings, so it is restored only to that phone.`;
    return { record_id: id, bytes: 7840000000, files: Number(record.values.Files), os_label: record.os_label, from_serial: record.serial,
      same_phone: record.serial === (state.device && state.device.serial), blocked: !!reason, reason, confirm_word: 'RESTORE',
      rules: 'Apps, app data, settings and files of the backup replace those on the phone, then the phone restarts. Afterwards its passcode is the one it had when the backup was made.' };
  }
  async function fullRestore(ctx, params) {
    const plan = fullRestorePlan(params.record);
    if (plan.blocked) throw { message: plan.reason, nothing_written: true };
    if (params.typed !== 'RESTORE') throw { message: 'Type RESTORE to confirm.', nothing_written: true };
    fullPasscode(params.passcode);
    await fullSteps(ctx, ['Check the backup', 'Check the phone', 'Write everything back', 'Restart the phone'], 2);
    log('Full restore: everything was written back (simulated)', 'ok');
    return { record_id: plan.record_id, bytes: plan.bytes, files: plan.files, back: true,
      note: 'The phone restarts with the apps, settings and files of the backup. Unlock it with the passcode it had when the backup was made.' };
  }

  // Restore points and the My data restore (app/services/rollback.py, userdata.py).
  function restorePoints() {
    const device = state.device;
    const serial = device ? device.serial : null;
    const running = device && device.supported ? device.os_family : null;
    const found = {};
    for (const r of records) {
      if (!serial || r.serial !== serial || !r.verified || !['iodeos', 'ubuntu-touch'].includes(r.os)) continue;
      if (!found[r.os]) {
        found[r.os] = { os: r.os, os_label: r.os === 'iodeos' ? 'iodéOS' : 'Ubuntu Touch', current: r.os === running, newest: r.created,
          package: null, data: null, full: null, image: null, dump: null, identity: null };
      }
      const point = found[r.os];
      if (point[r.kind] === null) point[r.kind] = { id: r.id, created: r.created, os_label: r.os_label, values: r.values || {} };
      if (r.created > point.newest) point.newest = r.created;
    }
    for (const row of INSTALL_CATALOG) {
      const point = found[row.family];
      if (point && !point.package) point.package = { name: row.name, version: row.version, date: row.date, size: row.size, path: null, signed: true };
    }
    return { serial, current: running, catalog_error: null, points: Object.values(found).sort((a, b) => (a.newest < b.newest ? 1 : -1)) };
  }

  function dataRestorePlan(id) {
    const record = records.find((r) => r.id === id && r.kind === 'data');
    if (!record) throw { code: 'restore_refused', message: 'Choose a My data backup first.' };
    const support = dataSupport();
    let reason = support.supported ? null : support.reason;
    const made = record.os === 'iodeos' ? 'iodéOS' : 'Ubuntu Touch';
    if (!reason && record.os !== profile()) reason = `These files were backed up on ${made}. Install ${made} first, then restore them: the two systems keep files in different places.`;
    return { record_id: id, files: Number(record.values.Files), bytes: 3420000000, root: support.root, folders: ['DCIM', 'Documents', 'Download'],
      same_phone: record.serial === (state.device && state.device.serial), from_serial: record.serial, blocked: !!reason, reason,
      rules: 'Files that are already on the phone are left as they are; nothing is overwritten or deleted.' };
  }

  async function dataRestore(ctx, params) {
    const plan = dataRestorePlan(params.record);
    if (plan.blocked) throw { message: plan.reason };
    for (const [i, label] of ['Check the backup', 'Check the phone', 'Copy files', 'Verify'].entries()) {
      ctx.step(label);
      for (let part = 1; part <= 4; part += 1) {
        await ctx.sleep(STEP_MS / 4);
        if (i === 2) ctx.progress(part * 25, 100);
      }
    }
    log(`My data restore: ${plan.files} files copied (simulated)`, 'ok');
    return { record_id: plan.record_id, copied: plan.files, bytes: plan.bytes, already_there: 0, kept_different: [], root: plan.root };
  }

  async function restore(ctx) {
    if (recordsSupport().method !== 'meta') throw { message: IODEOS_RESTORE, nothing_written: true };
    for (const label of RESTORE_STEPS) {
      ctx.step(label);
      // Into service mode by itself; for the check after the write the phone has just left service mode
      // and is not back on ADB yet, so it is restarted by hand.
      if (label === RESTORE_STEPS[0]) await autoRestart(ctx);
      const manual = label === RESTORE_STEPS[2];
      if (manual) { log('Restart the phone now (simulated)', 'warn'); ctx.restart(true, deadline(META_WINDOW)); }
      try { await ctx.sleep(); } finally { if (state.job.awaiting_restart) ctx.restart(false); }
    }
    return { written: true, verified: true, initialized_blank: [], normal_confirmed: false,
      message: 'IMEIs restored and verified after a restart (simulated).' };
  }

  function restorePlan(recordId, includeIdentity) {
    const record = records.find((r) => r.id === recordId && r.kind === 'identity');
    if (!record) throw { code: 'unknown_record', message: `No identity backup ${recordId}` };
    if ('Bluetooth MAC' in record.values || recordsSupport().method === 'adb') {
      throw { code: 'restore_refused', message: IODEOS_RESTORE };
    }
    const same = record.serial === (state.device && state.device.serial);
    const restore = [];
    const skip = [];
    for (const [field, label] of [['imei1', 'IMEI · SIM 1'], ['imei2', 'IMEI · SIM 2']]) {
      const item = { field, label, value: record.values[label] };
      if (!same && !includeIdentity) skip.push({ ...item, reason: 'Left out because the backup came from another phone; this phone keeps its own' });
      else restore.push(item);
    }
    skip.push({ field: 'serial', label: 'Serial number', value: record.serial, reason: 'Serial number restore is not available on this OS' });
    return { record_id: recordId, backup_serial: record.serial, same_serial: same, include_identity: !!includeIdentity,
      restore, skip, needs_legal_ack: !same && !!includeIdentity, device: structuredClone(state.device) };
  }

  // Support bundle: the same items, levels and refusals as app/services/support.py; sizes are made up.
  const SUPPORT_ITEMS = [
    { id: 'info', name: 'Device info', what: 'Model, build, bootloader state, storage and battery', level: 'Low', personal: 'Serial number', size: 9400 },
    { id: 'session', name: 'Toolkit session', what: 'What the toolkit did since it was started, with ports and errors', level: 'Low', personal: 'Serial number, your PC user name in paths', size: 2100 },
    { id: 'kernel', name: 'Kernel log', what: 'Hardware and driver messages since the last start', level: 'Low', personal: 'MAC addresses', size: 0,
      refused: 'The phone does not allow reading it over USB (dmesg: klogctl: Permission denied).' },
    { id: 'crash', name: 'Last crash log', what: 'Why the phone last restarted, and recent crashes', level: 'Low', personal: 'App names', size: 412000 },
    { id: 'logcat', name: 'logcat', what: 'System and app messages from the last hours', level: 'Medium', personal: 'App names, Wi-Fi network names, account names', size: 2400000 },
    { id: 'bugreport', name: 'Bugreport', what: 'A full system snapshot made by Android, with the kernel log', level: 'High', personal: 'Installed apps, accounts, recent notifications', size: 21400000 },
  ];
  let supportPending = null;

  function supportPlan() {
    const reachable = state.device && state.device.mode === 'normal' && state.device.serial;
    const limited = !state.device ? 'No phone is connected: only what the toolkit itself knows is collected.'
      : reachable ? null : 'The phone is not running normally: only what the toolkit itself knows is collected.';
    const items = SUPPORT_ITEMS.filter((it) => !limited || it.id === 'info' || it.id === 'session')
      .filter((it) => profile() !== 'ubuntu-touch' || it.id !== 'bugreport')
      .map(({ size: _size, refused: _refused, ...it }) => it);
    return { items, limited, folder: '~/BraxDeviceToolkit/support' };
  }

  async function supportCollect(ctx, params) {
    supportPending = null;
    const plan = supportPlan();
    const wanted = plan.items.filter((it) => params.bugreport !== false || it.id !== 'bugreport');
    const items = [];
    for (const [i, it] of wanted.entries()) {
      ctx.step(it.name);
      ctx.progress(i, wanted.length);
      await ctx.sleep(it.id === 'bugreport' ? STEP_MS * 3 : STEP_MS);
      const source = SUPPORT_ITEMS.find((x) => x.id === it.id);
      items.push({ ...it, available: !source.refused, reason: source.refused || null, size: source.size });
    }
    supportPending = { items, serial: state.device ? state.device.serial : null, limited: plan.limited,
      collected: new Date().toISOString(), staging: 'support/collecting', simulated: true };
    return structuredClone(supportPending);
  }

  function supportSave(include, mask) {
    if (!supportPending) throw { code: 'bundle_refused', message: 'There is no collected bundle to save. Collect one first.' };
    const chosen = supportPending.items.filter((it) => it.available && (include || []).includes(it.id));
    if (!chosen.length) throw { code: 'bundle_refused', message: 'Choose at least one of the collected items.' };
    const serial = supportPending.serial;
    const label = serial ? (mask !== false ? serial.slice(-4) : serial) : 'no-phone';
    const d = new Date();
    const pad = (n) => String(n).padStart(2, '0');
    const file = `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}_${pad(d.getHours())}${pad(d.getMinutes())}_${label}_simulated.zip`;
    const saved = { path: `~/BraxDeviceToolkit/support/${file}`, name: file, size: Math.round(chosen.reduce((n, it) => n + it.size, 0) * 0.3),
      sha256: fakeSha(file), items: chosen.length, of: supportPending.items.length, masked: mask !== false,
      os: state.device && state.device.supported ? state.device.os_family : null };
    supportPending = null;
    log(`Support bundle saved: ${saved.items} of ${saved.of} items in ${saved.path}${saved.masked ? ', identifiers masked' : ''}. Nothing was uploaded. (simulated)`, 'ok');
    return saved;
  }

  // Setup: the Linux rows of app/services/pcsetup.py; SP Flash Tool and the udev rules start missing.
  const pcFixed = new Set(['platform-tools', 'dialout']);
  const PC_ROWS = [
    { id: 'platform-tools', name: 'ADB & fastboot (platform-tools)', source: 'dl.google.com', admin: false, version: '37.0.3', size: 9571024,
      ok: ['37.0.3 · ~/BraxDeviceToolkit/tools/platform-tools/37.0.3/platform-tools/adb', 'Google · checksum'] },
    { id: 'spflash', name: 'SP Flash Tool v6', source: 'download.os-source.co', admin: false, version: 'v6.2228', size: 55347292,
      ok: ['~/BraxDeviceToolkit/tools/sp-flash-tool/v6.2228/SP_Flash_Tool_v6.2228_Linux/SPFlashToolV6.sh', 'Brax signature'],
      missing: 'Not found. Fix installs v6.2228 from the Brax downloads page.' },
    { id: 'udev', name: 'USB access rules (udev, vendor 0e8d)', source: 'Built into the app', admin: true, version: null, size: null,
      ok: ['/etc/udev/rules.d/70-brax3.rules · also keeps ModemManager off the phone', 'Built into the app'],
      missing: "Without them the phone's ports need root, and ModemManager may probe the phone while it starts." },
    { id: 'dialout', name: 'Serial port group (dialout)', source: 'This PC', admin: true, version: null, size: null,
      ok: ['You are in the dialout group.', null] },
    { id: 'shell', name: 'ADB & fastboot in the terminal (bash)', source: 'This PC', admin: false, version: null, size: null,
      ok: ['~/BraxDeviceToolkit/tools/platform-tools/37.0.3/platform-tools is on PATH in ~/.bashrc. Open a new terminal to use adb and fastboot.', null],
      optional: 'adb and fastboot do not run in a terminal. Fix adds ~/BraxDeviceToolkit/tools/platform-tools/37.0.3/platform-tools to PATH in ~/.bashrc.' },
  ];

  function pcCheck() {
    const rows = PC_ROWS.map(({ ok, missing, optional, ...row }) => (pcFixed.has(row.id)
      ? { ...row, status: 'ok', status_label: 'OK', detail: ok[0], trust: ok[1], fixable: false }
      : optional ? { ...row, status: 'optional', status_label: 'Optional', detail: optional, trust: null, fixable: true }
        : { ...row, status: 'missing', status_label: 'Missing', detail: missing, trust: null, fixable: true }));
    return { host: 'linux', rows, checked: new Date().toISOString(), tools_dir: '~/BraxDeviceToolkit/tools',
      all_ok: rows.every((r) => r.status === 'ok' || r.status === 'optional') };
  }

  async function pcFix(ctx, params) {
    const ids = (params && params.ids) || [];
    if (!ids.length || ids.some((id) => !PC_ROWS.find((r) => r.id === id))) throw { message: 'Choose what to fix from the checklist.' };
    for (const id of ids) {
      ctx.step(PC_ROWS.find((r) => r.id === id).name);
      for (let part = 1; part <= 4; part += 1) { await ctx.sleep(STEP_MS / 2); ctx.progress(part * 25, 100); }
      pcFixed.add(id);
    }
    return { fixed: ids, failed: {}, ...pcCheck() };
  }

  // Install OS: the catalog, the review rules and the steps of app/services/install.py; nothing is downloaded or written.
  // Newest first per OS; only the latest version of each OS is offered (latest() in the service).
  const INSTALL_CATALOG = [
    { name: 'iode-7.10-20261127-brax3-spflash.zip', family: 'iodeos', os_label: 'iodéOS', version: '7.10', date: '2026-11-27', size: 1597122934, signed: true },
    { name: 'iode-7.9-20261020-brax3-spflash.zip', family: 'iodeos', os_label: 'iodéOS', version: '7.9', date: '2026-10-20', size: 1599653711, signed: true },
    { name: 'ubuntutouchos-0.9.8-beta-20261130-brax3-spflash.zip', family: 'ubuntu-touch', os_label: 'Ubuntu Touch', version: '0.9.8-beta', date: '2026-11-30', size: 2146632043, signed: true },
  ];
  const INSTALL_IMAGES = ['preloader', 'preloader_backup', 'vbmeta_a', 'md1img_a', 'lk_a', 'boot_a', 'vendor_boot_a', 'dtbo_a', 'tee_a', 'logo_a', 'super', 'userdata'];
  const installDownloaded = new Set();
  const installPrepared = {};
  const packagePath = (file) => `~/BraxDeviceToolkit/packages/${file}`;

  async function installDownload(ctx, params) {
    const row = INSTALL_CATALOG.find((r) => r.name === params.name);
    if (!row) throw { message: `${params.name} is not in the Brax catalog.` };
    ctx.step('Download');
    for (let part = 1; part <= 8; part += 1) { await ctx.sleep(STEP_MS / 3); ctx.progress(Math.round(part * 12.5), 100); }
    installDownloaded.add(row.name);
    return { path: packagePath(row.name), name: row.name };
  }

  async function installPrepare(ctx, params) {
    const file = String(params.path || '').replace(/\\/g, '/').split('/').pop();
    const row = INSTALL_CATALOG.find((r) => r.name === file);
    if (!row) throw { message: 'This file is not an iodéOS or Ubuntu Touch SP Flash package for the BraX3 (…-brax3-spflash.zip). Other packages are not installed by this version.' };
    for (const label of ['Check the package', 'Unpack', 'Read what it installs']) { ctx.step(label); await ctx.sleep(); }
    const prepared = { ...row, path: params.path, sha256: fakeSha(file), signature: true, trust: 'Verified by Brax', has_userdata: true,
      images: INSTALL_IMAGES.map((p) => ({ partition: p, file: `${p.replace(/_a$/, '')}.img`, size: p === 'super' ? 1800000000 : 8000000 })) };
    prepared.official = params.official === true;
    installPrepared[params.path] = prepared;
    return structuredClone(prepared);
  }

  // A phone that does not start (Rescue): firmware upgrade, data erased, restarted by hand.
  function rescueReview(pkg, serial) {
    const checks = [{ level: 'pass', text: `Package: ${pkg.name} · verified by brax` }];
    const add = (level, text) => checks.push({ level, text });
    if (tool()) add('pass', 'SP Flash Tool found'); else add('block', 'SP Flash Tool was not found. Install it on the Setup screen.');
    add('pass', `Phone: ${serial}, identified by its factory partitions on the Rescue screen`);
    if (state.devices.length > 1) add('block', 'Unplug every other phone before an install: SP Flash Tool writes to the first phone that enters download mode.');
    const backup = records.find((r) => r.kind === 'dump' && r.serial === serial && r.verified) || null;
    if (backup) add('pass', 'A verified factory partitions backup of this phone exists');
    else add('block', 'There is no verified factory partitions backup of this phone. Read the phone on the Rescue screen first.');
    add('warn', 'Installed with a firmware upgrade, which rewrites the partition table. SP Flash Tool keeps the factory partitions (IMEIs, MAC addresses, calibration).');
    add('warn', 'The package installs slot A. A phone that last updated itself over the air may start from slot B; this install may then not make it start.');
    return { package: structuredClone(pkg), checks, blocked: checks.some((c) => c.level === 'block'),
      data: { must_wipe: true, wipe: true, reason: 'This install erases everything on the phone: a phone that does not start is installed with a firmware upgrade and fresh data.' },
      backup, serial, rescue: true, method: 'upgrade', method_label: 'Firmware upgrade', downgrade: false,
      writes: pkg.images.map((i) => i.partition), bytes: pkg.images.reduce((n, i) => n + i.size, 0),
      never_written: Object.keys(PARTITIONS).sort(), restart_needed: true, confirm_word: 'INSTALL' };
  }

  // A restore from a device image: the package's install with the backup's system images (services/install.py).
  function restoreReview(review, backup) {
    const row = records.find((r) => r.kind === 'image' && r.id === backup);
    if (!row) throw { code: 'install_refused', message: 'The device image backup was not found on this PC.' };
    const pkg = review.package;
    const label = row.os_label || 'the backup';
    const add = (level, text) => review.checks.push({ level, text });
    add('pass', `Device image of ${row.created.slice(0, 10)} (${label}): manifest checksum matches`);
    if (review.serial && row.serial !== review.serial) add('block', `This device image was made on another phone (${row.serial}). A device image is restored only to the phone it was made on.`);
    if (row.os !== pkg.family) add('block', `The backup was made on ${label}, but the package is ${pkg.os_label}. Choose the ${label} package: it gives the partition table the backup needs.`);
    if (pkg.from_backup) review.checks[0] = { level: 'pass', text: `No download needed: the ${pkg.os_label} partition table and the first-stage loader are built into the app` };
    else add('pass', `The backup is the same build as ${pkg.name}`);
    const fromPackage = pkg.images.map((i) => i.partition).filter((n) => ['preloader', 'preloader_backup', 'userdata'].includes(n));
    const fromBackup = pkg.images.map((i) => i.partition).filter((n) => !fromPackage.includes(n));
    return { ...review, blocked: review.checks.some((c) => c.level === 'block'), method: 'upgrade', method_label: 'Firmware upgrade', downgrade: false,
      data: { must_wipe: true, wipe: true, reason: 'A restore from a device image erases the phone: the system of the backup is written with a firmware upgrade. Your files are not in a device image; copy them back afterwards from a My data backup.' },
      writes: pkg.images.map((i) => i.partition), bytes: 10600000000, confirm_word: 'RESTORE',
      restore: { id: row.id, created: row.created, os_label: row.os_label, from_backup: fromBackup, from_package: fromPackage, without_package: !!pkg.from_backup } };
  }

  // A restore from a device image needs no package: the app's restore files stand in for it (services/install.py).
  function backupPackage(image) {
    const row = records.find((r) => r.kind === 'image' && r.id === image);
    if (!row) throw { code: 'install_refused', message: 'The device image backup was not found on this PC.' };
    const label = row.os === 'iodeos' ? 'iodéOS' : 'Ubuntu Touch';
    return { family: row.os, os_label: label, version: '', date: row.created.slice(0, 10), path: `backup:${row.id}`,
      name: `Device image of ${row.created.slice(0, 10)}`, size: 10600000000, sha256: null, signature: true, trust: 'Your own backup',
      has_userdata: true, from_backup: true, official: true,
      images: INSTALL_IMAGES.map((p) => ({ partition: p, file: `${p.replace(/_a$/, '')}.img`, size: p === 'super' ? 1800000000 : 8000000 })) };
  }

  function installReview(path, wipe, rescue = null, image = null) {
    if (image && String(path).startsWith('backup:')) installPrepared[path] = backupPackage(image);
    const pkg = installPrepared[path];
    if (!pkg) throw { code: 'install_refused', message: 'Check the package first.' };
    if (image) return restoreReview(installReview(path, true, rescue), image);
    if (rescue) return rescueReview(pkg, rescue);
    const checks = [{ level: 'pass', text: `Package: ${pkg.name} · verified by brax` }];
    const add = (level, text) => checks.push({ level, text });
    if (tool()) add('pass', 'SP Flash Tool found'); else add('block', 'SP Flash Tool was not found. Install it on the Setup screen.');
    const device = state.device;
    const ok = device && device.supported && device.mode === 'normal';
    if (!device) add('block', 'Connect the BraX3 and start it normally.');
    else if (!device.supported) add('block', device.unsupported_reason || 'This phone is not supported.');
    else if (device.mode !== 'normal') add('block', 'Start the phone normally. An install begins from a running phone.');
    else add('pass', `Phone: BraX3 running ${device.os_label}`);
    if (device && state.devices.length !== 1) add('block', 'Unplug every other phone before an install: SP Flash Tool writes to the first phone that enters download mode.');
    let backup = null;
    if (ok) {
      add('pass', 'The phone starts from slot A, which the package installs');
      add('pass', `Battery ${device.battery} %`);
      backup = records.find((r) => r.kind === 'dump' && r.serial === device.serial && r.verified) || null;
      if (backup) add('pass', 'A verified factory partitions backup of this phone exists');
      else add('block', 'There is no verified factory partitions backup of this phone on this PC. Make one first on the Backup screen: it holds the IMEIs, MAC addresses and calibration, which no OS package can restore.');
    }
    const current = ok ? device.profile : null;
    const switching = current && current !== pkg.family;
    const from = current === 'iodeos' ? 'iodéOS' : 'Ubuntu Touch';
    const key = (text) => { const m = /\d+(?:\.\d+)+/.exec(text || ''); return m ? m[0].split('.').map(Number) : null; };
    const older = (a, b) => { for (let n = 0; n < Math.max(a.length, b.length); n += 1) { if ((a[n] || 0) !== (b[n] || 0)) return (a[n] || 0) < (b[n] || 0); } return false; };
    const have = ok ? key(device.os_label) : null;
    const downgrade = !switching && !!current && !!have && older(key(pkg.version), have);
    let data;
    const custom = !pkg.official;
    if (custom && !switching && !downgrade) {
      add('warn', 'Custom ROM: installed with a firmware upgrade, which rewrites the partition table. SP Flash Tool keeps the factory partitions (IMEIs, MAC addresses, calibration).');
      data = { must_wipe: true, wipe: true, reason: 'This install erases your data, because a custom ROM is installed with a firmware upgrade.' };
    } else if (switching) {
      add('warn', 'Another OS: installed with a firmware upgrade, which rewrites the partition table. SP Flash Tool keeps the factory partitions (IMEIs, MAC addresses, calibration).');
      data = { must_wipe: true, wipe: true, reason: `This install erases your data, because you are switching from ${from} to ${pkg.os_label}.` };
    } else if (downgrade) {
      add('block', `${pkg.os_label} ${pkg.version} is older than the installed ${device.os_label}. Installing an older version is blocked in this build.`);
      data = { must_wipe: true, wipe: true, reason: `This install erases your data, because ${pkg.os_label} ${pkg.version} is older than the installed ${device.os_label}; an older version does not start with newer data.` };
    } else {
      data = { must_wipe: false, wipe: !!wipe, reason: `Your data can be kept: the phone stays on ${pkg.os_label}. If it does not start afterwards, install again and erase the data.` };
    }
    const method = switching || custom ? 'upgrade' : 'download';
    const images = pkg.images.filter((i) => data.wipe || i.partition !== 'userdata');
    return { package: structuredClone(pkg), checks, blocked: checks.some((c) => c.level === 'block'), data, backup,
      serial: device ? device.serial : null, method, method_label: switching ? 'Firmware upgrade' : 'Download only', downgrade,
      writes: images.map((i) => i.partition), bytes: images.reduce((n, i) => n + i.size, 0),
      never_written: Object.keys(PARTITIONS).sort(), restart_needed: current === 'ubuntu-touch', confirm_word: 'INSTALL' };
  }

  // An identity restore (services/install.py identity_review): the factory partitions of a factory backup, nothing else.
  function identityRestoreReview(backup) {
    const row = records.find((r) => r.kind === 'dump' && r.id === backup);
    if (!row) throw { code: 'identity_refused', message: 'The factory partitions backup was not found on this PC.' };
    const checks = [];
    const add = (level, text) => checks.push({ level, text });
    add('block', 'The identity cannot be written back with SP Flash Tool: the phone refuses a plain write of nvdata. Use Write Identity (service mode, on Ubuntu Touch) to write the IMEIs, MAC addresses and serial.');
    if (tool()) add('pass', 'SP Flash Tool found'); else add('block', 'SP Flash Tool was not found. Install it on the Setup screen.');
    const device = state.device;
    const serial = device ? device.serial : null;
    if (!device) add('block', 'Connect the BraX3 and start it normally.');
    else if (device.mode !== 'normal') add('block', 'Start the phone normally: its OS tells which partition table to use.');
    else add('pass', `Phone: BraX3 running ${device.os_label}`);
    if (device && state.devices.length !== 1) add('block', 'Unplug every other phone before this write: SP Flash Tool writes to the first phone that enters download mode.');
    if (row.verified) add('pass', `Factory partitions backup of ${row.created.slice(0, 10)}: manifest checksum matches`);
    if (serial && row.serial !== serial) add('block', `This backup was read from another phone (${row.serial}). The identity is restored only to the phone it was read from.`);
    else if (serial) add('pass', `The backup was read from this phone (${serial})`);
    const newest = records.filter((r) => r.kind === 'dump' && r.serial === serial && r.verified).sort((a, b) => (a.created < b.created ? 1 : -1))[0];
    if (serial && newest && Date.now() - Date.parse(newest.created) < 24 * 3600 * 1000) add('pass', `The identity as it is now is backed up (${newest.created.slice(0, 16).replace('T', ' ')} UTC)`);
    else if (serial) add('block', 'Make a factory partitions backup first, on the Backup screen: it keeps the identity as it is now, so this restore can be undone. The newest one must be under 24 hours old.');
    const writes = ['proinfo', 'nvcfg', 'nvdata', 'nvram', 'protect1', 'protect2', 'persist'];
    return { checks, blocked: checks.some((c) => c.level === 'block'), serial, backup: { id: row.id, created: row.created, macs: null },
      family: device ? device.profile : null, writes, bytes: writes.reduce((n, p) => n + (PARTITIONS[p] || 0), 0),
      method_label: 'Write partitions only', confirm_word: 'IDENTITY', restart_needed: true };
  }

  async function identityRestore(ctx, params) {
    ctx.step('Check everything again');
    let review;
    try {
      review = identityRestoreReview(params.backup);
      const block = review.checks.find((c) => c.level === 'block');
      if (block) throw { message: block.text };
      if (params.typed !== review.confirm_word) throw { message: 'Type IDENTITY to confirm the identity restore.' };
    } catch (err) {
      throw { message: `${err.message} Nothing was written to the phone.`, nothing_written: true };
    }
    ctx.step('Restart to download mode');
    if (review.family === 'ubuntu-touch') await autoRestart(ctx, CONNECT_TIMEOUT); else ctx.restartRequested();
    await ctx.sleep();
    ctx.step('Write the identity');
    for (const [i, part] of review.writes.entries()) {
      await ctx.sleep(STEP_MS / 3);
      log(`Writing ${part} (${i + 1} of ${review.writes.length})`);
      ctx.progress(Math.round((100 * (i + 1)) / review.writes.length), 100);
    }
    ctx.step('First start');
    await ctx.sleep();
    return { record_id: 'mock-identity', path: '~/BraxDeviceToolkit/installs/mock-identity', restored_from: params.backup, partitions: review.writes,
      first_start: { confirmed: true, fingerprint: state.device && state.device.fingerprint, message: 'The phone started again (simulated).' },
      check: 'Check the IMEIs (dial *#06#), the Wi-Fi and Bluetooth addresses and the serial on the phone.' };
  }

  async function installRun(ctx, params) {
    ctx.step('Check everything again');
    let review;
    try {
      review = installReview(params.path, params.wipe, params.rescue || null, params.backup || null);
      const block = review.checks.find((c) => c.level === 'block');
      if (block) throw { message: block.text };
      if (review.data.must_wipe && params.wipe !== true) throw { message: review.data.reason };
      if (params.typed !== review.confirm_word) throw { message: `Type ${review.confirm_word} to confirm the ${params.backup ? 'restore' : 'install'}.` };
    } catch (err) {
      throw { message: `${err.message} Nothing was written to the phone.`, nothing_written: true };
    }
    ctx.step('Restart to download mode');
    if (review.rescue) {
      ctx.restartRequested();
      ctx.restart(true, Date.now() / 1000 + CONNECT_TIMEOUT);
      await ctx.sleep(STEP_MS * 2);
      ctx.restart(false);
    } else if (review.restart_needed) await autoRestart(ctx, CONNECT_TIMEOUT); else ctx.restartRequested();
    await ctx.sleep();
    log('The phone is in download mode; writing the OS. Do not unplug the phone or close the app. (simulated)');
    ctx.step('Write the OS');
    for (const [i, part] of review.writes.entries()) {
      await ctx.sleep(STEP_MS / 2);
      log(`Writing ${part} (${i + 1} of ${review.writes.length})`);
      ctx.progress(Math.round((100 * (i + 1)) / review.writes.length), 100);
    }
    ctx.step('First start');
    await ctx.sleep();
    const pkg = review.package;
    const first = review.data.wipe
      ? { confirmed: null, fingerprint: null, message: `The install is written and the phone restarts. The first start of ${pkg.os_label} takes a few minutes; finish the setup on the phone. The toolkit sees it again once USB debugging (iodéOS) or Developer mode (Ubuntu Touch) is turned on. If the phone opens its recovery screen instead (Reboot system now, Apply update, Factory reset), choose Reboot system now: a phone that failed to start before keeps that request once. (simulated)` }
      : { confirmed: true, fingerprint: state.device && state.device.fingerprint, message: `The phone started and reports ${pkg.os_label} (simulated).` };
    return { record_id: 'mock-install', path: '~/BraxDeviceToolkit/installs/mock-install', package: pkg.name, os_label: pkg.os_label,
      version: pkg.version, partitions: review.writes.length, wiped: review.data.wipe, method: review.method,
      restored_from: review.restore ? review.restore.id : null, first_start: first };
  }

  // Rescue: the read-only readback of a phone that does not start; it is the phone of the first mock backup.
  async function rescueRead(ctx) {
    ctx.step(DUMP_STEPS[0]);
    if (!tool()) throw { message: 'SP Flash Tool not found — set its folder in Settings.' };
    if (state.devices.length > 1) throw { message: 'Unplug every other phone first: SP Flash Tool reads the first phone that enters download mode, and a phone that does not start cannot be told apart from another one.' };
    await ctx.sleep();
    const started = new Date();
    const id = `${stamp(started)}-mockdump${String(started.getTime()).slice(-4)}`;
    ctx.setRecordDir(`~/BraxDeviceToolkit/dumps/${id}`);
    ctx.step(DUMP_STEPS[1]);
    ctx.restartRequested();
    log('Restart the phone now: hold Power until it turns off, then it starts again.', 'warn');
    ctx.restart(true, Date.now() / 1000 + CONNECT_TIMEOUT);
    await ctx.sleep(STEP_MS * 2);
    ctx.restart(false);
    ctx.step(DUMP_STEPS[2]);
    const names = Object.keys(PARTITIONS);
    for (const [i, part] of names.entries()) {
      await ctx.sleep(STEP_MS / 2);
      log(`Read ${part} (${i + 1} of ${names.length})`);
      ctx.progress(Math.round((100 * (i + 1)) / names.length), 100);
    }
    ctx.step(DUMP_STEPS[3]);
    await ctx.sleep();
    const serial = MOCK_DEVICE.serial;
    records.unshift({ id, kind: 'dump', serial, os: null, os_label: null, created: new Date().toISOString().replace(/\.\d+Z$/, '+00:00'), verified: true,
      path: `~/BraxDeviceToolkit/dumps/${id}`, values: { 'Wi-Fi MAC': WIFI_MAC, 'Bluetooth MAC': BT_MAC, Partitions: String(names.length) } });
    log(`Rescue: read the phone: this is ${serial}, the phone of an earlier backup (simulated)`, 'ok');
    const partitions = {};
    for (const part of names) partitions[part] = { size: PARTITIONS[part], sha256: fakeSha(`${id}/${part}`) };
    return { record_id: id, path: `~/BraxDeviceToolkit/dumps/${id}`, serial, known_phone: true, partitions,
      macs: { wifi_mac: WIFI_MAC, bt_mac: BT_MAC }, identity_check: 'single_phone' };
  }

  const update = { status: 'idle', current: state.app.version, latest: null, message: '', done: 0, total: 0, auto: true,
    can_install: true, checked_at: null };

  const JOBS = { 'restore.identity': identityRestore, 'rescue.read': rescueRead, 'install.download': installDownload, 'install.prepare': installPrepare, 'install.run': installRun, 'pcsetup.fix': pcFix, 'support.collect': supportCollect, 'records.backup': backup, 'records.restore': restore, 'records.dump': dump,
    'records.image': (ctx, params) => dump(ctx, params, true), 'records.data': data, 'records.data_restore': dataRestore,
    'records.full': full, 'records.full_restore': fullRestore };

  return {
    get_state: async () => ({ ...structuredClone(state), spflash_tool: tool() }),
    set_theme: async (theme) => {
      if (theme !== 'light' && theme !== 'dark') {
        throw { code: 'invalid_theme', message: `Unknown theme "${theme}"` };
      }
      state.app.theme = theme;
    },
    select_device: async (serial) => {
      if (state.job && state.job.state === 'running') throw { code: 'busy', message: 'The phone cannot be changed while a task is running. Wait until it has finished or failed.' };
      const found = state.devices.find((d) => d.serial === serial);
      if (!found) throw { code: 'unknown_device', message: `No device ${serial}` };
      state.device = found;
      emit({ type: 'devices', devices: state.devices, selected: serial });
    },
    update_settings: async (changes) => {
      for (const [key, value] of Object.entries(changes || {})) {
        const ok = (key === 'first_run_done' && typeof value === 'boolean')
          || (key === 'auto_update' && typeof value === 'boolean')
          || ((key === 'adb' || key === 'spflash') && typeof value === 'string');
        if (!ok) throw { code: 'invalid_setting', message: `"${key}" cannot be set to ${JSON.stringify(value)}` };
      }
      const clean = { ...changes };
      if (typeof clean.spflash === 'string') clean.spflash = clean.spflash.trim();
      Object.assign(state.app, clean);
    },
    clear_recovery: async (note) => {
      state.recovery = null;
      log(note ? `Recovery cleared: ${note}` : 'Recovery cleared', 'warn');
    },
    start_job: async (kind, params) => {
      if (!JOBS[kind]) throw { code: 'unknown_job', message: `Unknown job "${kind}"` };
      return runJob(kind, (ctx) => JOBS[kind](ctx, params || {}));
    },
    cancel_job: async (jobId) => {
      if (!cancel || cancel.id !== jobId) return false;
      cancel.token.cancelled = true;
      return true;
    },
    identity_status: async () => ({ supported: false, reason: 'Writing identity needs the desktop app.', prepared: null,
      written: null, restart_needed: false }),
    records_list: async () => structuredClone(records),
    latest_identity: async (serial) => structuredClone(records.find((r) => r.kind === 'identity' && r.serial === serial) || null),
    records_support: async () => recordsSupport(),
    records_restore_plan: async (recordId, includeIdentity) => restorePlan(recordId, includeIdentity),
    dump_support: async () => dumpSupport(),
    data_support: async () => dataSupport(),
    full_support: async () => fullSupport(),
    full_restore_plan: async (id) => fullRestorePlan(id),
    restore_points: async () => restorePoints(),
    data_restore_plan: async (id) => dataRestorePlan(id),
    install_catalog: async () => INSTALL_CATALOG.filter((r, i, all) => all.findIndex((o) => o.family === r.family) === i).map((r) => ({ ...r, path: installDownloaded.has(r.name) ? packagePath(r.name) : null })),
    identity_restore_review: async (backup) => identityRestoreReview(backup),
    install_review: async (path, wipe, rescue, backup) => installReview(path, wipe, rescue || null, backup || null),
    rescue_state: async () => {
      const rows = pcCheck().rows;
      const ok = rows.filter((r) => r.status === 'ok').length;
      return { setup: { ok, total: rows.length, ready: ok === rows.length }, devices: structuredClone(state.devices) };
    },
    pcsetup_check: async () => pcCheck(),
    update_state: async () => structuredClone(update),
    update_check: async () => {
      // ?update=new: a newer version is found, downloaded and put in place.
      const found = new URLSearchParams(location.search).get('update') === 'new';
      const send = (fields, ms) => setTimeout(() => { Object.assign(update, fields); emit({ type: 'update', ...update }); }, ms);
      send({ status: 'checking', message: '' }, 0);
      if (!found) send({ status: 'current', latest: update.current, message: 'This is the newest version.' }, 600);
      else {
        send({ status: 'downloading', latest: '0.1.1', done: 0, total: 200, message: 'Downloading version 0.1.1.' }, 600);
        send({ done: 120 }, 1200);
        send({ status: 'installed', done: 200, message: 'Version 0.1.1 is installed. It is used the next time the toolkit starts.' }, 1900);
      }
      return structuredClone(update);
    },
    update_restart: async () => {
      if (state.job && state.job.state === 'running') throw { code: 'update_refused', message: 'An operation is running. Restart the toolkit when it has finished.' };
      Object.assign(update, { status: 'current', current: update.latest || update.current, message: 'This is the newest version.' });
      emit({ type: 'update', ...update });
    },
    support_plan: async () => supportPlan(),
    support_pending: async () => structuredClone(supportPending),
    support_save: async (include, mask) => supportSave(include, mask),
    support_discard: async () => { supportPending = null; },
    open_support: async () => {},
    dump_inspect_package: async (path) => inspect(path),
    pick_package: async () => MOCK_PACKAGE,
    open_folder: async () => {},
    activity: async (limit = 500) => activity.slice(-limit),
  };
}
