// Entry point: renders the app chrome and the screen for the current route. A device task is
// replaced by a device state screen while the phone can't run it or a recovery is pending.
import { render } from '../vendor/preact.mjs';
import { useEffect, useState } from '../vendor/hooks.mjs';
import { html } from './html.js';
import { bridge } from './bridge.js';
import { errorText } from './format.js';
import { findRoute, DEFAULT_ROUTE } from './routes.js';
import { deviceLock, finishFirstRun, loadState, selectDevice, setRoute, setTheme, useStore } from './store.js';
import { taskState } from './deviceState.js';
import { TopBar } from './components/TopBar.js';
import { SideNav } from './components/SideNav.js';
import { ActivityDrawer } from './components/ActivityDrawer.js';
import { Welcome, FirstRun } from './screens/FirstRun.js';
import { Home } from './screens/Home.js';
import { Logs } from './screens/Logs.js';
import { Settings } from './screens/Settings.js';
import { Unavailable } from './screens/Unavailable.js';
import { Rescue } from './screens/Rescue.js';
import { PCSetup } from './screens/PCSetup.js';
import { Install } from './screens/Install.js';
import { Backup } from './screens/Backup.js';
import { Identity } from './screens/Identity.js';
import { NoDevice } from './screens/states/NoDevice.js';
import { ChipOnly } from './screens/states/ChipOnly.js';
import { WrongMode } from './screens/states/WrongMode.js';
import { Unsupported } from './screens/states/Unsupported.js';
import { Recovery } from './screens/states/Recovery.js';

// Keyed by the `module` field of each route.
const SCREENS = {
  'Home.js': Home,
  'Logs.js': Logs,
  'Settings.js': Settings,
  'Unavailable.js': Unavailable,
  'Rescue.js': Rescue,
  'PCSetup.js': PCSetup,
  'Install.js': Install,
  'Backup.js': Backup,
  'Identity.js': Identity,
  'states/Recovery.js': Recovery,
};
// Keyed by taskState().
const STATE_SCREENS = {
  none: NoDevice,
  chip: ChipOnly,
  wrongmode: WrongMode,
  unsupported: Unsupported,
  recovery: Recovery,
};

function PreviewBanner() {
  return html`<div class="preview-banner" role="status">Preview — no phone connection. Everything here is simulated.</div>`;
}

// Shown on every screen once a new version has been put in place by itself.
function UpdateBanner({ update, job }) {
  const [error, setError] = useState(null);
  if (!update || update.status !== 'installed') return null;
  const busy = job && job.state === 'running';
  const restart = () => bridge.call('update_restart').catch((e) => setError(errorText(e)));
  return html`
    <div class="update-banner" role="status">
      <span>${error || update.message}</span>
      <button type="button" class=${`btn s ${busy ? 'off' : ''}`} disabled=${busy} onClick=${restart}>Restart now</button>
    </div>`;
}

function NoBackend({ dark }) {
  return html`
    <div class=${`bx app ${dark ? 'dark' : ''}`}>
      <main class="main narrow">
        <div class="col tight">
          <span class="eyebrow">— Brax Device Toolkit</span>
          <h1 class="h1">The app could not start properly.</h1>
          <p class="lede">The window opened, but its connection to the toolkit did not. No phone can be used.
            Close the window and start the toolkit again. If this keeps happening, start it from a terminal
            and keep the output for support.</p>
        </div>
      </main>
    </div>`;
}

function App() {
  const s = useStore();
  const [firstRunStep, setFirstRunStep] = useState('welcome');
  const route = findRoute(s.route) || findRoute(DEFAULT_ROUTE);
  const state = route.device ? taskState(s) : null;
  const Screen = state ? STATE_SCREENS[state] : SCREENS[route.module];
  const dark = s.app.theme === 'dark';
  const firstRun = s.loaded && !s.app.first_run_done;
  const leaveFirstRun = (id) => {
    finishFirstRun();
    setRoute(id);
  };

  useEffect(() => { loadState(); }, []);

  if (s.backend === 'missing') return html`<${NoBackend} dark=${dark} />`;
  // The built-in JS mock (?mock) or the Python mock services (--mock): nothing reaches a phone.
  const banner = s.backend === 'mock' || s.app.simulated ? html`<${PreviewBanner} />` : null;

  if (firstRun && firstRunStep === 'welcome') {
    return html`
      <div class=${`bx app ${dark ? 'dark' : ''}`}>
        ${banner}
        <${Welcome} onNext=${() => setFirstRunStep('connect')} onSkip=${() => leaveFirstRun(DEFAULT_ROUTE)} />
      </div>`;
  }
  return html`
    <div class=${`bx app ${dark ? 'dark' : ''}`}>
      ${banner}
      <${UpdateBanner} update=${s.update} job=${s.job} />
      <${TopBar} app=${s.app} device=${s.device} devices=${s.devices}
        onToggleTheme=${() => setTheme(dark ? 'light' : 'dark')} onSelectDevice=${selectDevice} deviceLock=${deviceLock(s)} />
      <div class="body">
        <div class="side-slot"><${SideNav} route=${route.id} locked=${!!s.recovery}
          onNavigate=${firstRun ? leaveFirstRun : setRoute} /></div>
        <main class="main narrow">
          ${firstRun
            ? html`<${FirstRun} device=${s.device} onBack=${() => setFirstRunStep('welcome')} onFinish=${leaveFirstRun} />`
            : html`<${Screen} route=${route} device=${s.device} />`}
        </main>
      </div>
      <${ActivityDrawer} activity=${s.activity} job=${s.job} />
    </div>`;
}

render(html`<${App} />`, document.getElementById('root'));
