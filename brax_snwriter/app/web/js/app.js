// Entry point: renders the app chrome and the screen for the current route.
import { render } from '../vendor/preact.mjs';
import { useEffect } from '../vendor/hooks.mjs';
import { html } from './html.js';
import { findRoute, DEFAULT_ROUTE } from './routes.js';
import { loadState, selectDevice, setRoute, setTheme, useStore } from './store.js';
import { TopBar } from './components/TopBar.js';
import { SideNav } from './components/SideNav.js';
import { ActivityDrawer } from './components/ActivityDrawer.js';
import { Placeholder } from './screens/Placeholder.js';
import { Unavailable } from './screens/Unavailable.js';
import { Backup } from './screens/Backup.js';
import { Identity } from './screens/Identity.js';

// Keyed by the `module` field of each route.
const SCREENS = {
  'Placeholder.js': Placeholder,
  'Unavailable.js': Unavailable,
  'Backup.js': Backup,
  'Identity.js': Identity,
};

function App() {
  const s = useStore();
  const route = findRoute(s.route) || findRoute(DEFAULT_ROUTE);
  const Screen = SCREENS[route.module];
  const dark = s.app.theme === 'dark';

  useEffect(() => { loadState(); }, []);

  return html`
    <div class=${`bx app ${dark ? 'dark' : ''}`}>
      <${TopBar} app=${s.app} device=${s.device} devices=${s.devices}
        onToggleTheme=${() => setTheme(dark ? 'light' : 'dark')} onSelectDevice=${selectDevice} />
      <div class="body">
        <div class="side-slot"><${SideNav} route=${route.id} locked=${!!s.recovery} onNavigate=${setRoute} /></div>
        <main class="main narrow"><${Screen} route=${route} /></main>
      </div>
      <${ActivityDrawer} activity=${s.activity} job=${s.job} />
    </div>`;
}

render(html`<${App} />`, document.getElementById('root'));
