// Which device state screen, if any, stands in for a device task.
const WRONG_MODES = new Set(['unauthorized', 'recovery', 'fastboot', 'unresponsive']);

/**
 * 'none' | 'chip' | 'wrongmode' | 'unsupported' for a DeviceSnapshot, or null when a task may
 * show its own screen. Service (META) and Flash modes with a serial pass: tasks put the phone there.
 */
export function deviceState(device) {
  if (!device) return 'none';
  if (!device.serial && (device.chip || device.mode === 'flash')) return 'chip';
  if (WRONG_MODES.has(device.mode)) return 'wrongmode';
  if (device.mode === 'meta' || device.mode === 'flash') return null;
  return device.supported === false ? 'unsupported' : null;
}

/** The state screen for a device task: recovery first; none while a job runs. */
export function taskState({ device, job, recovery }) {
  if (recovery) return 'recovery';
  if (job && job.state === 'running') return null;
  return deviceState(device);
}
