// Shown while a job waits for the user to restart the phone by hand (job.awaiting_restart,
// set by app/services/meta.enter_meta for firmware without ADB, such as Ubuntu Touch, and by
// the factory partitions backup, which needs the phone in download mode: mode="download"), or to
// unlock its screen (job.awaiting_unlock: an Ubuntu Touch phone with ADB on then restarts by itself,
// see app/services/restart.py; there is no countdown, and the manual prompt follows if it does not).
import { useEffect, useState } from '../../vendor/hooks.mjs';
import { html } from '../html.js';
import { Note } from './Note.js';

// Must match the boot_meta_from_preloader timeout in device_connection.py. Download mode shows no
// countdown: SP Flash Tool's connect timeout (spflash_dump.run_dump) runs from the tool's start, not
// from this prompt, which may come later (after a failed adb reboot), so a number here would be wrong.
const SERVICE_SECONDS = 120;

function Countdown({ seconds }) {
  const [left, setLeft] = useState(seconds);
  useEffect(() => {
    const timer = setInterval(() => setLeft((n) => Math.max(0, n - 1)), 1000);
    return () => clearInterval(timer);
  }, []);
  const text = `${Math.floor(left / 60)}:${String(left % 60).padStart(2, '0')}`;
  return html`<span class="v">${text}</span>`;
}

export function RestartHint({ job, mode = 'service' }) {
  if (job.awaiting_unlock && !job.awaiting_restart) {
    return html`
      <${Note} tone="warn" title="Unlock the phone's screen — it will restart automatically.">
        Ubuntu Touch restarts by itself only while its screen is unlocked. Leave the cable in.<//>`;
  }
  if (mode === 'download') {
    return html`
      <${Note} tone="warn" title="Restart the phone yourself now.">
        Hold the power button until the phone restarts and leave the cable in. SP Flash Tool catches the phone in
        download mode while it starts, then reads it.<//>`;
  }
  // After an automatic restart that was not confirmed (job.restart_requested) the toolkit has been
  // waiting for a while already, so a full countdown would be wrong: none is shown then.
  return html`
    <${Note} tone="warn" title="Restart the phone yourself now.">
      Hold the power button until the phone restarts and leave the cable in. Ubuntu Touch enters service mode only
      while it starts, so the toolkit catches it then.${job.restart_requested ? null : html` Waiting <${Countdown}
        key=${`${job.id}-${job.step}`} seconds=${SERVICE_SECONDS} /> more.`}<//>`;
}
