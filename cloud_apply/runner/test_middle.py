"""Offline screening tests. Use only synthetic roles, stub requests, and an in-memory queue."""
import json
import os
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
from unittest.mock import patch

with tempfile.TemporaryDirectory() as tmp:
    os.chdir(tmp)
    Path("private.json").write_text(json.dumps({**{k:"" for k in ("GATE_PROFILE","GATE_Q1","GATE_Q2","GATE_QO","MIDDLE_PROMPT")},
                                              "keys":{str(i):str(i) for i in range(5)}}))
    import core
    import vacancy_flow as flow

    db=flow.database(":memory:")
    items=[dict(id=i,name="Role",desc="source record number "+str(i),_gate_fit=.1) for i in range(40)]
    checked=set()
    barrier=threading.Barrier(5,timeout=10)
    def job(vs,key):
        checked.add(key)
        barrier.wait()
        if key=="3":
            raise TimeoutError()
        return {v["id"]:dict(i=i,a=1,b=9,auto=90,block="none",evidence=v["desc"]) for i,v in enumerate(vs)}
    with patch.object(core,"_text_batch",side_effect=job):
        out=core.prescore(None,items)
    assert len(checked)==5 and len(out)==32 and all(out.values())
    assert all(v["id"] not in out for v in items[24:32])
    strong=dict(a=9,b=0,auto=10,block="none",evidence=items[0]["desc"])
    assert core._screen(items[0],strong)=="pass"
    assert core._screen(items[0],dict(strong,block="contract"))=="blocked"
    assert core._screen(items[0],dict(strong,block="office",evidence="invented"))=="review"
    def results(*args):
        return {"candidates":[{"finishReason":"STOP","content":{"parts":[{"text":json.dumps([
            dict(strong,i=0),dict(strong,i=0),dict(strong,i=1,auto=112),dict(strong,i=2)
        ])}]}}]}
    with patch.object(core,"_google",side_effect=results):
        assert list(core._text_batch(items[:3],"example"))==[2]
    with patch.object(core,"_google",side_effect=[OSError("503"),results()]) as http:
        assert list(core._text_batch(items[:3],"example"))==[2]
        assert http.call_count==2
        assert all(call.args[1]=="example" for call in http.call_args_list)
    with patch.object(core,"_google",side_effect=OSError("429")) as http:
        try:
            core._text_batch(items[:3],"example")
        except OSError:
            assert http.call_count==1
        else:
            raise AssertionError("quota must be handled as pending")
    for v in items[:8]:
        flow.ingest(db,[v],"BY")
        flow.move(db,v["id"],"prescore",data=json.dumps(v),p2=.3)
    w=SimpleNamespace(core=core,DB=None)
    with patch.object(core,"prescore",return_value={1:True,2:False}):
        assert flow.prescore(db,w)==2
    stages=dict(db.execute("select id,stage from jobs"))
    assert stages[1]=="shortlist" and stages[2]=="pre_no" and stages[0]=="prescore"
    assert db.execute("select count(*) from jobs where retry>0").fetchone()[0]==6
    uncertain=dict(strong,a=3,b=3,auto=50,block="none")
    hidden=dict(strong,a=1,b=7,auto=85,block="none")
    with patch.object(core,"_text_batch",side_effect=[{0:uncertain},{0:hidden}]) as check:
        assert core.prescore(None,items[:1])=={0:True}
        assert check.call_args_list[0].args[1]==check.call_args_list[1].args[1]
    with patch.object(core,"_text_batch",side_effect=[{0:uncertain},{}]):
        assert core.prescore(None,items[:1])=={}
    with patch.object(core,"_text_batch",side_effect=[{0:uncertain},{0:dict(hidden,block="schedule")}]):
        assert core.prescore(None,items[:1])=={0:False}
    db.close()
