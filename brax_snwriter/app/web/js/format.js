// Small formatting helpers shared by the screens.

/** An ISO timestamp as a short local date and time; '—' when there is none. */
export function when(iso) {
  if (!iso) return '—';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleString(undefined, { day: '2-digit', month: 'short', year: 'numeric', hour: '2-digit', minute: '2-digit' });
}

/** The error of a failed job. The title of a refused job already says nothing was written. */
export function failure(job) {
  return job.nothing_written ? String(job.error || '').replace(/\s*Nothing was written to the phone\.$/, '') : job.error;
}

/** The message of a rejected bridge call. */
export function errorText(err) {
  return (err && err.message) || String(err);
}

/** The local clock time (HH:MM:SS) of an ISO timestamp from Python; other strings pass through unchanged. */
export function clock(ts) {
  if (!/^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d/.test(ts || '')) return ts;
  const d = new Date(ts); // an offset (+00:00, +05:30, Z) is honoured; without one it is local time
  if (Number.isNaN(d.getTime())) return ts;
  return [d.getHours(), d.getMinutes(), d.getSeconds()].map((n) => String(n).padStart(2, '0')).join(':');
}
