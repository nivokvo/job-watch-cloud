"""Finite cloud run. One workflow at a time; save each reservation before the browser opens."""
import datetime
import gzip
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import threading
import time

import applications as a
import browser
import candidate
import core
import vacancy_flow as flow

sys.path.append(str(Path(__file__).resolve().parents[1]))
import pick

DEC_S1, DEC_S2, DEC_OFFICE = 0.008, 0.008, 0.9
AUTO_APPLY = True
GAP_MIN, GAP_MAX, APPLY_PER_DAY = 180, 480, 180
SKIP_COMPANY = core.CONF["SKIP_COMPANY"]
APPLIED, NEGOTIATIONS = "applied.jsonl", "negotiations.json"
FILES = ["applications.json", APPLIED, NEGOTIATIONS, "rejected.json"]
STATUS = {}
DB = None


def rejected():
    since=(datetime.date.today()-datetime.timedelta(days=30)).isoformat()
    return {name for name, day in json.loads(Path("rejected.json").read_text()).items() if day>=since}


def vac_line(v):
    return v["name"]+" · "+v["url"]


def log(*args):
    if args[0]=="ошибка этапа":
        STATUS["error"]=[args[1],args[2],time.time()]
        STATUS["error_"+args[1]]=[args[2], time.time()]
    if args[0]==candidate.ROUTE:
        STATUS["evaluations"]=STATUS.get("evaluations",0)+1
    if args[0]=="Decision":
        STATUS["screened"]=STATUS.get("screened",0)+args[1]
    if args[0]=="лента":
        STATUS[args[1]]=time.time()


def save_state():
    current={name:Path(name).read_text() for name in FILES}
    DB.put("state",gzip.compress(json.dumps(current,ensure_ascii=False).encode(),compresslevel=3))


def run_apply(v,d,path):
    save_state()
    if not DB.control().get("live"):
        return {"ok":False,"reason":"policy"}
    try:
        proc=subprocess.run([sys.executable,"-B",str(Path(browser.__file__).resolve()),str(v["id"]),d["resume"],str(path)],
            timeout=240,check=True,capture_output=True,text=True)
        return json.loads(proc.stdout.strip().splitlines()[-1])
    except Exception:
        return {"ok":False,"reason":"unconfirmed"}


def checkpoint(db):
    with sqlite3.connect(":memory:") as copy:
        db.backup(copy)
        DB.put("queue",gzip.compress(copy.serialize(),compresslevel=3))
    save_state()
    DB.put("login",Path("login.json").read_bytes())


def progress(db):
    counts=dict(db.execute("select stage,count(*) from jobs group by stage"))
    STATUS.update(counts=counts,checked=time.time(),sent=a.read(a.STATE,{}).get("sent",0))
    DB.put("health",json.dumps(STATUS).encode())


def run(store):
    global DB
    DB=store
    if not store.control().get("live"):
        raise RuntimeError("Not enabled")
    STATUS["started"]=time.time()
    state=a.read(a.STATE,{})
    if state.get("paused"):
        store.control(beat="blocked")
        core.tg("Автоотклики на паузе. Нужно проверить последнюю попытку.")
        return
    status=browser.check()
    if status!="ready":
        STATUS.update(profile=status)
        store.put("health",json.dumps(STATUS).encode())
        store.control(beat="blocked")
        core.tg("Облачные отклики остановлены. Площадка не подтвердила вход.")
        return
    store.put("login",Path("login.json").read_bytes())
    original=candidate.pi_chatgpt
    def score(data):
        before=Path("pi/auth.json").read_bytes()
        try:
            return original(data)
        finally:
            after=Path("pi/auth.json").read_bytes()
            if before!=after:
                store.put("oauth",after)
    evaluate=candidate.evaluate
    candidate.evaluate=lambda rows: evaluate(rows,model=score)
    a.LIVE.write_text("applications-only")
    me=sys.modules[__name__]
    stop=threading.Event()
    def task(fn,period):
        with flow.database() as db:
            while not stop.is_set():
                start=time.monotonic()
                delay=period
                try:
                    fn(db,me)
                    STATUS[fn.__name__]=time.time()
                except Exception as exc:
                    db.rollback()
                    log("ошибка этапа",fn.__name__,type(exc).__name__+":"+str(getattr(exc,"errno",None))+":"+str(exc.__traceback__.tb_next.tb_lineno if exc.__traceback__.tb_next else 0))
                    delay=120
                    if isinstance(exc,candidate.SubscriptionUnavailable):
                        delay=900
                    if isinstance(exc,RuntimeError) and str(exc).startswith("site "):
                        delay=900
                stop.wait(max(3,delay-(time.monotonic()-start)))
    threads=[threading.Thread(target=task,args=(fn,period),daemon=True) for fn,period in
             [(flow.search_tick,75),(flow.filter_tick,12),(flow.details,45),(flow.review,25),(flow.catalog_tick,90)]]
    for th in threads:
        th.start()
    start=time.monotonic()
    healthy=False
    last_beat=last_copy=float("-inf")
    with flow.database() as db:
        try:
            while time.monotonic()-start<32*60:
                now=time.monotonic()
                if now-last_beat>45:
                    progress(db)
                    healthy=all(time.time()-STATUS.get(k,0)<360 for k in ("BY","REMOTE","filter_tick","details","review","catalog_tick"))
                    if not store.control(beat="healthy" if healthy else "starting").get("live"):
                        return
                    last_beat=now
                    if now-start>540 and not healthy:
                        break
                state=a.read(a.STATE,{})
                before=len(state["attempts"])
                flow.send_next(db,me,state)
                if len(state["attempts"])!=before:
                    save_state()
                    progress(db)
                    if state.get("paused"):
                        store.control(beat="blocked")
                        return
                if now-last_copy>240:
                    checkpoint(db)
                    last_copy=now
                time.sleep(10)
        finally:
            stop.set()
            for th in threads:
                th.join(timeout=15)
            checkpoint(db)
            progress(db)
            store.control(beat="healthy" if healthy else "retry",end=True)
