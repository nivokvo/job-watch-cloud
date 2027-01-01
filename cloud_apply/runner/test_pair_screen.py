"""No provider, browser, or private credentials required."""
import json
import os
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, JOB_SOL="1"):
    os.chdir(tmp)
    Path("private.json").write_text(json.dumps({**dict.fromkeys(
        ("GATE_PROFILE","GATE_Q1","GATE_Q2","GATE_QO","GATE_BLOCK","MIDDLE_PROMPT"),"dummy"),
        "keys":{"slot":"dummy"},"SOL_MIDDLE":"fixture paired"}))
    Path("gemini.env").write_text("GEMINI_API_KEY=dummy")
    import core
    import vacancy_flow as flow

    db=flow.database(":memory:")
    now=time.time()
    w=SimpleNamespace(core=core,DEC_S1=.008,DEC_S2=.008,DEC_OFFICE=.9,USE_PRESCORE=True,DB=None)
    rows=[dict(id=i,name="Sample",publication_ts=now-age,resp=responses) for i,age,responses in
          [(1,90,10),(2,2400,9),(3,1500,None),(4,10900,0)]]
    flow.ingest(db, rows, "BY")
    assert flow.gate(db,lambda vs:{v["id"]:.1 for v in vs},w.DEC_S1,limit=2)==2
    assert {r[0] for r in db.execute("select id from jobs where stage='details'")}=={2,3}
    for r in db.execute("select id,data from jobs").fetchall():
        data=json.loads(r["data"])
        data["desc"]="x "*2000 + (" удалённо, график по согласованию" if r["id"]!=4 else " online")
        flow.move(db,r["id"],"full",data=json.dumps(data))
    def decision(body,key):
        q=json.loads(body)["questions"]
        assert "удалённо" in q["v2"]["instructions"]
        assert "график" in q["c2"]["instructions"] and len(q["c2"]["instructions"])<1200
        assert "c4" not in q
        return {k:{"noul":{"c1":.97,"c2":.9699}.get(k,.12)} for k in q if k!="c3"}
    with patch.object(core,"_request_decision",side_effect=decision):
        assert flow.full_gate(db,w)==4
    assert dict(db.execute("select id,stage from jobs"))=={
        1:"gemini_full_no",2:"prescore",3:"prescore",4:"prescore"}
    def text(body,key,url,limit):
        if "flash-lite" not in url:
            raise OSError("timeout")
        assert json.loads(body)["systemInstruction"]["parts"][0]["text"].startswith("fixture paired")
        data=json.loads(json.loads(body)["contents"][0]["parts"][0]["text"])
        assert len(data)==2
        assert all("удалённо" in v["desc"] and len(v["desc"])<=1863 for v in data)
        out=[dict(i=i,a=9,b=3,auto=0,block="none",evidence="график по согласованию") for i in range(len(data))]
        return {"candidates":[{"finishReason":"STOP","content":{"parts":[{"text":json.dumps(out)}]}}]}
    with patch.object(core,"_google",side_effect=text) as calls:
        assert flow.prescore(db,w)==2
        assert [x.args[-1] for x in calls.call_args_list]==[20,20,70]
    assert dict(db.execute("select id,stage from jobs"))=={
        1:"gemini_full_no",2:"gpt",3:"gpt",4:"prescore"}
    db.close()
print("PASS: priority, full gate, optional evidence, bounded excerpts and timeout fallback to final review")

import pairing
class MemoryStore:
    def get(self,name):
        return json.dumps({"at":time.time(),"rows":[{"id":123,"name":"Fixture","company":"Demo"}]}).encode()
    def put(self,name,body):
        assert name=="cloud-work"
        self.data=json.loads(body)

store=MemoryStore()
with flow.database(":memory:") as db:
    pairing.import_primary(store,flow,db)
    pairing.import_primary(store,flow,db)
    assert db.execute("select count(*) from jobs where stage='gemini'").fetchone()[0]==1
    db.execute("""update jobs set data=json_set(data,'$._proposal','private')""")
    pairing.export_pending(store,flow,db)
    assert store.data["rows"]==[{"id":123,"name":"Fixture","company":"Demo"}]
print("PASS: handoff sends only public fields and rechecks once")
