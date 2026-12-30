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


# Prior page0 observation regression; no provider HTTP.
import datetime as dt
import json
from types import SimpleNamespace
from unittest.mock import patch
import vacancy_flow as flow

BASE=1798650000.0
clock=[BASE]
def now(): return clock[0]
def delay(s): clock[0]+=s
def vacancy(i,shift,name=None):
    ts=BASE+shift
    return dict(id=i,name=name or f"Synthetic{i}",pub=dt.datetime.fromtimestamp(ts,dt.timezone.utc).isoformat(),
                publication_ts=ts,company="fixture")
def fetcher(pages,calls):
    def fetch(src,page):
        calls.append((src,page))
        nxt=pages.pop(0)
        if isinstance(nxt,Exception): raise nxt
        assert (src,page)==nxt[:2]
        rows,total,more=nxt[2:]
        start=now(); delay(2.6)
        stamped=flow.stamp_feed_rows([dict(r) for r in rows],{"feed_request_started":start,"feed_response_received":now()},page)
        return stamped,total,more
    return fetch
def db():
    q=flow.database(":memory:")
    for src in flow.SOURCES:
        flow.put(q,"history"+src,None);flow.put(q,"end"+src,BASE)
    return q
def data(q,i):
    row=q.execute("select first,stage,data from jobs where id=?",(i,)).fetchone()
    return row,json.loads(row["data"])
def scan(q,pages,src="BY"):
    calls=[]; n=flow.scan(q,src,fetch=fetcher(list(pages),calls),delay=delay)
    assert calls==[(x[0],x[1]) for x in pages]
    return n

