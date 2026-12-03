// Built-in stand-in for the Python Api, used when the page runs without pywebview.
// It mirrors the Api method names and the DeviceSnapshot field names.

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

function clock() {
  return new Date().toTimeString().slice(0, 8);
}

export function createMockApi(emit) {
  const state = {
    app: { version: '0.1.0-beta', platform: 'Preview without Python', theme: 'light' },
    device: MOCK_DEVICE,
    devices: [MOCK_DEVICE],
    job: null,
    recovery: null,
  };
  const activity = [
    { ts: clock(), msg: 'Running with the built-in preview device — no phone is connected', level: 'info' },
    { ts: clock(), msg: `Read device info: BraX3 · ${MOCK_DEVICE.os_label} · bootloader locked · battery ${MOCK_DEVICE.battery}%`, level: 'ok' },
  ];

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
    activity: async (limit = 500) => activity.slice(-limit),
  };
}
