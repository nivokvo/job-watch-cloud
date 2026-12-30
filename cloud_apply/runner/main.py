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
    if not dot_mode():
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
    if dot_mode():
        checks.append(("Dot review inbox",lambda: "ready" if isinstance(store.list_reviews(),list) else "unavailable"))
    else:
        checks.append(("Scoring", lambda: "ready" if candidate.ask(["id=0 Python Intern, remote, 15 hours per week"],candidate.CONF["SCORE_PROMPT"],candidate.RATING_SCHEMA)[0] else "empty"))
    for step, check in checks:
        try:
            status=check()
        except Exception as exc:
            status=type(exc).__name__
        good = good and status=="ready"
        print(step,status)
    if not good:
        raise RuntimeError("Not ready")
    print("Dry checks passed. No submissions.")


def main():
    os.umask(0o077)
    store=Store(json.loads(os.environ.pop("ASTRA_STORE")))
    import_auth=os.environ.pop("JOB_CHATGPT_BACKUP",None)
    event_token=os.environ.pop("DOT_EVENT_GITHUB_TOKEN",None)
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
