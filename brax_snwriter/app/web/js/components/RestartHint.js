// Shown while a job waits for the user to restart the phone by hand (job.awaiting_restart,
// set by app/services/meta.enter_meta for firmware without ADB, such as Ubuntu Touch, and by
// the factory partitions backup, which needs the phone in download mode: mode="download").
import { useEffect, useState } from '../../vendor/hooks.mjs';
import { html } from '../html.js';
import { Note } from './Note.js';

// Must match the boot_meta_from_preloader timeout in device_connection.py and, for download
// mode, the connect_timeout of spflash_dump.run_dump.
const RESTART_SECONDS = { service: 120, download: 180 };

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
  const why = mode === 'download'
    ? 'SP Flash Tool catches the phone in download mode while it starts, then reads it.'
    : 'Ubuntu Touch enters service mode only while it starts, so the toolkit catches it then.';
  return html`
    <${Note} tone="warn" title="Restart the phone yourself now.">
      Hold the power button until the phone restarts and leave the cable in. ${why} Waiting <${Countdown}
        key=${`${job.id}-${job.step}`} seconds=${RESTART_SECONDS[mode] || RESTART_SECONDS.service} /> more.<//>`;
}
