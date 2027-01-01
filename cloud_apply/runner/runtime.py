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
import pairing
import browser
import candidate
import core
import vacancy_flow as flow
import review_inbox
import review_signal

sys.path.append(str(Path(__file__).resolve().parents[1]))
import pick

DEC_S1, DEC_S2, DEC_OFFICE = 0.008, 0.008, 0.9
AUTO_APPLY = True
USE_PRESCORE = True
# Explicit opt-in via non-secret workflow variable, never a private-config PUT.
DOT_FINAL_REVIEW = os.environ.get("DOT_FINAL_REVIEW") == "1"
GAP_MIN, GAP_MAX, APPLY_PER_DAY = 180, 480, 180
SKIP_COMPANY = core.CONF["SKIP_COMPANY"]
APPLIED, NEGOTIATIONS = "applied.jsonl", "negotiations.json"
FILES = ["applications.json", APPLIED, NEGOTIATIONS, "rejected.json"]
STATUS = {}
USAGE_BASE={}
COUNTERS=("backup","preferred","input_tokens","cached_input_tokens","output_tokens","reasoning_output_tokens","letters")
DB = None
REVIEW_TRACKED = {}
SIGNAL_WORKER = None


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


def coordination(v, op="status"):
    if os.getenv("JOB_SOL")!="1":
        return {"reason":"ready","granted":True}
    return pairing.cloud(DB,op,v)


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


def write_usage(db):
    counters={k:USAGE_BASE.get(k,0)+candidate.STATS.get(k,0) for k in COUNTERS}
    STATUS["usage_total"]=counters
    with db:
        flow.put(db,"accounting",counters)
        flow.put(db,"preferred_retry",candidate.RETRY_AT)


def checkpoint(db):
    write_usage(db)
    with sqlite3.connect(":memory:") as copy:
        db.backup(copy)
        DB.put("queue",gzip.compress(copy.serialize(),compresslevel=3))
    save_state()
    DB.put("login",Path("login.json").read_bytes())
    # Only acknowledge review delivery after successful durable queue+state save.
    if DOT_FINAL_REVIEW and REVIEW_TRACKED:
        STATUS["review_inbox_acked"]=STATUS.get("review_inbox_acked",0)+review_inbox.ack_after_checkpoint(DB,db,REVIEW_TRACKED)
    if DOT_FINAL_REVIEW:
        publish_dot_shortlist(db,a.read(a.STATE,{}))


def publish_dot_shortlist(db,state):
    def wake(candidates):
        try:
            if SIGNAL_WORKER is not None:
                SIGNAL_WORKER.offer(candidates)
            else:
                STATUS["dot_event"]={"status":"disabled","new":0}
        except Exception:
            STATUS["dot_event"]={"status":"unavailable"}
    try:
        prior_ids,_,_=a.prior(sys.modules[__name__])
        STATUS["dot_shortlist_count"]=review_inbox.publish_shortlist(DB,db,state,prior_ids,notify=wake)
        STATUS.pop("dot_shortlist_error",None)
    except Exception:
        # Shortlist survives event transport failure; periodic polling remains.
        STATUS["dot_shortlist_error"]="unavailable"


def poll_dot_review(db,state):
    # The same single sender can accept fresh Dot reviews during its normal run.
    # No extra workflow dispatch, no model fallback and no remote config overwrite.
    merged,tracked,summary=review_inbox.restore(DB,db,state,candidate.CONF,candidate.RESUMES)
    STATUS["review_inbox"]=summary
    if not summary.get("error") and tracked:
        if merged!=candidate.CONF.get("reviewed_letters",{}):
            review_inbox.write_run_config(candidate.CONF,merged)
        REVIEW_TRACKED.update(tracked)
        with db:
            flow.reviewed_matches(db,state,candidate)
    return not bool(summary.get("error"))


