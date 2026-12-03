import {makeReport} from '../shared/model.mjs';
export function verify(view,ctx,query){
  const selectedBlock=Number(query.get('block_id')||1);
  view.innerHTML='<form class="card"><h2>Seleziona i log</h2><fieldset id="events"><legend>Blocco 1 · pam-demo</legend></fieldset><fieldset><legend>Verifica</legend><label class="choice"><input name="scope" type="radio" value="local" checked>Locale · L1 e L2</label><label class="choice"><input name="scope" type="radio" value="full">Completa · anche L3</label></fieldset><p class="muted" id="range"></p><button class="primary action">Avvia verifica</button><p role="alert"></p></form>';
  for(const e of ctx.fixture.events){const l=document.createElement('label');l.className='choice';const c=document.createElement('input');c.type='checkbox';c.name='event';c.value=e.position;c.checked=e.block_id===selectedBlock;l.append(c,' '+e.event_id);view.querySelector('#events').append(l);}
  const range=ctx.scenario==='missing'||ctx.scenario==='failed'?'1–2':'1';
  view.querySelector('#range').textContent='L2 verifica il blocco intero. Copertura della prova completa: '+range+'.';
  if(ctx.scenario==='pending'){view.querySelector('button').disabled=true;view.querySelector('[role=alert]').textContent='Audit sospeso durante l’ancoraggio.';}
  view.querySelector('form').onsubmit=e=>{e.preventDefault();const f=new FormData(e.target);const selection=f.getAll('event').map(p=>({block_id:1,position:Number(p)}));if(!selection.length){view.querySelector('[role=alert]').textContent='Seleziona almeno un log.';return;}
    const r=makeReport(ctx.fixture,selection,f.get('scope'),ctx.scenario,crypto.randomUUID(),new Date().toISOString());
    ctx.save(r);ctx.nav('reports?report_id='+encodeURIComponent(r.report_id));};
}
