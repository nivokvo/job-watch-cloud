"""No credentials, browser or external calls."""
import json
from types import SimpleNamespace
import vacancy_flow as flow
from shortlist import route

v=dict(id=1,name="Example",desc="Проверять расхождения в таблицах еженедельно",_gate_fit=.12)
r=dict(evidence=v["desc"],block="none",a=2,b=9,auto=90,action="final",
       skills_ok=True,time_ok=True,access_ok=True)
assert route(v,r)=="uncertain"
assert route(dict(v,_check1=r),r,True)=="gpt"
assert route(dict(v,_gate_fit=.90),dict(r,a=9,b=0,auto=0))=="gpt"
assert route(v,dict(r,action="manual"))=="review_needed"
assert route(v,dict(r,auto=79),True)!="gpt"
assert route(v,dict(r,skills_ok=False),True)!="gpt"
assert route(v,dict(r,evidence="fabricated"),True)!="gpt"
db=flow.database(":memory:")
for i in range(1,27):
    x=dict(v,id=i)
    flow.ingest(db,[x],"BY")
    flow.move(db,i,"sent" if i==1 else "gpt_no","age_or_demand",score=7,data=json.dumps(x))
flow.reconsider(db,{"2":1})
assert db.execute("select count(*) from jobs where stage='shortlist'").fetchone()[0]==24
w=SimpleNamespace(core=SimpleNamespace(finalists=lambda vs:{v["id"]:"gpt" for v in vs if v["id"]!=3}))
assert flow.shortlist_tick(db,w)==23
flow.reconsider(db,{})
assert db.execute("select count(*) from jobs where stage='gpt'").fetchone()[0]==23
assert db.execute("select stage,retry from jobs where id=3").fetchone()[1]>0
assert db.execute("select stage from jobs where id=1").fetchone()[0]=="sent"
assert db.execute("select stage from jobs where id=2").fetchone()[0]=="gpt_no"
db.close()

assert route(dict(v,_prior_score=8),dict(r,a=0,b=0,auto=0,action="skip"),True)!="gpt"
assert route(dict(v,_gemini={"a":7,"b":8,"auto":85}),dict(r,a=6,b=3,auto=20,process=True))=="gpt"

assert route(dict(v,desc=v["desc"]+" Как откликнуться: расскажите о себе."),r)=="review_needed"
assert route(dict(v,_prior_score=7,_prior_reason="unverified"),dict(r,a=7,action="skip"),True)=="gpt"
assert route(dict(v,_prior_score=7,_prior_reason="unverified"),dict(r,a=7,time_ok=False),True)!="gpt"
