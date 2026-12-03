export function reports(view,ctx,query){
  view.innerHTML='<section class="card"><h2>Blocchi ancorati</h2><div class="scroll"><table><thead><tr><th>Blocco</th><th>Fonte</th><th>Log</th><th>Ultima verifica</th></tr></thead><tbody><tr></tr></tbody></table></div></section><section class="card"><h2>Storico verifiche</h2><div id="list"></div></section><div id="detail"></div>';
  const all=ctx.all(),b=ctx.fixture.confirmed;
  const row=view.querySelector('tbody tr');for(const val of [b.block_id,b.source_id,b.event_count,all[0]?.checked_at||'Mai verificato']){const c=row.insertCell();c.textContent=val;}
  for(const r of all){const p=document.createElement('p'),a=document.createElement('a');a.textContent=r.checked_at+' · '+(r.scope==='full'?'Audit completo':'Audit locale');a.href='#reports?report_id='+encodeURIComponent(r.report_id);p.append(a);view.querySelector('#list').append(p);}
  if(!all.length)view.querySelector('#list').textContent='Nessun audit eseguito.';
  const id=query.get('report_id');if(!id)return;
  const r=all.find(x=>x.report_id===id);const el=view.querySelector('#detail');if(!r){el.textContent='Rapporto non trovato.';return;}
  const labels={passed:'Superato',anomalous:'Anomalia',inconclusive:'Inconclusivo',not_requested:'Non richiesto'};
  el.innerHTML='<section class="card result"><h2>Dettaglio report</h2><div></div></section>';const content=el.querySelector('.result div');
  for(const t of ['Fonte '+r.source_id+' · '+r.selection.length+' log selezionati','Intervallo '+r.range.first+'–'+r.range.last,...Object.entries(r.levels).map(([k,v])=>k+' · '+labels[v]),...r.findings.map(f=>'Blocco '+f.block_id+' · '+({missing_local_block:'Assente nel database',rpc_unavailable:'Nodo Sepolia irraggiungibile',unconfirmed:'Ancoraggio non confermato'}[f.code]||f.code))]){const p=document.createElement('p');p.textContent=t;content.append(p);}
}
