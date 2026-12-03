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
      spflash: '', data_dir: '~/BraxDeviceToolkit', simulated: true },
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
    { id: '20261130T180200Z-mock00000001', kind: 'identity', serial: 'BX3TEST000000002', created: '2026-11-30T18:02:00+00:00',
      verified: true, path: '~/BraxDeviceToolkit/snapshots/20261130T180200Z-mock00000001',
      values: { 'Serial number': 'BX3TEST000000002', 'IMEI · SIM 1': IMEI1, 'IMEI · SIM 2': IMEI2 } },
    { id: '20261102T211200Z-mock00000002', kind: 'identity', serial: 'BX3TEST000000009', created: '2026-11-02T21:12:00+00:00',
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
    if (typeof path !== 'string' || !path.trim()) throw { code: 'package_refused', message: 'Choose an SP Flash package first.' };
    let packageName = path.trim().replace(/\\/g, '/').split('/').pop();
    if (packageName.toLowerCase().endsWith('.zip')) packageName = packageName.slice(0, -4);
    const lower = packageName.toLowerCase();
    return { path: path.trim(), package_name: packageName,
      os_hint: lower.includes('iode') ? 'iodeos' : lower.includes('ubuntu') || lower.includes('ubports') ? 'ubuntu-touch' : null,
      verified: null, package_verified: false,
      warning: 'This package has no checksum file next to it, so it is not verified (simulated).',
      partitions: { ...PARTITIONS }, flash_xml: null, scatter: null };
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
      records.unshift({ id, kind: 'identity', serial, created: now.toISOString().replace(/\.\d+Z$/, '+00:00'), verified: true,
        path: `~/BraxDeviceToolkit/snapshots/${id}`, values });
      return { record_id: id, path: `~/BraxDeviceToolkit/snapshots/${id}`, serial, values, method: 'adb', normal_confirmed: true };
    }
    for (const label of BACKUP_STEPS) {
      ctx.step(label);
      if (label === BACKUP_STEPS[0]) await autoRestart(ctx);
      await ctx.sleep();
    }
    records.unshift({ id, kind: 'identity', serial, created: now.toISOString().replace(/\.\d+Z$/, '+00:00'), verified: true,
      path: `~/BraxDeviceToolkit/snapshots/${id}`, values: { 'Serial number': serial, 'IMEI · SIM 1': IMEI1, 'IMEI · SIM 2': IMEI2 } });
    return { record_id: id, method: 'meta', normal_confirmed: false };
  }

  async function dump(ctx, params) {
    const support = dumpSupport();
    ctx.step(DUMP_STEPS[0]);
    if (!support.supported) throw { message: support.reason };
    // A phone restarted by hand must be the only one connected (SP Flash reads the first one it sees).
    if (support.restart_needed && state.devices.length !== 1) throw { message: ONLY_THIS_PHONE };
    const pkg = inspect(params && params.package);
    log(pkg.warning, 'warn');
    await ctx.sleep();
    const started = new Date();
    const id = `${stamp(started)}-mockdump${String(started.getTime()).slice(-4)}`;
    ctx.setRecordDir(`~/BraxDeviceToolkit/dumps/${id}`);
    ctx.step(DUMP_STEPS[1]);
    if (support.restart_needed) {
      await autoRestart(ctx, CONNECT_TIMEOUT);
    } else {
      ctx.restartRequested();
      log('Restarting the phone into download mode (simulated)');
    }
    await ctx.sleep();
    ctx.step(DUMP_STEPS[2]);
    const names = Object.keys(PARTITIONS);
    const total = names.reduce((n, p) => n + PARTITIONS[p], 0);
    let read = 0;
    for (const [i, part] of names.entries()) {
      await ctx.sleep(STEP_MS / 2);
      read += PARTITIONS[part];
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
    records.unshift({ id, kind: 'dump', serial, created: now.toISOString().replace(/\.\d+Z$/, '+00:00'), verified: true,
      path: `~/BraxDeviceToolkit/dumps/${id}`,
      values: { 'Wi-Fi MAC': WIFI_MAC, 'Bluetooth MAC': BT_MAC, Partitions: String(names.length) } });
    ctx.step(DUMP_STEPS[4]);
    await ctx.sleep();
    const partitions = {};
    for (const part of names) partitions[part] = { size: PARTITIONS[part], sha256: fakeSha(`${id}/${part}`) };
    return { record_id: id, path: `~/BraxDeviceToolkit/dumps/${id}`, partitions,
      macs: { wifi_mac: WIFI_MAC, bt_mac: BT_MAC }, package_verified: false,
      normal_confirmed: support.restart_needed ? null : true, identity_check: identityCheck };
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

  const JOBS = { 'records.backup': backup, 'records.restore': restore, 'records.dump': dump };

  return {
    get_state: async () => ({ ...structuredClone(state), spflash_tool: tool() }),
    set_theme: async (theme) => {
      if (theme !== 'light' && theme !== 'dark') {
        throw { code: 'invalid_theme', message: `Unknown theme "${theme}"` };
      }
      state.app.theme = theme;
    },
    select_device: async (serial) => {
      const found = state.devices.find((d) => d.serial === serial);
      if (!found) throw { code: 'unknown_device', message: `No device ${serial}` };
      state.device = found;
      emit({ type: 'devices', devices: state.devices, selected: serial });
    },
    update_settings: async (changes) => {
      for (const [key, value] of Object.entries(changes || {})) {
        const ok = (key === 'first_run_done' && typeof value === 'boolean')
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
    dump_inspect_package: async (path) => inspect(path),
    pick_package: async () => MOCK_PACKAGE,
    open_folder: async () => {},
    activity: async (limit = 500) => activity.slice(-limit),
  };
}
