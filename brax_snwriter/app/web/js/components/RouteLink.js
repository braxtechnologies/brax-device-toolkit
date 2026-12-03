// An in-app link to a route; renders as a plain link or, with className, as a button or choice.
import { html } from '../html.js';
import { setRoute } from '../store.js';

export function RouteLink({ to, className = '', onClick = null, children }) {
  const go = (e) => {
    e.preventDefault();
    if (onClick) onClick();
    setRoute(to);
  };
  return html`<a class=${className} href=${`#${to}`} onClick=${go}>${children}</a>`;
}
