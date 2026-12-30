"""Offline regression: actual source normalization, mocked http, no private config."""
import ast, datetime, html, itertools, json, re, sys, types
from pathlib import Path
from unittest.mock import patch
from types import SimpleNamespace
import timing
import vacancy_flow as flow
import dot_review_handoff as handoff
import review_signal as signal

# Use actual norm() without importing core's private configuration.
m=types.ModuleType('core')
m.__dict__.update(html=html,re=re,json=json,publication_timestamp=timing.publication_timestamp)
sys.modules['core']=m
tree=ast.parse(Path(__file__).with_name('core.py').read_text())
nodes=[n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name=='norm' or
       isinstance(n,ast.Assign) and any(isinstance(t,ast.Name) and t.id=='CONTRACT' for t in n.targets)]
exec(compile(ast.Module(body=nodes,type_ignores=[]),'<actual core.norm>','exec'),m.__dict__)

base=1798650000.0
clock=itertools.count()
def tick():return base+next(clock)/100
def pub(shift=-30):return datetime.datetime.fromtimestamp(base+shift,datetime.timezone.utc).isoformat()
def vacancy(i, shift=-30, name=None):
    return {'vacancyId':i,'name':name or f'Synthetic{i}','area':{'name':'Example'},'publicationTime':{'$':pub(shift)},'company':{'visibleName':'Example'} }
def page(p,rows,more,role=None,total=None):
    c={'page':p}
    if role is not None:c['professional_role']=[role]
    result={'criteria':c,'vacancies':rows,'totalResults':len(rows) if total is None else total,
            'paging':{'next':{'page':p+1,'disabled':False}} if more else {}}
    raw='<template id="HH-Lux-InitialState">'+json.dumps({'vacancySearchResult':result})+'</template>'
    return SimpleNamespace(stdout=raw.encode()+b"\n200",returncode=0)
def get(db,id):
    row=db.execute('select * from jobs where id=?',(id,)).fetchone()
    return row,json.loads(row['data'])
def verify(t,src,kind,p):
    assert (t['feed_source'],t['feed_kind'],t['feed_page'])==(src,kind,p),t
    assert t['published']<=t['feed_request_started']<=t['feed_response_received']<=t['feed_rows_ready']<=t['ingest']<=t['enqueue_started'],t
q=flow.database(':memory:')
flow.put(q,'historyBY',None);flow.put(q,'endBY',base)
with patch.object(flow.time,'time',side_effect=tick),patch.object(flow.subprocess,'run',return_value=page(0,[vacancy(42)],False)) as network:
    assert flow.scan(q,'BY',delay=lambda s:None)==(1,1,1)
    assert network.call_count==1
    row,data=get(q,42);trace=data['_timing'].copy();verify(trace,'BY','head',0)
    # Duplicate while stage remains gemini and another after D2 must preserve recorded first timing.
    assert flow.scan(q,'BY',delay=lambda s:None)==(0,1,1)
    assert network.call_count==2 and get(q,42)[1]['_timing']==trace
    flow.move(q,42,'gemini_no',p1=0.1)
    assert flow.scan(q,'BY',delay=lambda s:None)==(0,1,1)
    assert network.call_count==3 and get(q,42)[1]['_timing']==trace
    # Fresh repost must re-enter same old policy and replace old timing only when allowed.
    network.return_value=page(0,[vacancy(42,shift=0,name='Synthetic42 Updated')],False)
    assert flow.scan(q,'BY',delay=lambda s:None)==(0,1,1) and network.call_count==4
    row,data=get(q,42)
    assert row['stage']=='gemini' and row['p1'] is None and data['_timing']['published']!=trace['published']
print('PASS: real search/public/normalization, no extra requests, same duplicate/repost behavior, first observation preserved')
q=flow.database(':memory:')
flow.put(q,'headREMOTE',list(range(100,115)));flow.put(q,'historyREMOTE',1)
p0=page(0,[vacancy(1)],True,total=17)
p1=page(1,[vacancy(i) for i in range(100,115)],True,total=17)
p2=page(2,[vacancy(2)],False,total=17)
with patch.object(flow.time,'time',side_effect=tick),patch.object(flow.subprocess,'run',side_effect=[p0,p1,p2]) as network:
    assert flow.scan(q,'REMOTE',delay=lambda s:None)==(17,2,17)
    assert network.call_count==3
    for id,kind,p in [(1,'head',0),(100,'overlap',1),(2,'history',2)]:
        verify(get(q,id)[1]['_timing'],'REMOTE',kind,p)
print('PASS: correct head/overlap/history labels, existing pagination calls exactly 3')
q=flow.database(':memory:');flow.put(q,'catalog_BY',dict(page=0,queries=['professional_role=44'],received=0,done=0,partial=0))
with patch.object(flow.time,'time',side_effect=tick),patch.object(flow.subprocess,'run',return_value=page(0,[vacancy(2)],False,role='44')) as network:
    assert flow.catalog(q,'BY')==1 and network.call_count==1
    row,data=get(q,2);verify(data['_timing'],'BY','catalog',0)
print('PASS: catalog instrumented without new requests')
qa=flow.database(':memory:');qb=flow.database(':memory:')
v=m.norm(vacancy(3))
with patch.object(flow.time,'time',return_value=base):
    flow.ingest(qa,[dict(v,_feed_timing={'feed_request_started':float('nan')})],'BY',feed_kind='head')
    flow.ingest(qb,[v],'BY')
assert get(qa,3)[1]==get(qb,3)[1]
print('PASS: unmeasured/invalid observations do not fabricate timestamps or change serialized data')
row,data=get(q,2);data2=dict(data,desc='Synthetic job',found_at=base,verified_active=base)
assert handoff.fingerprint(data2)==handoff.fingerprint({k:v for k,v in data2.items() if k!='_timing'})
assert signal.identity({'vacancy':data2})==signal.identity({'vacancy':{k:v for k,v in data2.items() if k!='_timing'}})
with patch.object(flow.time,'time',return_value=base+2):
    flow.move(q,2,'review_needed','dot_final',checked=base,data=json.dumps(data2))
    item=handoff.candidate_batch(q,set(),now=base+2)[0]
assert 'feed_response_received' not in item['timing'] and '_timing' not in item['vacancy']
print('PASS: event hashes and proposal binding unchanged, no internal feed metadata exposed to scoped shortlist')
