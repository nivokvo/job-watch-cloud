"""One private working directory per run. Never log vacancy or profile data."""
import gzip
import json
import os
import sys
import tempfile
from pathlib import Path
from store import Store


def dot_mode():
    return os.environ.get("DOT_FINAL_REVIEW") == "1"


def restore(store):
    Path("private.json").write_bytes(store.get("private"))
    conf = json.loads(Path("private.json").read_text())
    Path("gemini.env").write_text("".join(f"{k}={v}\n" for k,v in conf["keys"].items()))
    if not dot_mode() and os.getenv("JOB_SOL")!="1":
        Path("pi").mkdir(mode=0o700)
        Path("pi/auth.json").write_bytes(store.get("oauth"))
    Path("login.json").write_bytes(store.get("login"))
    state = json.loads(gzip.decompress(store.get("state")))
    for name in ("applications.json","applied.jsonl","negotiations.json","rejected.json"):
        Path(name).write_text(state[name])
    Path("vacancies.sqlite3").write_bytes(gzip.decompress(store.get("queue")))


def dry_run(store):
    import browser, candidate, core, vacancy_flow as flow
    good=True
    with flow.database() as db:
        assert flow.get(db,"seeded") and db.execute("pragma quick_check").fetchone()[0]=="ok"
    print("Queue ready")
    checks=[
        ("Profile", lambda: browser.check()),
        ("Search", lambda: "ready" if flow.search("BY",0)[0] else "empty"),
        ("Decision", lambda: "ready" if core.dec_gate([dict(id=1,name="Python Intern")]) else "empty"),
    ]
    if os.getenv("JOB_SOL")=="1":
        import pairing
        def verify():
            import time, secrets
            keys = [secrets.token_hex(32) for _ in range(2)]
            def call(side, op):
                return pairing.request(store.base,store.access,side,op,keys=keys,test=True)
            assert call("mac","heartbeat")["owner"]=="mac"
            assert not call("cloud","claim")["granted"]
            time.sleep(4)
            assert call("cloud","claim")["granted"]
            assert call("mac","heartbeat")["owner"]=="mac"
            assert call("mac","claim")["reason"]=="duplicate"
            return "ready"
        checks.append(("Handoff",verify))
        def rate():
            class Pick:
                @staticmethod
                def verdict(*args):return True,""
            sample=dict(id=1,name="Python Intern",desc="Remote, flexible 15h/week, test Python REST APIs and maintain CI tests.")
            result=candidate.score_batch([sample],Pick)
            return "ready" if len(result)==1 and "letter" not in result[0] else "empty"
        import time
        sample=dict(id=1,name="Python Intern",desc="Remote, flexible 15h/week, test Python REST APIs and maintain CI tests.",_priority_until=time.time()+180)
        checks.append(("Full decision", lambda:"ready" if core.dec_gate([sample],full=True) else "empty"))
        checks.append(("Text",lambda:"ready" if 1 in core.prescore(store,[sample]) else "empty"))
        checks.append(("Sol",rate))
    elif dot_mode():
        checks.append(("Dot review inbox",lambda: "ready" if isinstance(store.list_reviews(),list) else "unavailable"))
    else:
        checks.append(("Scoring", lambda: "ready" if candidate.ask(["id=0 Python Intern, remote, 15 hours per week"],candidate.CONF["SCORE_PROMPT"],candidate.RATING_SCHEMA)[0] else "empty"))
    for step, check in checks:
        try:
            status=check()
        except Exception as exc:
            status=type(exc).__name__
            if step=="Sol":
                print("Quota check",candidate.STATS.get("reserve","ok"),flush=True)
        good = good and status=="ready"
        print(step,status,flush=True)
    if not good:
        raise RuntimeError("Not ready")
    print("Dry checks passed. No submissions.")


def main():
    os.umask(0o077)
    store=Store(json.loads(os.environ.pop("ASTRA_STORE")))
    import_auth=os.environ.pop("JOB_CHATGPT_BACKUP",None)
    event_token=os.environ.pop("DOT_EVENT_GITHUB_TOKEN",None)
    if os.getenv("JOB_SOL")=="1" and os.getenv("CHECK_ONLY")=="false":
        import time,pairing
        start=time.monotonic()
        while pairing.cloud(store)["owner"]!="cloud":
            if not store.control(beat="healthy").get("live"):
                return
            if time.monotonic()-start>=32*60:
                store.control(beat="healthy",end=True)
                return
            if time.monotonic()-start<5:
                print("Standby: primary online",flush=True)
            time.sleep(12)
        os.environ["STANDBY_SECONDS"]=str(int(time.monotonic()-start))
        print("Cloud takeover",flush=True)
    with tempfile.TemporaryDirectory() as folder:
        os.chdir(folder)
        restore(store)
        import candidate
        candidate.BACKUP_AUTH=None if dot_mode() else import_auth
        if os.environ.get("CHECK_ONLY") != "false":
            dry_run(store)
        else:
            import runtime
            runtime.run(store,event_token=event_token)


if __name__=="__main__":
    try:
        main()
    except Exception as exc:
        print("Stopped",type(exc).__name__,getattr(exc,"code",0))
        sys.exit(1)
