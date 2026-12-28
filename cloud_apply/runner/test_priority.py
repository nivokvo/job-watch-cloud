"""Simulate scheduling with no live credentials, HTTP or browser."""
import datetime
import json
import os
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace
from unittest.mock import patch

import vacancy_flow as flow


def example(i, minutes):
    return dict(id=i,name="Role"+str(i),company="Example"+str(i),found_at=time.time(),
                pub=(datetime.datetime.now()-datetime.timedelta(minutes=minutes)).isoformat(),
                desc="example "*14)


with tempfile.TemporaryDirectory() as tmp:
    os.chdir(tmp)
    Path("private.json").write_text(json.dumps(dict(FACTS={},RESUMES=[],SCHEDULE="",TOPICS={},
                                                 QUESTIONS={},TEST_SENTENCE="",PROMPT="")))
    import applications as a
    import candidate as c
    w=SimpleNamespace(GAP_MIN=180,GAP_MAX=480,APPLY_PER_DAY=180,AUTO_APPLY=True,
                      rejected=lambda:set(),pick=SimpleNamespace(verdict=lambda v,d:(True,"")))
    now=time.time()
    state=dict(attempts={"99":now},gap_from=now,next_apply=now+360)
    db=flow.database(":memory:")
    for i, minutes in [(1,75),(2,2),(3,1)]:
        row=example(i,minutes)
        flow.ingest(db,[row],"BY")
        data=json.loads(db.execute("select data from jobs where id=?",(i,)).fetchone()[0])
        data.update(desc=row["desc"],found_at=row["found_at"])
        score=10-i
        data["_proposal"]=dict(track="A",score=score,letter="sample",model=c.ROUTE,generator=c.MODEL)
        flow.move(db,i,"ready",data=json.dumps(data),score=score,checked=now)
    sent=[]
    def submit(w,state,v,d):
        sent.append(v["id"])
        state["last_success"]=str(v["id"])
        state["attempts"][str(v["id"])]=time.time()
        state["next_fresh"]=time.time()+120
    with patch.object(a,"live",return_value=True),patch.object(a,"prior",return_value=(set(),[],set())), \
         patch.object(c,"valid_letter",return_value=True),patch.object(a,"submit",side_effect=submit):
        def step():
            flow.send_next(db,w,state,reader=lambda v:("full",v))
        step()
        assert sent==[2]
        step()
        assert sent==[2]
        with patch("time.time",return_value=now+121):
            step()
            assert sent==[2,3]
            step()
            assert sent==[2,3]
        with patch("time.time",return_value=now+700):
            step()
            assert sent==[2,3,1]
    db.close()
    assert c.decision({},dict(score=10,track="B",auto_pct=79))["reason"]=="automation"
    assert c.decision({},dict(score=10,track="skip",auto_pct=98))["reason"]=="fit"
    # Archive waits for a full batch or five minutes. A new job never does.
    db=flow.database(":memory:")
    def add(i,minutes):
        v=example(i,minutes)
        flow.ingest(db,[v],"BY")
        data=json.loads(db.execute("select data from jobs where id=?",(i,)).fetchone()[0])
        data.update(_screened=time.time(),desc=v["desc"],found_at=time.time())
        flow.move(db,i,"gpt",checked=time.time(),data=json.dumps(data))
    def scores(group, pick):
        return [dict(reason="fit",score=2) for _ in group]
    w.log=lambda *args:None
    with patch.object(a,"prior",return_value=(set(),[],set())),patch.object(c,"score_batch",side_effect=scores):
        for i in range(1,15):
            add(i,60)
        assert flow.review(db,w)==0
        add(15,60)
        assert flow.review(db,w)==15
        add(16,60)
        with patch("time.time",return_value=time.time()+301):
            assert flow.review(db,w)==1
        add(17,1)
        assert flow.review(db,w)==1
    db.close()