def progress(db):
    counts=dict(db.execute("select stage,count(*) from jobs group by stage"))
    tracks=dict(db.execute("select json_extract(data,'$._track'), count(*) from jobs where score is not null and json_extract(data,'$._track') is not null group by 1"))
    STATUS.update(counts=counts,checked=time.time(),sent=a.read(a.STATE,{}).get("sent",0),gemini=dict(core.METRICS),text_gemini=dict(core.TEXT_STATS),tracks=tracks)
    STATUS["fast_pending"]=db.execute("select count(*) from jobs where first>? and json_extract(data,'$._fast_until')>? and stage in ('gemini','full','details','prescore','shortlist','gpt','ready')",(time.time()-970,time.time())).fetchone()[0]
    STATUS["screen_counts"]=dict(db.execute("""select stage,count(*) from jobs
        where json_extract(data,'$._check1') is not null group by stage"""))
    STATUS["reconsidered"]=dict(db.execute("""select stage,count(*) from jobs
        where json_extract(data,'$._prior_score') is not null group by stage"""))
    STATUS["scoring"]=dict(candidate.STATS)
    STATUS["middle_results"]=dict(db.execute("""select json_extract(data,'$._gemini.result'),count(*)
        from jobs where json_extract(data,'$._gemini.result') is not null group by 1"""))
    write_usage(db)
    if candidate.STATS.get("reserve") and time.time()-flow.get(db,"reserve_note",0)>86400:
        msg=("Сохранил последние 20% лимита основного аккаунта." if candidate.STATS["reserve"]=="protected"
             else "Не удалось проверить остаток лимита основного аккаунта.")
        if core.tg(msg+" Резервная оценка на паузе, поиск продолжается."):
            with db:
                flow.put(db,"reserve_note",time.time())
    DB.put("health",json.dumps(STATUS).encode())


