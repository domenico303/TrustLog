import {login, logout} from '../login/page.mjs';
import {createSession} from '../login/session.mjs';
import {liveDashboard} from '../dashboard/live.mjs';
import {verify} from '../verify/page.mjs';
import {reports} from '../reports/page.mjs';

const root = document.querySelector('#root');
const titles = {dashboard: 'Dashboard', verify: 'Verifica', reports: 'Report'};
let revision = 0;
let dispose;

function signedOut() {
  if (location.hash !== '#login') location.hash = 'login';
  else void render();
}
const session = createSession({expired: signedOut});
const ctx = {
  session, nav: path => { location.hash = path; },
  api: {
    get: (path, options) => session.api(path, options),
    post: (path, body, options) => session.api(path, {...options, method: 'POST', body}),
  },
  onUnauthorized: signedOut, onSessionExpired: signedOut,
};

async function render() {
  const ticket = ++revision;
  if (dispose) { dispose(); dispose = undefined; }
  root.replaceChildren();
  try {
    const admin = await session.current();
    if (ticket !== revision) return;
    if (!admin) {
      if (location.hash !== '#login') history.replaceState(null, '', '#login');
      login(root, ctx);
      return;
    }
    const [route, query = ''] = location.hash.slice(1).split('?');
    const page = Object.hasOwn(titles, route) ? route : 'dashboard';
    if (route !== page) history.replaceState(null, '', '#dashboard');
    root.innerHTML = '<div class="shell"><aside class="side"><strong class="brand">TrustLog</strong><nav></nav><button id="leave">Esci</button></aside><section class="main"><div class="headline"><h1></h1><div id="head-status"></div></div><p role="alert"></p><div id="view"></div></section></div>';
    root.querySelector('.shell').classList.add(page);
    root.querySelector('.main').classList.add(page);
    root.querySelector('h1').textContent = titles[page];
    for (const [key, title] of Object.entries(titles)) {
      const link = document.createElement('a');
      link.textContent = title;
      link.href = '#' + key;
      if (key === page) link.setAttribute('aria-current', 'page');
      root.querySelector('nav').append(link);
    }
    logout(root.querySelector('#leave'), session,
      message => { root.querySelector('[role=alert]').textContent = message; });
    const view = root.querySelector('#view');
    if (page === 'dashboard') dispose = liveDashboard(view, signedOut,
      id => session.api(`/api/v3/admin/blocks/${encodeURIComponent(id)}/recover`, {method: 'POST'}));
    else await ({verify, reports})[page](view, ctx, new URLSearchParams(query));
  } catch {
    if (ticket === revision) root.textContent = 'Console non disponibile. Ricarica la pagina per riprovare.';
  }
}
window.addEventListener('hashchange', render);
void render();
