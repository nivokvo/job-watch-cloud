"""Regression cases for active older roles. No live credentials or submissions."""
import datetime
import json
import os
from pathlib import Path
import tempfile
import time
import sys
sys.path.append(str(Path(__file__).resolve().parents[1]))
import pick

with tempfile.TemporaryDirectory() as tmp:
    os.chdir(tmp)
    Path("private.json").write_text(json.dumps(dict(FACTS={"P":"example"},RESUMES=["R"],SCHEDULE="S",
            TOPICS={"T":["intro",["автоматизац"],["P"]]},QUESTIONS={},TEST_SENTENCE="test",PROMPT="")))
    import candidate as c
    v=dict(pub=(datetime.date.today()-datetime.timedelta(days=12)).isoformat(),
           verified_active=time.time(),resp=15,sal="",desc="Автоматизация процессов. Постановка задач сотрудникам и фрилансерам.")
    row=dict(score=7,track="A",auto_pct=30,compatible=True,needs_manual=False,quote="Автоматизация процессов",fact="P",task="T",resume="R")
    assert c.decision(v,row)["reason"]=="draft"
    for extra in (" Ищем фрилансера."," Разовый проект."," Формат — фриланс.",
                  " Откликнитесь без сопроводительного письма."," Free internship."):
        assert not c.decision(dict(v,desc=v["desc"]+extra),row).get("letter")
    assert not pick.verdict(v,row)[0]
    checked=dict(row,reviewed_match=True)
    assert pick.verdict(v,checked)[0]
    assert not pick.verdict(dict(v,verified_active=0),checked)[0]
    assert not pick.verdict(dict(v,resp=50),checked)[0]
    assert pick.verdict(dict(v,resp=50),dict(checked,score=8))[0]
    flex=dict(v,resp=500,formats=["REMOTE"],desc="Гибкий график, частичная занятость")
    assert pick.verdict(flex,checked)[0]
    assert not pick.verdict(flex,dict(checked,reviewed_match=False))[0]
    assert not pick.verdict(flex,dict(checked,score=6))[0]
    assert not pick.verdict(v,dict(checked,track="B",auto_pct=79))[0]
    assert pick.verdict(v,dict(checked,track="B",auto_pct=80))[0]
    assert not pick.verdict(v,dict(checked,score=6))[0]
    import vacancy_flow as flow
    reviewed=dict(v,name="Role",company="Employer",id=17)
    item=dict(reviewed,letter="specific text",resume="R",score=9,track="A",auto_pct=30,expires=time.time()+300)
    c.CONF["reviewed_letters"]={"17":item}
    assert c.valid_letter(item["letter"],reviewed)
    assert not c.valid_letter(item["letter"])
    assert not c.valid_letter(item["letter"],dict(reviewed,desc="Changed"))
    assert not c.reviewed_letter(18,item["letter"],"R")
    assert not c.reviewed_letter(17,item["letter"],"wrong")
    db=flow.database(":memory:")
    flow.ingest(db,[reviewed],"BY")
    flow.move(db,17,"review_needed",data=json.dumps(reviewed))
    flow.reviewed_matches(db,{"attempts":{"17":1}},c)
    assert db.execute("select stage from jobs").fetchone()[0]=="review_needed"
    flow.reviewed_matches(db,{"attempts":{}},c)
    assert db.execute("select stage from jobs").fetchone()[0]=="ready"
    item["expires"]=0
    assert not c.valid_letter(item["letter"],reviewed)
