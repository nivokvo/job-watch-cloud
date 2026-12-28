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
