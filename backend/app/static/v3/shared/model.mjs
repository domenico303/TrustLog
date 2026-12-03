// Modello esclusivamente dimostrativo. La release usa le API autenticate.
export function makeReport(fixture, selection, scope, scenario, id, timestamp) {
  if (!selection.length || !['local', 'full'].includes(scope)) throw Error('Selezione o modalità non valida');
  const full = scope === 'full';
  const unavailable = full && scenario === 'offline';
  const missing = full && scenario === 'missing';
  const pending = full && scenario === 'failed';
  const verdict = !full ? 'not_requested' : unavailable || pending ? 'inconclusive' : missing ? 'anomalous' : 'passed';
  const issue = unavailable ? 'rpc_unavailable' : missing ? 'missing_local_block' : pending ? 'unconfirmed' : null;
  return {
    ...fixture.inconclusive, report_id:id, checked_at:timestamp, selection, scope,
    mode:scenario === 'failed' ? 'diagnostic' : 'ordinary',
    range:{first:1,last:missing || pending ? 2 : 1},
    levels:{L1:'passed',L2:'passed',L3:verdict},
    chain_view:full && !unavailable ? {chain_id:11155111,contract:'fixture',height:100,block_ref:'fixture-hash',last_id:missing?2:1}:null,
    coverage:{expected_ids: !full || unavailable ? [] : missing ? [1,2] : [1],examined_ids:[1],missing_ids:missing?[2]:[],unchecked_ids:unavailable?[1]:pending?[2]:[]},
    findings: issue ? [{level:3,verdict,code:issue,block_id:unavailable?1:2,position:null}] : []
  };
}