with patch.object(flow.time,"time",side_effect=now):
    # A complete, nonempty previous page includes all returned IDs.
    q=db()
    assert scan(q,[("BY",0,[vacancy(1,-50),vacancy(2,-100)],2,False)])==(2,1,2)
    prev=flow.get(q,"head_observationBY")
    assert prev["complete"] is True and prev["sorted"] is True and prev["ids"]==[1,2]
    delay(25)
    scan(q,[("BY",0,[vacancy(3,-60),vacancy(1,-50)],2,False)])
    first,t=data(q,3); assert t["_timing"]["prior_head_status"]=="not_returned_complete"
    assert t["_timing"]["prior_head_response_received"]==prev["response"] and t["_timing"]["feed_version"]=="initial"
    assert first["first"]==t["_timing"]["ingest"]
    # Repost and rename markers change telemetry, not the existing identity key/terminal rules.
    flow.move(q,3,"gpt_no",p1=.2); old_first=first["first"]
    delay(25); scan(q,[("BY",0,[vacancy(3,10,"updated")],1,False)])
    row,t=data(q,3)
    assert row["stage"]=="gemini" and row["first"]==old_first
    assert t["_timing"]["feed_version"]=="repost" and t["_timing"]["first_ingest"]==old_first
    trace=t["_timing"].copy()
    delay(25); scan(q,[("BY",0,[vacancy(3,10,"updated")],1,False)])
    assert data(q,3)[1]["_timing"]==trace
    delay(25); scan(q,[("BY",0,[vacancy(3,10,"renamed")],1,False)])
    assert data(q,3)[1]["_timing"]["feed_version"]=="rename"
    flow.move(q,3,"needs_visibility"); trace=data(q,3)[1]["_timing"].copy()
    delay(25); scan(q,[("BY",0,[vacancy(3,60,"again")],1,False)])
    assert data(q,3)[0]["stage"]=="needs_visibility" and data(q,3)[1]["_timing"]==trace
    q.close()

    # Sorted, partial head can show absent ID only inside its strict publication range.
    q=db(); delay(25)
    scan(q,[("REMOTE",0,[vacancy(11,-20),vacancy(12,-100)],10,True)],"REMOTE")
    prev=flow.get(q,"head_observationREMOTE")
    delay(25)
    scan(q,[("REMOTE",0,[vacancy(13,-50),vacancy(14,-150)],10,True),
            ("REMOTE",1,[vacancy(11,-20),vacancy(12,-100),vacancy(15,-80)],10,False)],"REMOTE")
    assert data(q,13)[1]["_timing"]["prior_head_status"]=="not_returned_in_range"
    assert data(q,14)[1]["_timing"]["prior_head_status"]=="unknown"
    assert "prior_head_status" not in data(q,15)[1]["_timing"]
    assert flow.get(q,"head_observationREMOTE")["ids"]==[13,14] # overlap cannot replace page0 snapshot
    q.close()

    # Empty, partial unsorted, invalid range, and before guard are conservative.
    q=db(); delay(25)
    scan(q,[("BY",0,[],0,False)])
    assert flow.get(q,"head_observationBY")["count"]==0
    delay(25); scan(q,[("BY",0,[vacancy(21,-40)],1,False)])
    assert data(q,21)[1]["_timing"]["prior_head_status"]=="unknown"
    q.close()
    q=db(); delay(25)
    scan(q,[("BY",0,[vacancy(31,-120),vacancy(32,-10)],10,True)])
    assert flow.get(q,"head_observationBY")["sorted"] is False
    delay(25)
    scan(q,[("BY",0,[vacancy(33,-60)],1,False)])
    assert data(q,33)[1]["_timing"]["prior_head_status"]=="unknown"
    previous=flow.get(q,"head_observationBY")
    v=vacancy(34,-80);v["_feed_timing"]={"feed_request_started":previous["response"]-1}
    assert flow._prior_head_context(v,previous)=={"prior_head_status":"unknown"}
    v=vacancy(35,now()-BASE+2); v=flow.stamp_feed_rows([v],{"feed_request_started":now(),"feed_response_received":now()},0)[0]
    assert flow._prior_head_context(v,previous)["prior_head_status"]=="published_after_prior"
    q.close()

    # Normal entry point retains head/history order, exact provider calls and source minimum.
    q=db(); delay(25)
    flow.put(q,"historyBY",20);flow.put(q,"historyREMOTE",20)
    pages=[("BY",0,[vacancy(51,-50)],15,True),("BY",20,[vacancy(52,-80)],15,True),
           ("REMOTE",0,[vacancy(53,-50)],15,True),("REMOTE",20,[vacancy(54,-80)],15,True)]
    calls=[]; original=flow.scan; fetch=fetcher(pages,calls)
    with patch.object(flow,"scan",side_effect=lambda d,src:original(d,src,fetch=fetch,delay=delay)):
        flow.search_tick(q,SimpleNamespace(log=lambda *_:None))
        flow.search_tick(q,SimpleNamespace(log=lambda *_:None))
    assert calls==[("BY",0),("BY",20),("REMOTE",0),("REMOTE",20)]
    q.close()

    # Exact original scan order and failure: BY archive error still skips REMOTE; metadata only.
    q=db(); delay(25)
    flow.put(q,"historyBY",20)
    pages=[("BY",0,[vacancy(41,-50)],15,True),RuntimeError("site 503")]
    calls=[]; original=flow.scan
    fetch=fetcher(pages,calls)
    with patch.object(flow,"scan",side_effect=lambda d,src:original(d,src,fetch=fetch,delay=delay)):
        try: flow.search_tick(q,SimpleNamespace(log=lambda *_:None))
        except RuntimeError as exc:
            assert str(exc)=="site 503" and calls==[("BY",0),("BY",20)]
            assert flow.feed_error_status(exc,now())=={"source":"BY","lane":"history","page":20,"at":now()}
        else: raise AssertionError("existing error/backoff behavior must be retained")
    assert flow.get(q,"head_observationBY")["ids"]==[41]
    assert flow.get(q,"head_observationREMOTE") is None
    q.close()
print("PASS: prior page0 guard, complete/empty/unsorted/overlap, repost/rename, late feed eligibility, exact call order and archive error marker; no HTTP")
