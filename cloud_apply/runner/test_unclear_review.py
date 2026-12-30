"""Offline regression: ambiguous high-fit roles need human review, never automatic send."""
import datetime,json,os,tempfile,time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import vacancy_flow as flow

with tempfile.TemporaryDirectory() as tmp:
    os.chdir(tmp)
    Path('private.json').write_text(json.dumps(dict(FACTS={},RESUMES=[],SCHEDULE='',TOPICS={},QUESTIONS={},TEST_SENTENCE='',PROMPT='')))
    import applications as a
    import candidate as c
    now=time.time()
    db=flow.database(':memory:')
    ds={1:dict(reason='unclear',score=7,track='A',auto_pct=30),
        2:dict(reason='unclear',score=5,track='A',auto_pct=30),
        3:dict(reason='unclear',score=8,track='B',auto_pct=79),
        4:dict(reason='experience',score=7,track='A',auto_pct=30),
        5:dict(reason='unclear',score=7,track='B',auto_pct=80)}
    for i in ds:
        v=dict(id=i,name='Example role '+str(i),company='Example',pub=datetime.datetime.now().isoformat(),desc='Example repeated duties. '*6,found_at=now,verified_active=now)
        flow.ingest(db,[v],'BY')
        flow.move(db,i,'gpt',data=json.dumps(v),checked=now)
    w=SimpleNamespace(pick=None,log=lambda *x:None)
    with patch.object(a,'prior',return_value=(set(),[],set())), patch.object(c,'score_batch',side_effect=lambda vs,p:[ds[v['id']] for v in vs]), patch.object(a,'submit',side_effect=AssertionError('must never send')):
        assert flow.review(db,w)==len(ds)
    actual=dict(db.execute('select id,stage from jobs'))
    expected={1:'review_needed',2:'gpt_no',3:'gpt_no',4:'gpt_no',5:'review_needed'}
    assert actual==expected,(actual,expected)
    assert all('_proposal' not in json.loads(r[0]) for r in db.execute('select data from jobs'))
    db.close()
print('PASS: ambiguous strong A/B reviewed, weaker/incompatible roles rejected; no proposals')
