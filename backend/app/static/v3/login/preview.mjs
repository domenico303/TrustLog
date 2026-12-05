import {login, logout} from './page.mjs';
import {createSession} from './session.mjs';
import {dashboard} from '../dashboard/page.mjs';
import {verify} from '../verify/page.mjs';
import {reports} from '../reports/page.mjs';

const root = document.querySelector('#root');
const fixture = await fetch('../shared/fixtures.json').then(r => r.json());
const pages = {dashboard, verify, reports};
const titles = {dashboard:'Dashboard', verify:'Verifica', reports:'Report'};
let generation = 0;
let saved = [];
let scenario = 'normal';
function nav(path) { location.hash = path; }
function expired() {
  saved = [];
  if (location.hash === '#login') render();
  else nav('login');
}
const session = createSession({expired});
const ctx = {session, nav, fixture, get scenario() { return scenario; },
  setScenario(value) { scenario = value; render(); },
  all:() => saved, save:report => saved.unshift(report)};

async function render() {
  const turn = ++generation;
  const [route, query] = location.hash.slice(1).split('?');
  root.replaceChildren();
  try {
    const actor = await session.current();
    if (turn !== generation) return;
    if (!actor) {
      if (route !== 'login') { expired(); return; }
      login(root, ctx);
      return;
    }
    if (!Object.hasOwn(pages, route)) { nav('dashboard'); return; }
    root.innerHTML = '<div class="shell"><aside class="side"><strong>TrustLog</strong><nav><a href="#dashboard">Dashboard</a><a href="#verify">Verifica</a><a href="#reports">Report</a></nav><button id="leave">Esci</button></aside><section class="main"><h1></h1><p role="alert"></p><div id="view"></div></section></div>';
    root.querySelector('h1').textContent = titles[route];
    logout(root.querySelector('#leave'), session, msg => root.querySelector('[role=alert]').textContent = msg);
    pages[route](root.querySelector('#view'), ctx, new URLSearchParams(query));
  } catch {
    if (turn !== generation) return;
    root.textContent = 'Servizio non disponibile. Ricarica la pagina per riprovare.';
  }
}
async function recheck() {
  if (!root.querySelector('#leave')) return;
  try { if (!await session.current()) expired(); } catch { render(); }
}
window.addEventListener('hashchange', render);
window.addEventListener('pageshow', render);
window.addEventListener('focus', recheck);
setInterval(recheck, 15000);
render();
