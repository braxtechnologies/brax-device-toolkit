// Tasks that are not part of this build yet.
import { html } from '../html.js';
import { Note } from '../components/Note.js';

export function Unavailable({ route }) {
  return html`
    <div class="col tight">
      <span class="eyebrow">— ${route.label}</span>
      <h1 class="h1">${route.label}</h1>
    </div>
    <${Note} tone="info" title="Coming in a later 0.1.0-beta build.">
      This task is not available in this version of the toolkit yet.
    <//>`;
}
