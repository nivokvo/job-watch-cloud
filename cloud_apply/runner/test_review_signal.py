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

# Only confirmed GitHub owner can acknowledge a signal, including POST result.
g=signal.Github('MOCK_NOT_A_SECRET')
body=signal.PREFIX+'a'*64
foreign=signal.PREFIX+'b'*64
g.request=lambda method,query='',body=None:(200,[{'user':{'login':'someone-else'},'body':foreign},{'user':{'login':'nivokvo'},'body':globals()['body']},{'body':foreign}], '')
assert g.recent(NOW)=={'a'*64}
g.request=lambda method,query='',body=None:(201,{'user':{'login':'wrong'},'body':body,'id':12},'')
assert not g.send(body)
g.request=lambda method,query='',body=None:(201,{'user':{'login':'nivokvo'},'body':body,'id':12},'')
assert g.send(body)

# The actual runtime callback offers to an independent thread only after
# publishing succeeds. Simulate a stalled remote transport; sender-thread SQL
# must continue immediately with no shared connection or held transaction.
import tempfile,threading,ast
from pathlib import Path
from types import SimpleNamespace
started=threading.Event();released=threading.Event();reported=threading.Event();reports=[]
class Stalled(Fake):
    def recent(self,now):
        started.set()
        assert released.wait(5)
        return super().recent(now)
with tempfile.TemporaryDirectory() as td:
    path=Path(td)/'test.sqlite3'; main=flow.database(path)
    worker=signal.SignalWorker(lambda:flow.database(path),lambda r:(reports.append(r),reported.set()),github=Stalled())
    try:
        start=time.monotonic();worker.offer([candidate(7)])
        assert started.wait(1)
        assert time.monotonic()-start<1
        # New offer and normal sender DB writes during the blocked transport.
        worker.offer([candidate(8)])
        with main:flow.put(main,'mock_sender','unblocked')
        assert flow.get(main,'mock_sender')=='unblocked'
        assert time.monotonic()-start<1 and not reported.is_set()
        # Same actual runtime publish callback; no I/O runs on this thread.
        source=Path(__file__).with_name('runtime.py').read_text()
        fn=next(x for x in ast.parse(source).body if isinstance(x,ast.FunctionDef) and x.name=='publish_dot_shortlist')
        class Store:
            def publish_shortlist(self,*args,**kwargs):pass
        ns=dict(SIGNAL_WORKER=worker,STATUS={},DB=Store(),sys=__import__('sys'),__name__=__name__,a=SimpleNamespace(prior=lambda *_:(set(),[],set())),review_inbox=SimpleNamespace(publish_shortlist=lambda *args,notify=None:notify([candidate(9)]) or 1))
        exec(compile(ast.Module(body=[fn],type_ignores=[]),'publish-test','exec'),ns)
        ns['publish_dot_shortlist'](main,{})
        assert ns['STATUS']['dot_shortlist_count']==1 and not reported.is_set()
        assert time.monotonic()-start<1
        released.set();assert reported.wait(2)
    finally:
        released.set();worker.close();worker.thread.join(timeout=3);main.close()
assert not worker.thread.is_alive()
print('PASS: expected owner only; stalled transport does not block actual runtime publish callback or sender DB')

# Only the event sender gets the configured token, never browser/restore/curl
# subprocess environments. Neither dry-run nor applicant/model path receives it.
import sys
import os
from unittest.mock import patch
from types import SimpleNamespace
# CI runs without cryptography or browser dependencies; the actual Store and
# runtime are not part of this credential-boundary test.
with patch.dict(sys.modules,{"store":SimpleNamespace(Store=object)}):
    import main as entry
cwd=Path.cwd()
calls=[]
marker="MOCK_SIGNAL_TOKEN_NOT_A_SECRET"
def no_env():
    assert "DOT_EVENT_GITHUB_TOKEN" not in os.environ
def fake_run(store,*,event_token=None):
    no_env()
    assert event_token==marker
    calls.append("live-mock")
def fake_dry(store):
    no_env()
    calls.append("dry-mock")
fake_modules={"candidate":SimpleNamespace(BACKUP_AUTH=None),
              "runtime":SimpleNamespace(run=fake_run)}
for mode in ("false","true"):
    try:
        with patch.dict(os.environ,{"ASTRA_STORE":"{}","DOT_FINAL_REVIEW":"1",
            "DOT_EVENT_GITHUB_TOKEN":marker,"CHECK_ONLY":mode},clear=True), \
            patch.dict(sys.modules,fake_modules), \
            patch.object(entry,"Store",lambda config: object()), \
            patch.object(entry,"restore",lambda store:no_env()), \
            patch.object(entry,"dry_run",fake_dry):
            entry.main()
    finally:os.chdir(cwd)
assert calls==["live-mock","dry-mock"]
print("PASS: scoped event secret is popped before restoring state or invoking any other subprocess")

# Exercise the exact publication condition and callback from runtime against
# the real SQLite shortlist fixture. Broken transport must NOT prevent the
# 60-second polling fallback or alter the list it serves to Dot.
source=Path(__file__).with_name("runtime.py").read_text()
tree=ast.parse(source)
publish_fn=next(n for n in tree.body if isinstance(n,ast.FunctionDef)
                and n.name=="publish_dot_shortlist")
periodic_if=next(n for n in ast.walk(tree) if isinstance(n,ast.If)
    and "last_dot_publish" in ast.unparse(n.test)
    and "publish_dot_shortlist" in ast.unparse(n))
published=[]
class PollStore:
    def publish_shortlist(self,payload,generated):
        published.append(payload)
class BrokenSignal:
    def offer(self,candidates):
        raise OSError("simulated connector outage")
ns=dict(SIGNAL_WORKER=BrokenSignal(),STATUS={},DB=PollStore(),sys=sys,
        __name__=__name__,a=SimpleNamespace(prior=lambda *_:(set(),[],set())),
        review_inbox=review_inbox,DOT_FINAL_REVIEW=True,db=q,state={"attempts":{}},
        last_dot_publish=0)
exec(compile(ast.Module(body=[publish_fn],type_ignores=[]),"publish-test","exec"),ns)
tick=compile(ast.Module(body=[periodic_if],type_ignores=[]),"fallback-test","exec")
for t,count in ((59,0),(60,1),(119,1),(120,2)):
    ns["now"]=t
    exec(tick,ns)
    assert len(published)==count
assert all(x["candidates"][0]["vacancy"]["id"]==5 for x in published)
assert ns["STATUS"]["dot_event"]=={"status":"unavailable"}
assert ns["STATUS"]["dot_shortlist_count"]==1 and "dot_shortlist_error" not in ns["STATUS"]
ns["SIGNAL_WORKER"]=None
ns["now"]=180
exec(tick,ns)
assert len(published)==3 and ns["STATUS"]["dot_event"]["status"]=="disabled"
print("PASS: actual 60s publication fallback, same SQLite candidate, GitHub outage/disabled cannot affect shortlist")