def run(store,*,event_token=None):
    global DB,SIGNAL_WORKER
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
        core.tg("На rabota.by появилась капча. Отправка приостановлена, очередь сохранена." if status=="captcha" else "Облачные отклики остановлены. Площадка не подтвердила вход.")
        return
    store.put("login",Path("login.json").read_bytes())
    if not DOT_FINAL_REVIEW and os.getenv("JOB_SOL")!="1":
        original=candidate.pi_chatgpt
        def score(*args,**kwargs):
            before=Path("pi/auth.json").read_bytes()
            try:
                return original(*args,**kwargs)
            finally:
                after=Path("pi/auth.json").read_bytes()
                if before!=after:
                    store.put("oauth",after)
        candidate.pi_chatgpt=score
    with flow.database() as db:
        candidate.RETRY_AT=flow.get(db,"preferred_retry",0)
        previous=flow.get(db,"accounting")
        if previous is None:
            try:
                previous=json.loads(store.get("health")).get("scoring",{})
            except (OSError,ValueError):
                previous={}
        USAGE_BASE.update({k:previous.get(k,0) for k in COUNTERS})
        with db:
            if not flow.get(db,"ab_reviewed"):
                db.execute("""update jobs set stage='gpt',reason='',score=null
                              where (stage='gpt_no' and reason in ('fit','unverified') and score>=4)
                                or stage='ready'""")
                flow.put(db,"ab_reviewed",True)
            if not flow.get(db,"restored_screen"):
                db.execute("update jobs set stage='prescore' where stage='gpt'")
                flow.put(db,"restored_screen",True)
            # Reconsider previous text rejections and unscored candidates once.
            # Do not revisit jobs with a final decision, reservation or submission.
            if not flow.get(db,"text_screen_v2"):
                db.execute("""update jobs set stage='prescore',retry=0
                              where stage in ('pre_no','gpt') and score is null""")
                flow.put(db,"text_screen_v2",True)
            if not flow.get(db,"verified_fit_v1"):
                # Revisit prior strong matches only. Keep the old result for audit.
                db.execute("""update jobs set stage='gpt',retry=0,
                    data=json_set(data,'$._prior_score',score,'$._prior_reason',reason,'$._screened',0),
                    reason='',score=null
                    where stage='gpt_no' and
                    (reason='age_or_demand' or (reason='fit' and score>=5 and
                    (json_extract(data,'$._gemini.a')>=7 or json_extract(data,'$._gemini.auto')>=80)))""")
                flow.put(db,"verified_fit_v1",True)
            flow.reconsider(db,state["attempts"])
            if DOT_FINAL_REVIEW:
                merged,tracked,summary=review_inbox.restore(store,db,state,candidate.CONF,candidate.RESUMES)
                STATUS["review_inbox"]=summary
                if tracked:
                    # `private.json` is the run's TemporaryDirectory copy, not
                    # durable private config. The browser subprocess needs the same review.
                    review_inbox.write_run_config(candidate.CONF,merged)
                    REVIEW_TRACKED.update(tracked)
            flow.reviewed_matches(db,state,candidate)
        if os.getenv("JOB_SOL")=="1":
            STATUS["imported"]=pairing.import_primary(store,flow,db)
    a.LIVE.write_text("applications-only")
    me=sys.modules[__name__]
    stop=threading.Event()
    if DOT_FINAL_REVIEW and event_token:
        SIGNAL_WORKER=review_signal.SignalWorker(flow.database,
            lambda stats:STATUS.update(dot_event=stats),github=review_signal.Github(event_token))
    def task(fn,period):
        with flow.database() as db:
            while not stop.is_set():
                start=time.monotonic()
                delay=period
                try:
                    done=fn(db,me)
                    if fn is flow.prescore:
                        STATUS["prescored"]=STATUS.get("prescored",0)+done
                    if fn is flow.review:
                        STATUS.pop("waiting_model",None)
                    if fn is flow.details:
                        STATUS["processed"]=STATUS.get("processed",0)+done
                    STATUS[fn.__name__+"_seconds"]=round(time.monotonic()-start,2)
                    STATUS[fn.__name__]=time.time()
                except Exception as exc:
                    db.rollback()
                    log("ошибка этапа",fn.__name__,type(exc).__name__+":"+str(getattr(exc,"errno",None))+":"+str(exc.__traceback__.tb_next.tb_lineno if exc.__traceback__.tb_next else 0))
                    delay=120
                    if isinstance(exc,candidate.SubscriptionUnavailable):
                        delay=600
                        STATUS["waiting_model"]=time.time()+delay
                    if isinstance(exc,RuntimeError) and str(exc).startswith("site "):
                        delay=900
                stop.wait(max(3,delay-(time.monotonic()-start)))
    threads=[threading.Thread(target=task,args=(fn,period),daemon=True) for fn,period in
             [(flow.search_tick,25),(flow.filter_tick,3),(flow.details,8),(flow.prescore,4),(flow.shortlist_tick,4),(flow.review,4),(flow.catalog_tick,90)]]
    for th in threads:
        th.start()
    start=time.monotonic()
    beat="starting"
    healthy=False
    last_beat=last_copy=last_dot_poll=last_dot_publish=float("-inf")
    dot_poll_period=30
    with flow.database() as db:
        try:
            while time.monotonic()-start<32*60-int(os.getenv("STANDBY_SECONDS","0")):
                if os.getenv("JOB_SOL")=="1" and time.monotonic()-last_beat>10 and pairing.cloud(store)["owner"]!="cloud":
                    healthy=True
                    beat="healthy"
                    print("Primary returned; checkpointing",flush=True)
                    break
                now=time.monotonic()
                if now-last_beat>12:
                    progress(db)
                    # A quota wait must never terminate collection or other workers.
                    healthy=all(time.time()-STATUS.get(k,0)<360 for k in ("BY","REMOTE","filter_tick","details","catalog_tick"))
                    waiting=STATUS.get("waiting_model",0)>time.time() or time.time()-STATUS.get("review",STATUS["started"])>360
                    if not healthy:
                        beat="starting"
                    elif waiting:
                        beat="waiting_model"
                    elif candidate.STATS.get("route")=="backup":
                        beat="fallback"
                    else:
                        beat="healthy"
                    if not store.control(beat=beat).get("live"):
                        return
                    last_beat=now
                    if now-start>540 and not healthy:
                        break
                state=a.read(a.STATE,{})
                if DOT_FINAL_REVIEW and now-last_dot_poll>=dot_poll_period:
                    try:
                        dot_poll_period=30 if poll_dot_review(db,state) else 120
                    except Exception:
                        STATUS["review_inbox"]={"error":"inbox_unavailable"}
                        dot_poll_period=120
                    last_dot_poll=now
                if DOT_FINAL_REVIEW and now-last_dot_publish>=60:
                    # Preserve the existing publication cadence. The event is
                    # an asynchronous notification after successful publication.
                    publish_dot_shortlist(db,state)
                    last_dot_publish=now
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
                    if os.getenv("JOB_SOL")=="1":
                        pairing.export_pending(store,flow,db)
                    last_copy=now
                time.sleep(2)
        finally:
            stop.set()
            for th in threads:
                th.join(timeout=15)
            try:
                checkpoint(db)
                if os.getenv("JOB_SOL")=="1":
                    pairing.export_pending(store,flow,db)
                progress(db)
                store.control(beat=beat if healthy else "retry",end=True)
            finally:
                if SIGNAL_WORKER is not None:
                    SIGNAL_WORKER.close(); SIGNAL_WORKER=None
