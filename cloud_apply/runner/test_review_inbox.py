"""Offline inbox startup/ready restart, terminal ACK, isolation from private PUT."""
import json, tempfile,time
from pathlib import Path
import vacancy_flow as flow
import review_inbox as inbox

now=time.time()
RID='aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa'
entry=dict(name='Example',company='Employer',desc='Example posting',letter='A specific and reviewed letter. '*4,resume='R',score=9,track='A',auto_pct=30,expires=now+800)
v=dict(id=42,**{k:entry[k] for k in ('name','company','desc')})
class FakeStore:
    def __init__(self):self.acks=[]
    def list_reviews(self):return [{'id':RID,'expires':now+800}]
    def read_review(self,rid):assert rid==RID;return dict(not_sent=True,reviewed_letters={'42':entry})
    def ack_review(self,rid):self.acks.append(rid);return True
    def put(self,*args):raise AssertionError('no remote config write')
store=FakeStore();db=flow.database(':memory:')
flow.ingest(db,[v],'BY');flow.move(db,42,'review_needed',data=json.dumps(v),checked=now)
config={'FACTS':{'foo':'bar'},'reviewed_letters':{}}
merged,tracked,summary=inbox.restore(store,db,{'attempts':{}},config,['R'],now)
assert merged=={'42':entry} and tracked=={RID:{'42'}} and summary['accepted']==1
assert config['reviewed_letters']=={}
with tempfile.TemporaryDirectory() as d:
    p=Path(d)/'private.json';p.write_text(json.dumps(config))
    inbox.write_run_config(config,merged,p)
    assert json.loads(p.read_bytes())['reviewed_letters']==merged and p.stat().st_mode&0o777==0o600
assert inbox.ack_after_checkpoint(store,db,tracked)==0 and not store.acks
proposal={'generator':'reviewed',**{k:entry[k] for k in ('letter','resume','score','track','auto_pct')}}
flow.move(db,42,'ready',data=json.dumps(dict(v,_proposal=proposal)),checked=now)
merged2,tracked2,summary2=inbox.restore(store,db,{'attempts':{}},{},['R'],now)
assert merged2==merged and tracked2==tracked
assert inbox.ack_after_checkpoint(store,db,tracked2)==0 and not store.acks
flow.move(db,42,'ready',data=json.dumps(dict(v,_proposal=dict(proposal,letter='different'))),checked=now)
assert not inbox.restore(store,db,{'attempts':{}},{},['R'],now)[1]
flow.move(db,42,'review_needed',data=json.dumps(dict(v,desc='changed')),checked=now)
assert not inbox.restore(store,db,{'attempts':{}},{},['R'],now)[1]
flow.move(db,42,'sent',data=json.dumps(v),checked=now)
merged3,tracked3,summary3=inbox.restore(store,db,{'attempts':{'42':now}},{},['R'],now)
assert merged3=={} and tracked3=={RID:{'42'}} # restart after durable terminal checkpoint
assert inbox.ack_after_checkpoint(store,db,tracked3)==1 and store.acks==[RID] and tracked3=={}
print('PASS: startup, disposable config, ready survives restart, conflict rejection, ack only terminal after checkpoint')

# Exercise the exact runtime checkpoint function without importing modules that
# read credentials or launch browser checks. Simulate storage failure, then success.
import ast,gzip,sqlite3
from types import SimpleNamespace
source=Path(__file__).with_name('runtime.py').read_text()
fn=next(n for n in ast.parse(source).body if isinstance(n,ast.FunctionDef) and n.name=='checkpoint')
with tempfile.TemporaryDirectory() as d:
    login=Path(d)/'login.json';login.write_text('{}')
    events=[]
    class CheckpointStore:
        fail=True
        def put(self,name,data):
            events.append(name)
            if self.fail and name=='queue':raise OSError('simulated failure')
    cs=CheckpointStore()
    ns=dict(write_usage=lambda db:events.append('usage'),sqlite3=sqlite3,gzip=gzip,DB=cs,
            save_state=lambda:events.append('state'),Path=lambda p:login,DOT_FINAL_REVIEW=True,
            REVIEW_TRACKED={RID:{'42'}},STATUS={},a=SimpleNamespace(prior=lambda w:(set(),[],set()),read=lambda *x:{},STATE='state'),
            sys=__import__('sys'),__name__=__name__,review_inbox=SimpleNamespace(ack_after_checkpoint=lambda *x:events.append('ack') or 1,publish_shortlist=lambda *x:events.append('shortlist') or 0))
    exec(compile(ast.Module(body=[fn],type_ignores=[]),'checkpoint-test','exec'),ns)
    with sqlite3.connect(':memory:') as checkpoint_db:
        checkpoint_db.execute('create table example(id int)')
        try:ns['checkpoint'](checkpoint_db)
        except OSError:pass
        else:raise AssertionError('missing failure')
        assert events==['usage','queue']  # no ACK on failed checkpoint
        events.clear();cs.fail=False;ns['checkpoint'](checkpoint_db)
        assert events==['usage','queue','state','login','ack','shortlist']
print('PASS: ACK absent on failed durable queue write; ordered after successful queue/state/login save')

# Exact main.restore logic must not retrieve OAuth when Dot final mode is on.
# Parse the functions only: no import of the production Store or browser.
source=Path(__file__).with_name('main.py').read_text()
funcs=[n for n in ast.parse(source).body if isinstance(n,ast.FunctionDef) and n.name in ('dot_mode','restore')]
import os
from unittest.mock import patch
ns=dict(Path=Path,os=os,json=json,gzip=gzip)
exec(compile(ast.Module(body=funcs,type_ignores=[]),'restore-test','exec'),ns)
class RestoreStore:
    def __init__(self):self.read=[]
    def get(self,name):
        self.read.append(name)
        values={'private':b'{"keys":{}}','oauth':b'{}','login':b'{}',
                'state':gzip.compress(json.dumps({f:'' for f in ('applications.json','applied.jsonl','negotiations.json','rejected.json')}).encode()),
                'queue':gzip.compress(b'example')}
        return values[name]
original_cwd=Path.cwd()
for mode in ('1','0'):
    with tempfile.TemporaryDirectory() as d:
        os.chdir(d)
        try:
            rs=RestoreStore()
            with patch.dict(os.environ,{'DOT_FINAL_REVIEW':mode}):ns['restore'](rs)
            assert ('oauth' in rs.read)==(mode=='0')
            assert Path('pi/auth.json').exists()==(mode=='0')
        finally:os.chdir(original_cwd)
print('PASS: Dot mode has no OAuth restore dependency; legacy mode unchanged')
