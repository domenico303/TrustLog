import {login} from '../login/page.mjs';
import {dashboard} from '../dashboard/page.mjs';
import {verify} from '../verify/page.mjs';
import {reports} from '../reports/page.mjs';

const root=document.querySelector('#root');
const fixture=await fetch(new URL('./fixtures.json',import.meta.url)).then(r=>r.json());
const pages={login,dashboard,verify,reports};
const names={dashboard:'Dashboard',verify:'Verifica',reports:'Report'};
const scenarios={normal:'Operativo',failed:'Blocco fallito',pending:'Conferma in attesa',offline:'RPC indisponibile',missing:'Ultimo blocco assente'};
const store=sessionStorage;
const context={
  fixture, store,
  get scenario(){return store.getItem('scenario')||'failed';},
  setScenario(value){store.setItem('scenario',value);render();},
  nav(path){location.hash=path;},
  save(report){const all=context.all();all.unshift(report);store.setItem('reports',JSON.stringify(all));},
  all(){return JSON.parse(store.getItem('reports')||'[]');}
};
function render(){
  const [route,query='']=location.hash.slice(1).split('?');
  const signed=store.getItem('demo-session')==='1';
  const page=signed ? (Object.hasOwn(names,route)?route:'dashboard') : 'login';
  if(page==='login'){login(root,context);return;}
  root.innerHTML='<div class="shell '+page+'"><aside class="side"><strong class="brand"><span class="mark">T</span>TrustLog</strong><nav></nav><button id="leave">Esci</button></aside><section class="main '+page+'"><div class="top"><b>Console V3 · Simulazione locale</b><label>Scenario demo <select id="state"></select></label></div><div class="headline"><h1></h1></div><div id="view"></div></section></div>';
  for(const [key,text] of Object.entries(names)){const link=document.createElement('a');link.textContent=text;link.href='#'+key;if(key===page)link.setAttribute('aria-current','page');root.querySelector('nav').append(link);}
  root.querySelector('h1').textContent=names[page];
  const state=root.querySelector('#state');for(const [v,t] of Object.entries(scenarios))state.add(new Option(t,v));state.value=context.scenario;state.onchange=()=>context.setScenario(state.value);
  root.querySelector('#leave').onclick=()=>{store.removeItem('demo-session');location.hash='login';render();};
  pages[page](root.querySelector('#view'),context,new URLSearchParams(query));
}
window.addEventListener('hashchange',render);
render();
