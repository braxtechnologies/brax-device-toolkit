// Sidebar order. `module` is the file under js/screens/ that renders the route. A `device` route
// is a device task: app.js shows a device state screen instead while the phone can't run it.
export const ROUTES = [
  { id: 'home', label: 'Home', module: 'Home.js' },
  { id: 'pcsetup', label: 'PC Setup', module: 'Unavailable.js' },
  { id: 'backup', label: 'Backup & Restore', module: 'Backup.js', device: true },
  { id: 'install', label: 'Install OS', module: 'Unavailable.js' },
  { id: 'rescue', label: 'Rescue', module: 'Unavailable.js' },
  { id: 'identity', label: 'Identity', module: 'Identity.js', device: true },
  { id: 'logs', label: 'Logs & Support', module: 'Logs.js' },
  { id: 'settings', label: 'Settings & About', module: 'Settings.js' },
];

// Reached from Home and the task screens, not from the sidebar.
export const RECOVERY_ROUTE = { id: 'recovery', label: 'Recovery', module: 'states/Recovery.js' };

export const DEFAULT_ROUTE = 'home';

export function findRoute(id) {
  return ROUTES.find((route) => route.id === id) || (id === RECOVERY_ROUTE.id ? RECOVERY_ROUTE : null);
}
