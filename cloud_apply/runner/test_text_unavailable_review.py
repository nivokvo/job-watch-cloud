"""Offline regression: exhausted text failures go to review, never to sender."""
import json,time
from types import SimpleNamespace
from unittest.mock import patch
import vacancy_flow as flow
import review_inbox as inbox
from dot_review_handoff import fingerprint

NOW=time.time()
class MockText:
    def __init__(self,*responses):self.responses=list(responses);self.calls=0
    def prescore(self,_,vs):self.calls+=1;return self.responses.pop(0)

def work(*responses,dot=True):
    return SimpleNamespace(core=MockText(*responses),DB=None,DOT_FINAL_REVIEW=dot,DEC_S1=.008,DEC_S2=.008,DEC_OFFICE=.9)

def seed(db,i=42,*,p1=.8,p2=.8,office=.1,score=None,**change):
    v=dict(id=i,name='Synthetic',company='Employer',desc='Проверять строки отчётов по шаблону и исправлять ошибки. '*3,
           country='BY',formats=[],found_at=NOW-100,verified_active=NOW-100,_timing={'brief':NOW-110,'full':NOW-100})
    v.update(change);flow.ingest(db,[v],'BY');flow.move(db,i,'prescore',p1=p1,p2=p2,office=office,score=score,checked=NOW-100,data=json.dumps(v))
    return v

def step(db,w,now,fail=False):
    with patch.object(flow.time,'time',return_value=now):
        try:result=flow.prescore(db,w)
        except RuntimeError as exc:
            assert fail and str(exc)=='no preliminary scores';db.rollback();return None
        assert not fail
        return result

def row(db,i=42):
    r=db.execute('select stage,reason,retry,score,data from jobs where id=?',(i,)).fetchone()
    return tuple(r)[:4]+(json.loads(r['data']),)

# First missing result retries normally. Recovery does not send anything to Dot.
db=flow.database(':memory:');seed(db);w=work({}, {42:True})
step(db,w,NOW,fail=True);assert row(db)[0]=='prescore' and row(db)[2]==NOW+180
assert row(db)[4]['_text_missing_attempts']==1
assert step(db,w,NOW+179)==0 and w.core.calls==1
assert step(db,w,NOW+180)==1 and w.core.calls==2
assert row(db)[0]=='shortlist' and '_text_missing_attempts' not in row(db)[4] and 'text' in row(db)[4]['_timing']
# Invalid result and one bounded retry with no answer: only review, no fake text score.
db=flow.database(':memory:');seed(db);w=work({42:'invalid'}, {})
step(db,w,NOW,fail=True);step(db,w,NOW+180,fail=True)
stage,reason,retry,score,v=row(db);assert (stage,reason,retry,score)==('review_needed','dot_text_unavailable',0,None)
assert v['_text_missing_attempts']==2 and 'text' not in v['_timing'] and '_proposal' not in v
assert step(db,w,NOW+181)==0 and w.core.calls==2 # no duplicate/retry after handoff
class Store:
    def publish_shortlist(self,payload,generated):self.payload=payload
s=Store();assert inbox.publish_shortlist(s,db,{'attempts':{}},set(),NOW+181)==1
item=s.payload['candidates'][0];assert item['reason']=='dot_text_unavailable' and item['model_score'] is None
assert item['binding']==fingerprint(item['vacancy']) and 'text' not in item['timing'] and item['timing']['dot_pending']==NOW+180
assert inbox.publish_shortlist(s,db,{'attempts':{'42':NOW}},set(),NOW+181)==0
assert inbox.publish_shortlist(s,db,{'attempts':{},'paused':True},set(),NOW+181)==0
assert inbox.publish_shortlist(s,db,{'attempts':{}},set(),NOW+86400)==0
# Mixed results preserve real success and hard rejection. Only missing row retries.
db=flow.database(':memory:');seed(db,42);seed(db,43);seed(db,44);w=work({42:True,43:False}, {})
assert step(db,w,NOW)==2 and row(db,42)[0]=='shortlist' and row(db,43)[0]=='pre_no' and row(db,44)[0]=='prescore'
step(db,w,NOW+180,fail=True);assert row(db,44)[0]=='review_needed' and row(db,43)[0]=='pre_no'
# No Decision full result, no fresh verification, no security/onsite override,
# no previous negative text/final verdict and no fallback when Dot mode off.
for kwargs in ({'p1':None},{'p2':None},{'office':None},{'p1':.001},{'p2':.001},{'office':.99},
               {'test':True},{'audit':True},{'antifraud':True},{'verified_active':NOW-90000},
               {'country':'RU','desc':'Работа только в офисе. '+('Обязанности по отчётам. '*5)},
               {'_gemini':{'result':'blocked'}},{'_check1':{'block':'contract'}},{'score':3},
               {'_timing':{'brief':NOW-100}}):
    db=flow.database(':memory:');seed(db,**kwargs);w=work({}, {})
    step(db,w,NOW,fail=True);step(db,w,NOW+180,fail=True);assert row(db)[0]=='prescore' and '_text_missing_attempts' not in row(db)[4],kwargs
    assert inbox.publish_shortlist(s,db,{'attempts':{}},set(),NOW+181)==0
    db.close()
db=flow.database(':memory:');seed(db);w=work({}, {},dot=False);step(db,w,NOW,fail=True);step(db,w,NOW+180,fail=True);assert row(db)[0]=='prescore'
print('PASS: bounded missing-text fallback only to Dot review; normal recovery, mixed/hard rejection, full Decision prerequisite, TTL and binding preserved')
