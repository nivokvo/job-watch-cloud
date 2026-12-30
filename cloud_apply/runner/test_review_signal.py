"""Mock event connector only, no live comment or proposal."""
import json,time
import vacancy_flow as flow
import review_signal as signal

NOW=time.time()
def candidate(i,**extra):
    v=dict(id=i,name='Synthetic role',company='Synthetic org',desc='Never send this description',pub='2026-12-30T12:00',found_at=NOW,verified_active=NOW,resp=1);v.update(extra)
    return dict(vacancy=v,binding='x')
class Fake:
    def __init__(self):self.comments=[];self.reads=0;self.unknown=False
    def recent(self,now):self.reads+=1;return set().union(*(signal.tokens(x) for x in self.comments))
    def send(self,body):
        self.comments.append(body)
        if self.unknown: self.unknown=False;raise OSError('simulated lost response')
        return True
f=Fake();db=flow.database(':memory:')
assert signal.notify(db,[candidate(1),candidate(2)],now=NOW,github=f)==dict(status='sent',new=2)
assert len(f.comments)==1 and 'Synthetic' not in f.comments[0] and 'description' not in f.comments[0]
assert signal.notify(db,[candidate(1,found_at=NOW+10,verified_active=NOW+10,resp=99)],now=NOW+11,github=f)['status']=='unchanged'
assert len(f.comments)==1 and f.reads==1
assert signal.notify(db,[candidate(1,desc='changed real content')],now=NOW+12,github=f)['status']=='sent'
f.unknown=True
assert signal.notify(db,[candidate(3)],now=NOW+13,github=f)['status']=='unavailable'
assert signal.notify(db,[candidate(3)],now=NOW+14,github=f)['status']=='waiting'
assert signal.notify(db,[candidate(3)],now=NOW+134,github=f)['status']=='reconciled'
assert len(f.comments)==3  # uncertain send reconciled, not duplicated
# New process lost checkpoint: remote comment body still dedupes the same IDs.
other=flow.database(':memory:');assert signal.notify(other,[candidate(3),candidate(4)],now=NOW+135,github=f)==dict(status='sent',new=1)
assert len(f.comments)==4
assert signal.tokens('DOT_EVENT_TEST v1 123')==set()
assert signal.tokens('DOT_EVENT v1 '+'a'*64+' injected')==set()
print('PASS: new batch wake, material change wake, transient fields ignored, ambiguous POST reconciled, no posting data')

# A successful scoped publication must precede the event. Failed publication
# cannot wake Dot. No credential => safe no-op even when candidates exist.
import os
from unittest.mock import patch
import review_inbox
with patch.dict(os.environ,{},clear=True):assert signal.notify(db,[candidate(5)],now=NOW)['status']=='disabled'
q=flow.database(':memory:');v=dict(id=5,name='Synthetic',company='Example',desc='Public description '*8,formats=[],found_at=NOW-1,verified_active=NOW-1)
flow.ingest(q,[v],'BY');flow.move(q,5,'review_needed','dot_final',checked=NOW-1,data=json.dumps(v))
order=[]
class Store:
    def __init__(self,fail):self.fail=fail
    def publish_shortlist(self,payload,generated):
        order.append('publish')
        if self.fail:raise OSError('simulated publish failure')
try:review_inbox.publish_shortlist(Store(True),q,{'attempts':{}},set(),now=NOW,notify=lambda rows:order.append('notify'))
except OSError:pass
else:raise AssertionError('missing failure')
assert order==['publish']; order.clear()
assert review_inbox.publish_shortlist(Store(False),q,{'attempts':{}},set(),now=NOW,notify=lambda rows:order.append('notify'))==1
assert order==['publish','notify']
print('PASS: event only after successful shortlist publish; missing token safe no-op')
