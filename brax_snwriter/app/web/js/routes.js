// Sidebar order. `module` is the file under js/screens/ that renders the route.
export const ROUTES = [
  { id: 'home', label: 'Home', module: 'Placeholder.js' },
  { id: 'pcsetup', label: 'PC Setup', module: 'Unavailable.js' },
  { id: 'backup', label: 'Backup & Restore', module: 'Placeholder.js' },
  { id: 'install', label: 'Install OS', module: 'Unavailable.js' },
  { id: 'rescue', label: 'Rescue', module: 'Unavailable.js' },
  { id: 'identity', label: 'Identity', module: 'Placeholder.js' },
  { id: 'logs', label: 'Logs & Support', module: 'Placeholder.js' },
  { id: 'settings', label: 'Settings & About', module: 'Placeholder.js' },
];

export const DEFAULT_ROUTE = 'home';

export function findRoute(id) {
  return ROUTES.find((route) => route.id === id) || null;
}
