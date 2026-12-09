// Shown while a job waits for the phone to restart:
// - job.awaiting_unlock: an Ubuntu Touch phone with ADB on restarts by itself once its screen is
//   unlocked (app/services/restart.py); a Power restart is caught as well, so both are offered.
// - job.awaiting_restart: the user restarts the phone by hand (app/services/meta.enter_meta for
//   Ubuntu Touch, and the factory partitions backup, which needs download mode: mode="download").
// job.restart_deadline (epoch seconds, sent with either prompt) is when the toolkit stops waiting for
// the phone: the preloader watch or SP Flash Tool's connect timeout. The countdown runs to it and is
// hidden when the job sends none.
import { useEffect, useState } from '../../vendor/hooks.mjs';
import { html } from '../html.js';
import { Note } from './Note.js';

const secondsLeft = (deadline) => Math.max(0, Math.round(deadline - Date.now() / 1000));

function Countdown({ deadline }) {
  const [left, setLeft] = useState(secondsLeft(deadline));
  useEffect(() => {
    setLeft(secondsLeft(deadline));
    const timer = setInterval(() => setLeft(secondsLeft(deadline)), 1000);
    return () => clearInterval(timer);
  }, [deadline]);
  const text = `${Math.floor(left / 60)}:${String(left % 60).padStart(2, '0')}`;
  return html`<span class="v">${text}</span>`;
}

function waiting(job) {
  return typeof job.restart_deadline === 'number'
    ? html` Waiting <${Countdown} deadline=${job.restart_deadline} /> more.` : null;
}

export function RestartHint({ job, mode = 'service' }) {
  if (job.awaiting_unlock && !job.awaiting_restart) {
    return html`
      <${Note} tone="warn" title="Unlock the phone's screen and it restarts by itself, or hold Power to restart it now.">
        Leave the cable in; the toolkit catches the phone either way.${waiting(job)}<//>`;
  }
  if (mode === 'rescue') {
    return html`
      <${Note} tone="warn" title="Restart the phone now.">
        Hold Power for 10–15 seconds until the phone restarts, and leave the cable in. If the screen stays dark and
        nothing happens, unplug the cable, wait a few seconds and plug it in again. The toolkit catches the phone
        in download mode while it starts.${waiting(job)}<//>`;
  }
  if (mode === 'download') {
    return html`
      <${Note} tone="warn" title="Restart the phone yourself now.">
        Hold the power button until the phone restarts and leave the cable in. SP Flash Tool catches the phone in
        download mode while it starts, then reads it.${waiting(job)}<//>`;
  }
  return html`
    <${Note} tone="warn" title="Restart the phone yourself now.">
      Hold the power button until the phone restarts and leave the cable in. Ubuntu Touch enters service mode only
      while it starts, so the toolkit catches it then.${waiting(job)}<//>`;
}
