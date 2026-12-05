import { liveDashboard } from "./live.mjs";

export function dashboard(view, ctx) {
    if (ctx.dashboardMode === "live") {
        return liveDashboard(view);
    }
    return demoDashboard(view, ctx);
}

function demoDashboard(view,ctx){
  const failed=ctx.scenario==='failed',pending=ctx.scenario==='pending';
  const b=ctx.fixture.confirmed;
  view.innerHTML='<div class="stats"><div class="stat"><small>Blocchi confermati</small><b>1</b></div><div class="stat"><small>Log ancorati</small><b>2</b></div><div class="stat"><small>Acquisizioni</small><p id="gate"></p></div></div><div id="incident"></div><section class="card"><h2>Ultimi ancoraggi</h2><p id="block"></p><a class="btn" href="#verify?block_id=1">Verifica questi log</a> <a href="#reports">Apri report</a></section>';
  view.querySelector('#block').textContent='Blocco '+b.block_id+' · '+b.source_id+' · '+b.event_count+' log · '+b.confirmed_at;
  view.querySelector('#gate').textContent=failed||pending?'Sospese':'Aperte';
  const area=view.querySelector('#incident');
  if(failed){area.innerHTML='<section class="alert"><h2>Critico · Blocco 2 non ancorato</h2><p></p><button>Simula recupero</button></section>';area.querySelector('p').textContent=ctx.fixture.failed.reason;area.querySelector('button').onclick=()=>ctx.setScenario('pending');}
  if(pending)area.innerHTML='<section class="card"><span class="pill wait">In attesa</span><p>Blocco 2 in attesa della conferma della rete.</p></section>';
}
