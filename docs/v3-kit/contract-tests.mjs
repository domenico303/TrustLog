import test from 'node:test';
import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import {makeReport} from '../../backend/app/static/v3/shared/model.mjs';
const base=new URL('../../backend/app/static/v3/',import.meta.url);
const fixture=JSON.parse(await readFile(new URL('shared/fixtures.json',base)));
const selection=[{block_id:1,position:0}];
for(const [scope,scenario,verdict] of [
  ['local','offline','not_requested'],['full','normal','passed'],
  ['full','missing','anomalous'],['full','offline','inconclusive'],
  ['full','failed','inconclusive']
]){
  test(scope+'/'+scenario,()=>{
    const r=makeReport(fixture,selection,scope,scenario,'audit-1','2026-12-01T10:00:00Z');
    assert.equal(r.report_id,'audit-1');assert.equal(r.levels.L3,verdict);
    assert.deepEqual(r.selection,selection);
    if(scope==='local')assert.equal(r.chain_view,null);
    if(scenario==='missing')assert.deepEqual(r.coverage.missing_ids,[2]);
  });
}
test('fixtures: fonte, cardinalità e motivo persistito',()=>{
  assert.equal(fixture.confirmed.source_id,'pam-demo');assert.equal(fixture.confirmed.event_count,fixture.events.length);
  assert.ok(fixture.failed.reason);assert.equal(fixture.inconclusive.levels.L3,'inconclusive');
});
test('quattro moduli indipendenti e caricabili',async()=>{
  for(const name of ['login','dashboard','verify','reports']){
    assert.equal(typeof (await import(new URL(name+'/page.mjs',base)))[name],'function');
  }
});
