// Built-in stand-in for the Python Api, used only when the page URL asks for it with ?mock
// (a preview in a plain browser; the app shows a "Preview" banner). It mirrors the Api method
// names and the DeviceSnapshot field names. Like BX_MOCK in app/mock.py,
// ?mock=normal|none|chip|unauthorized|baseos|recovery picks the state (normal by default).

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
};
const MOCK_RECOVERY = { job_id: 'mock00000001', kind: 'identity.write', started: '2026-12-03T09:41:52+00:00', record_dir: null };

function scenario() {
  const name = new URLSearchParams(window.location.search).get('mock') || 'normal';
  return SCENARIOS[name] ? name : 'normal';
}

function clock() {
  return new Date().toTimeString().slice(0, 8);
}

export function createMockApi(emit) {
  const name = scenario();
  const devices = SCENARIOS[name];
  const state = {
    app: { version: '0.1.0', platform: 'Preview without Python', theme: 'light', first_run_done: true, adb: '',
      data_dir: '~/BraxDeviceToolkit', simulated: true },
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
    activity.push({ ts: clock(), msg: `Read device info: BraX3 · ${MOCK_DEVICE.os_label} · bootloader locked · battery ${MOCK_DEVICE.battery}%`, level: 'ok' });
  }

  return {
    get_state: async () => structuredClone(state),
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
        const ok = (key === 'first_run_done' && typeof value === 'boolean') || (key === 'adb' && typeof value === 'string');
        if (!ok) throw { code: 'invalid_setting', message: `"${key}" cannot be set to ${JSON.stringify(value)}` };
      }
      Object.assign(state.app, changes);
    },
    clear_recovery: async (note) => {
      state.recovery = null;
      const entry = { ts: clock(), msg: note ? `Recovery cleared: ${note}` : 'Recovery cleared', level: 'warn' };
      activity.push(entry);
      emit({ type: 'activity', ...entry });
    },
    latest_identity: async () => null,
    records_support: async () => ({ supported: false, reason: 'Backups need the desktop app.', operations: [], restart_needed: false }),
    open_folder: async () => {},
    activity: async (limit = 500) => activity.slice(-limit),
  };
}
