"""Два потока поиска и одна долговечная очередь. Сходство названий не заменяет оценку."""

import html
import json
import math
import re
import sqlite3
import subprocess
import time
from pathlib import Path

ROOT = Path.cwd()
SOURCES = {"BY": "area=16", "REMOTE": "work_format=REMOTE"}
ORDER = (
    "order_by=publication_time&items_on_page=100&enable_snippets=true&mixing_similar_queries=false"
)
FIELDS = [
    "id",
    "name",
    "company",
    "employer",
    "area",
    "sal",
    "exp",
    "formats",
    "hours",
    "pub",
    "publication_ts",
    "resp",
    "req",
    "resp_text",
    "test",
    "antifraud",
    "contract",
]


def database(path=ROOT / "vacancies.sqlite3"):
    db = sqlite3.connect(path, timeout=15)
    db.row_factory = sqlite3.Row
    db.executescript("""
    PRAGMA journal_mode=WAL;
    CREATE TABLE IF NOT EXISTS jobs(
        id INTEGER PRIMARY KEY, source TEXT NOT NULL, data TEXT NOT NULL, stage TEXT NOT NULL,
        first REAL NOT NULL, seen REAL DEFAULT 0, retry REAL DEFAULT 0,
        p1 REAL,p2 REAL,office REAL,score INTEGER, reviewed REAL, reason TEXT DEFAULT '',
        checked REAL DEFAULT 0, in_by INTEGER DEFAULT 0, in_remote INTEGER DEFAULT 0);
    CREATE INDEX IF NOT EXISTS pending_stage ON jobs(stage,retry);
    CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, value TEXT NOT NULL);
    """)
    return db


def get(db, k, default=None):
    row = db.execute("select value from meta where k=?", (k,)).fetchone()
    return json.loads(row[0]) if row else default


def put(db, k, v):
    db.execute("insert or replace into meta values(?,?)", (k, json.dumps(v)))


def ingest(db, rows, source, *, feed_kind=None):
    from timing import fresh_deadline
    now = time.time()
    n = 0
    for v in rows:
        if not str(v.get("id", "")).isdecimal() or not v.get("name"):
            continue
        data = {k: v[k] for k in FIELDS if k in v}
        data["id"] = int(v["id"])
        data["_timing"]={"ingest":now}
        if type(data.get("publication_ts")) in (int,float):
            data["_timing"]["published"]=data["publication_ts"]
        if source == "pending" and v.get("desc"):
            data["req"] = v["desc"][:300]
        fresh = source in SOURCES
        if fresh:
            until=fresh_deadline(data.get("pub"),now)
            if until:
                data.update(_fast_until=until,_discovered=now)
            # Observed timestamps only, not a claim about when the site first
            # made a vacancy visible. Preserve the initial snapshot on re-scan.
            trace=v.get("_feed_timing")
            keys=("feed_request_started","feed_response_received","feed_rows_ready")
            if isinstance(trace,dict) and feed_kind in ("head","overlap","history","catalog"):
                stamps=[trace.get(k) for k in keys]
                page=trace.get("feed_page")
                if (all(type(t) in (int,float) and 0<t<=now and math.isfinite(t) for t in stamps)
                        and stamps==sorted(stamps) and type(page) is int and page>=0):
                    data["_timing"].update(zip(keys,stamps))
                    data["_timing"].update(feed_source=source,feed_kind=feed_kind,feed_page=page,
                                           enqueue_started=time.time(),feed_version="initial")
                    if feed_kind=="head":
                        prior=trace.get("prior_head_status")
                        if prior in ("unknown","returned","published_after_prior","not_returned_complete","not_returned_in_range"):
                            data["_timing"]["prior_head_status"]=prior
                        at=trace.get("prior_head_response_received")
                        if type(at) in (int,float) and math.isfinite(at) and 0<at<=stamps[0]:
                            data["_timing"]["prior_head_response_received"]=at
        payload = json.dumps(data, ensure_ascii=False)
        row = db.execute(
            "insert or ignore into jobs(id,source,data,stage,first,seen,in_by,in_remote) values(?,?,?,'gemini',?,?,?,?)",
            (
                data["id"],
                source,
                payload,
                now,
                now if fresh else 0,
                int(source == "BY"),
                int(source == "REMOTE"),
            ),
        )
        n += row.rowcount
        if not row.rowcount and fresh:
            # При повторной публикации даём новой версии пройти фильтры заново.
            old = db.execute(
                "select data,stage,seen,first from jobs where id=?", (data["id"],)
            ).fetchone()
            prev = json.loads(old["data"])
            if prev.get("_discovered") and "_discovered" in data and prev.get("pub")==data.get("pub"):
                data["_discovered"]=prev["_discovered"]
                payload=json.dumps(data,ensure_ascii=False)
            changed = (data.get("pub") or "") > (prev.get("pub") or "") or data["name"] != prev[
                "name"
            ]
            if not changed and isinstance(prev.get("_timing"),dict):
                data["_timing"]=prev["_timing"]
                payload=json.dumps(data,ensure_ascii=False)
            if changed and "feed_version" in data["_timing"]:
                data["_timing"]["feed_version"]="repost" if (data.get("pub") or "")>(prev.get("pub") or "") else "rename"
                data["_timing"]["first_ingest"]=old["first"]
                payload=json.dumps(data,ensure_ascii=False)
            if changed and old["stage"] not in ("attempted", "sent", "duplicate", "needs_visibility"):
                db.execute(
                    "update jobs set stage='gemini',retry=0,p1=NULL,p2=NULL,office=NULL,score=NULL,reason='',checked=0 where id=?",
                    (data["id"],),
                )
            db.execute(
                """update jobs set seen=?,in_by=max(in_by,?),in_remote=max(in_remote,?),
                       data=case when stage='gemini' then ? else data end where id=?""",
                (now, int(source == "BY"), int(source == "REMOTE"), payload, data["id"]),
            )
    return n


def seed(db, root=ROOT):
    if get(db, "seeded"):
        return
    attempts = {
        int(r["id"])
        for r in map(json.loads, (root / "applied.jsonl").open())
        if str(r.get("id")).isdecimal()
    }
    attempts.update(
        int(t["vacancy"])
        for t in json.loads((root / "negotiations.json").read_text()).values()
        if str(t.get("vacancy")).isdecimal()
    )
    counts = {}
    with db:
        for name, src in (
            ("pending.json", "pending"),
            ("applications_pending.json", "restart"),
            ("deep_queue.json", "deep"),
            ("../work/2026-12-21-decide/stream.json", "sample"),
            ("found.jsonl", "found"),
        ):
            path = root / name
            if not path.exists():
                continue
            rows = (
                json.loads(path.read_text())
                if path.suffix == ".json"
                else reversed(list(map(json.loads, path.open())))
            )
            counts[src] = ingest(
                db,
                (v for v in rows if str(v.get("id")).isdecimal() and int(v["id"]) not in attempts),
                src,
            )
        put(db, "seeded", counts)
    return counts


def gate(db, decide, threshold, limit=100, source=None):
    sql = "select id,data from jobs where stage='gemini' and retry<=?"
    args = [time.time()]
    if source:
        sql += " and source=?"
        args.append(source)
    rows = db.execute(
        sql + " order by json_extract(data,'$._fast_until') desc,seen>0 desc,source='pending' desc,first limit ?", [*args, limit]
    ).fetchall()
    if not rows:
        return 0
    values = [json.loads(r["data"]) for r in rows]
    results = decide(values)
    good = 0
    with db:
        for v, row in zip(values, rows):
            latest = db.execute("select data,stage from jobs where id=?", (v["id"],)).fetchone()
            if latest["stage"] != "gemini" or latest["data"] != row["data"]:
                continue
            p = results.get(v["id"])
            if type(p) not in (int, float) or not math.isfinite(p) or not 0 <= p <= 1:
                db.execute("update jobs set retry=? where id=?", (time.time() + 180, v["id"]))
                continue
            db.execute(
                "update jobs set p1=?,stage=?,retry=0,data=json_set(data,'$._timing.brief',?) where id=?",
                (p, "details" if p >= threshold else "gemini_no", time.time(), v["id"]),
            )
            good += 1
    return good


def stats(db):
    return [
        tuple(r)
        for r in db.execute("""select source,count(*),count(p1),sum(stage='details'),
            count(p2),count(score),sum(stage='sent') from jobs group by source""")
    ]


def public(path, *, feed_timing=None):
    if feed_timing is not None:
        feed_timing["feed_request_started"]=time.time()
    r = subprocess.run(
        [
            "curl",
            "-sS",
            "-m",
            "25",
            "--max-filesize",
            "14000000",
            "-H",
            "Accept-Language: ru",
            "-w",
            "\n%{http_code}",
            "https://rabota.by/" + path,
        ],
        capture_output=True,
        timeout=32,
        check=False,
    )
    if feed_timing is not None:
        # curl completed; this is when the response bytes were received, not
        # the server-side visibility timestamp or first byte.
        feed_timing["feed_response_received"]=time.time()
    body, _, status = r.stdout.rpartition(b"\n")
    if status in (b"404", b"410") and path.startswith("vacancy/"):
        return None
    if r.returncode:
        raise RuntimeError("transfer failed")
    if status in (b"401", b"403") and path.startswith("vacancy/"):
        raise PermissionError("vacancy not public")
    if status in (b"301", b"302", b"307", b"308") and path.startswith("vacancy/"):
        raise ValueError("unverified redirect")
    if status != b"200":
        raise RuntimeError("site " + str(status[:3]))
    m = re.search(
        r'id="HH-Lux-InitialState"[^>]*>(.*?)</template>', body.decode("utf8", "replace"), re.DOTALL
    )
    if not m:
        raise RuntimeError("site missing data")
    return json.loads(html.unescape(m[1]), strict=False)


class FeedRows(list):
    """List-compatible response carrying page timing even for an empty page."""


def stamp_feed_rows(rows, timing, page):
    trace=dict(timing,feed_page=page,feed_rows_ready=time.time())
    stamped=FeedRows(rows)
    stamped.feed_trace=trace
    for row in stamped:
        row["_feed_timing"]=trace
    return stamped


def _head_observation(rows, total, more):
    # Store only bounded IDs and numeric observation metadata, never vacancy text.
    trace=getattr(rows,"feed_trace",None)
    if trace is None and rows:
        trace=rows[0].get("_feed_timing")
    stamps=[trace.get(k) for k in ("feed_request_started","feed_response_received","feed_rows_ready")] if isinstance(trace,dict) else []
    ids=[int(v["id"]) for v in rows if str(v.get("id","")).isdecimal()]
    valid=(len(stamps)==3 and all(type(t) in (int,float) and math.isfinite(t) and 0<t<=time.time() for t in stamps)
           and stamps==sorted(stamps) and trace.get("feed_page")==0 and len(rows)<=100
           and len(ids)==len(rows)==len(set(ids)))
    if not valid:
        return {"valid":False}
    pubs=[v.get("publication_ts") for v in rows]
    ordered=(bool(pubs) and all(type(t) in (int,float) and math.isfinite(t) and 0<t<=stamps[1] for t in pubs)
             and pubs==sorted(pubs,reverse=True))
    return {"valid":True,"response":stamps[1],"count":len(rows),"ids":ids,
            "complete":bool(rows) and more is False and total==len(rows),"sorted":ordered,
            "oldest":pubs[-1] if ordered else None,"newest":pubs[0] if ordered else None}


def _prior_head_context(v, previous):
    result={"prior_head_status":"unknown"}
    if not isinstance(previous,dict) or previous.get("valid") is not True:
        return result
    at=previous.get("response")
    trace=v.get("_feed_timing")
    started=trace.get("feed_request_started") if isinstance(trace,dict) else None
    if not all(type(t) in (int,float) and math.isfinite(t) for t in (at,started)) or not 0<at<=started:
        return result
    result["prior_head_response_received"]=at
    ids=previous.get("ids")
    count=previous.get("count")
    if not isinstance(ids,list) or type(count) is not int or count!=len(ids) or not 0<count<=100 or not all(type(i) is int for i in ids) or len(set(ids))!=count:
        return result
    if not str(v.get("id","")).isdecimal():
        return result
    if int(v["id"]) in ids:
        result["prior_head_status"]="returned"
        return result
    pub=v.get("publication_ts")
    if type(pub) not in (int,float) or not math.isfinite(pub) or pub<=0:
        return result
    if pub>at:
        result["prior_head_status"]="published_after_prior"
    elif previous.get("complete") is True:
        result["prior_head_status"]="not_returned_complete"
    elif previous.get("sorted") is True:
        lo,hi=previous.get("oldest"),previous.get("newest")
        if all(type(t) in (int,float) and math.isfinite(t) for t in (lo,hi)) and 0<lo<pub<=hi<=at:
            result["prior_head_status"]="not_returned_in_range"
    return result


def _mark_feed_error(exc, src, lane, page):
    # Exception metadata only; preserve type, message and existing runtime backoff.
    try:
        exc.feed_error_context={"source":src,"lane":lane,"page":page}
    except (AttributeError,TypeError):
        pass


def feed_error_status(exc, now):
    context=getattr(exc,"feed_error_context",None)
    if not isinstance(context,dict):
        return None
    source,lane,page=(context.get(k) for k in ("source","lane","page"))
    if not isinstance(source,str) or source not in SOURCES or lane not in ("head","overlap","history","catalog"):
        return None
    return {"source":source,"lane":lane,"page":page if type(page) is int and page>=0 else None,"at":now}


def search(src, page):
    import core

    timing={}
    result = public("search/vacancy?" + SOURCES[src] + "&" + ORDER + "&page=" + str(page),feed_timing=timing)[
        "vacancySearchResult"
    ]
    if int(result["criteria"]["page"]) != page:
        raise ValueError("unexpected page")
    nxt = (result.get("paging") or {}).get("next") or {}
    rows = [core.norm(v) for v in result["vacancies"]]
    rows=stamp_feed_rows(rows,timing,page)
    return (
        rows,
        int(result["totalResults"]),
        nxt.get("page") == page + 1 and not nxt.get("disabled", False),
    )


def scan(db, src, fetch=search, delay=time.sleep):
    context={"lane":"head","page":0}
    try:
        return _scan(db,src,fetch,delay,context)
    except Exception as exc:
        _mark_feed_error(exc,src,context["lane"],context["page"])
        raise


def _scan(db, src, fetch, delay, context):
    # Первый экран читаем заново. При всплеске идём до перекрытия с предыдущим экраном.
    old = set(get(db, "head" + src, []))
    page = added = 0
    previous = None
    history = get(db, "history" + src, 1)
    previous_observation=get(db,"head_observation"+src)
    while True:
        context.update(lane="head" if page==0 else "overlap",page=page)
        rows, total, more = fetch(src, page)
        ids = [int(v["id"]) for v in rows]
        if not ids and total:
            raise ValueError("empty page")
        if page == 0:
            head = ids
            observation=_head_observation(rows,total,more)
            for row in rows:
                trace=row.get("_feed_timing")
                if isinstance(trace,dict):
                    row["_feed_timing"]=dict(trace,**_prior_head_context(row,previous_observation))
        with db:
            added += ingest(db, rows, src, feed_kind="head" if page==0 else "overlap")
            if page==0:
                put(db,"head_observation"+src,observation)
        page += 1
        if not old or len(old.intersection(ids)) >= min(15, len(old)) or not more:
            break
        if page > 1 and previous == ids:
            raise ValueError("pagination stalled")
        previous = ids
        delay(1.5)
    with db:
        put(db, "head" + src, head)
        put(db, "total" + src, total)
        put(db, "last" + src, time.time())
        put(db, "depth" + src, page)
    # Отдельный проход по уже открытым вакансиям. Только штатные ссылки «дальше».
    if history is None and time.time() - get(db, "end" + src, time.time()) > 86400:
        history = 1
    if history is not None:
        history = max(history, page)
        if not more and page >= history:
            with db:
                put(db, "history" + src, None)
                put(db, "end" + src, time.time())
        else:
            context.update(lane="history",page=history)
            delay(1.5)
            rows, total, more = fetch(src, history)
            with db:
                added += ingest(db, rows, src, feed_kind="history")
                put(db, "history" + src, history + 1 if more else None)
                if not more:
                    put(db, "end" + src, time.time())
    return added, page, total



# Conservative textual exception to the clear mandatory-onsite blocker. Only
# negation attached to the relevant phrase or an explicit remote alternative
# qualifies; an unrelated «опыт не требуется» never changes the result.
_MANDATORY_SITE = re.compile(r"(?:только|исключительно)\s+(?:работа\s+)?(?:в офисе|на объекте|на месте)|обязательн\w*\s+(?:личн\w*\s+)?присутствие\s+(?:в офисе|на объекте)|office only|must be on.site",re.I)
_NEG_BEFORE = re.compile(r"(?:\bне\s+(?:(?:требуется|нужно|обязательно|предусмотрено|предполагается)\s+)?|\bнет\s+|\bnot\s+)$",re.I)
_NEG_AFTER = re.compile(r"^\s*(?:[,–—-]\s*)?(?:не\s+(?:требуется|обязательно|нужно|предусмотрено|предполагается|является\s+обязательным)|is\s+not\s+required)",re.I)
_REMOTE_ALTERNATIVE = re.compile(r"\b(?:возмож\w*|допуска\w*|разреш\w*)\s+(?:также\s+)?(?:работать\s+)?(?:удал[её]н\w*|дистанцион\w*|гибрид\w*)|\b(?:можно|можете)\s+(?:частично\s+)?(?:работать\s+)?(?:удал[её]нно|дистанционно)|(?:удал[её]н\w*|дистанцион\w*|гибрид\w*)\s+(?:работа\s+)?(?:возмож\w*|допуска\w*|разреш\w*)|(?:remote|hybrid)\s+(?:work\s+)?(?:is\s+)?(?:allowed|available|possible)",re.I)


def mandatory_abroad_site(desc,country):
    if not country or country=='BY':return False
    matches=list(_MANDATORY_SITE.finditer(desc))
    if not matches:return False
    positive=[m for m in matches if not _NEG_BEFORE.search(desc[max(0,m.start()-45):m.start()])
              and not _NEG_AFTER.search(desc[m.end():m.end()+45])]
    if not positive:return False
    # A positive contradictory alternative warrants full Decision, not safety
    # bypass. Guard local negation such as «не допускается удалёнка».
    for alt in _REMOTE_ALTERNATIVE.finditer(desc):
        if not _NEG_BEFORE.search(desc[max(0,alt.start()-45):alt.start()]) and not _NEG_AFTER.search(desc[alt.end():alt.end()+45]):
            return False
    return True

def refresh(v):
    raw = public("vacancy/" + str(int(v["id"])))
    if raw is None:
        return "closed", v
    job = raw["vacancyView"]["vacancyFull"]["vacancy"]
    if str(job["vacancyId"]) != str(v["id"]):
        return "changed", v
    status = job["status"]
    if status.get("archived") or status.get("disabled") or job.get("closedForApplicants"):
        return "closed", v
    if status.get("archived") is not False or status.get("approved") is False:
        return "manual", v
    area = job["area"]
    formats = job.get("workFormats") or []
    # Do not infer incompatibility from missing work-format tags. Decision/text
    # stages and final review check actual location and schedule from full text.
    company = job.get("company") or {}
    desc = " ".join(html.unescape(re.sub("<[^>]+>", " ", job.get("description") or "")).split())
    if mandatory_abroad_site(desc,area.get("countryIsoCode")):
        return "outside",v

    if not desc:
        raise ValueError("missing description")
    pub = job.get("publicationTimeIso") or v.get("pub")
    name = job.get("name") or ""
    if not name or not pub:
        return "manual", v
    now = time.time()
    current = dict(
        v,
        name=name,
        company=company.get("visibleName") or company.get("name") or v.get("company"),
        employer=str(company.get("id", "")),
        area=area.get("name"),
        country=area.get("countryIsoCode"),
        formats=formats,
        exp=job.get("workExperience"),
        pub=pub,
        desc=desc,
        hours=job.get("workingHours") or [],
        found_at=now,
        verified_active=now,
        test=bool(v.get("test") or job.get("userTestPresent")),
        url=f"https://rabota.by/vacancy/{int(v['id'])}",
        antifraud=bool(v.get("antifraud") or "HH_ANTIFRAUD" in str(job.get("vacancyProperties"))),
    )
    if current["antifraud"] or current["test"] or company.get("employerOnAdditionalCheck"):
        return "manual", current
    return "full", current


def move(db, vid, stage, reason="", **values):
    if not set(values) <= {"p1", "p2", "office", "score", "reviewed", "data", "checked", "retry"}:
        raise ValueError("unexpected column")
    values.setdefault("retry", 0)
    fields = ",".join(k + "=?" for k in values)
    db.execute(
        f"update jobs set stage=?,reason=?,{fields} where id=?",
        (stage, reason, *values.values(), vid),
    )


def details(db, w, limit=4, delay=time.sleep, reader=refresh):
    # Свежие и пропущенные идут параллельно. У старых есть своя доля в каждом пакете.
    now = time.time()
    import applications

    ids, names, _letters = applications.prior(w)
    rejected = w.rejected()
    q = "select id,data from jobs where stage='details' and retry<=? and "
    # Сначала самые сильные оценки из каждой группы, независимо от файла и даты.
    # В каждой группе одно место для самой давней записи, чтобы очередь двигалась.
    def ranked(where):
        top = db.execute(q + where + " order by (reason='stale') desc,p1 desc,first,id limit ?", (now,limit)).fetchall()
        if len(top) > 2:
            oldest = db.execute(q + where + " order by first,id limit 1", (now,)).fetchone()
            if oldest and oldest["id"] not in {r["id"] for r in top[:2]}:
                top = top[:2] + [oldest] + [r for r in top[2:] if r["id"] != oldest["id"]]
        return top

    recent, backlog = ranked("seen>0"), ranked("seen=0")
    rows = []
    if limit==4 and int(now//10)%5==0:
        recent=recent[2:3]+recent[:2]+recent[3:]
        backlog=backlog[2:3]+backlog[:2]+backlog[3:]
    for i in range(max(len(recent),len(backlog))):
        for group in (recent,backlog):
            if i < len(group) and len(rows)<limit:
                rows.append(group[i])
    urgent=db.execute(q+"first>? and json_extract(data,'$._fast_until')>? order by p1 desc,first limit ?",(now,now-970,now,limit)).fetchall()
    top_ids={r["id"] for r in urgent}
    rows=(urgent+[r for r in rows if r["id"] not in top_ids])[:limit]
    denials = get(db,"denials",0)
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=2) as pool:
        def downloads():
            previous=None
            for r in rows:
                v=json.loads(r["data"])
                if str(r["id"]) in ids or (v.get("company") and applications.key(v) in names):
                    with db:
                        move(db,r["id"],"duplicate")
                    continue
                if previous:
                    delay(1.8)
                    if previous[1].done():
                        yield previous
                        previous=None
                current=(r,pool.submit(reader,v))
                if previous:
                    yield previous
                previous=current
            if previous:
                yield previous
        for r,future in downloads():
            try:
                stage,v=future.result()
                if denials:
                    with db:
                        put(db,"denials",0)
                denials = 0
            except PermissionError:
                with db:
                    move(db, r["id"], "restricted", "not_public", checked=time.time())
                denials += 1
                with db:
                    put(db,"denials",denials%2)
                if denials >= 2:
                    raise RuntimeError("site access denied") from None
                continue
            except (ValueError, TypeError, KeyError):
                with db:
                    move(db, r["id"], "details", "parse", retry=time.time() + 1800)
                continue
            latest=db.execute("select stage,data from jobs where id=?", (r["id"],)).fetchone()
            if latest["stage"] != "details" or latest["data"] != r["data"]:
                continue
            if stage == "full" and (
                v["company"] in rejected
                or re.search(w.SKIP_COMPANY, v["company"] or "", re.IGNORECASE)
                or re.search(w.core.DISABLED, v["desc"], re.IGNORECASE)
                or w.pick.bans_ai(v["desc"])
            ):
                stage = "manual"
            with db:
                v.setdefault("_timing",{})["details"]=time.time()
                move(db, r["id"], stage, data=json.dumps(v, ensure_ascii=False), checked=time.time())
    return len(rows)


def full_gate(db, w):
    rows = db.execute(
        "select id,data from jobs where stage='full' and retry<=? order by json_extract(data,'$._fast_until') desc,seen>0 desc,checked limit 40",
        (time.time(),),
    ).fetchall()
    if not rows:
        return 0
    try:
        results = w.core.dec_gate([json.loads(r["data"]) for r in rows], full=True)
    except RuntimeError:
        results = {}
    with db:
        for r in rows:
            if db.execute("select stage from jobs where id=?", (r["id"],)).fetchone()[0] != "full":
                continue
            x = results.get(r["id"]) or {}
            p, o = x.get("fit"), x.get("office")
            if not all(
                type(a) in (float, int) and math.isfinite(a) and 0 <= a <= 1 for a in (p, o)
            ):
                move(db, r["id"], "full", "incomplete", retry=time.time() + 180)
                continue
            stage = "gpt" if p >= w.DEC_S2 and o < w.DEC_OFFICE else "gemini_full_no"
            if stage=="gpt" and getattr(w,"USE_PRESCORE",False) is True:
                stage="prescore"
            v=json.loads(r["data"]);v.setdefault("_timing",{})["full"]=time.time()
            move(db, r["id"], stage, p2=p, office=o,data=json.dumps(v,ensure_ascii=False))
    return len(rows)


def prescore(db,w):
    now=time.time()
    rows=db.execute("""select id,data,p1,p2,office,score,checked,retry from jobs where stage='prescore' and retry<=?
        order by coalesce(json_extract(data,'$._fast_until')>?,0) desc,p2 desc,checked limit 40""",
        (now,now)).fetchall()
    if not rows:
        return 0
    # Split timed-out batches to avoid losing the same group on a long posting.
    if rows[0]["retry"]>0:
        rows=rows[:4]
    vs=[dict(json.loads(r["data"]),_gate_fit=r["p2"] or 0) for r in rows]
    if len(rows)<8 and all(now-r["checked"]<20 for r in rows) and not any(v.get("_fast_until",0)>now for v in vs):
        return 0
    pre=w.core.prescore(w.DB,vs)
    n=0
    with db:
        for r,v in zip(rows,vs):
            vid=r["id"]
            decision=pre.get(vid)
            if type(decision) is not bool:
                # In the old pipeline an unavailable text prescore eventually
                # handed the task to the final reviewer, not to the sender.
                # Keep the existing retry/backoff first; after the second
                # unsuccessful attempt, only a fully Decision-screened, fresh
                # and never text-rejected posting may go to Dot review.
                stored=json.loads(r["data"])
                from dot_review_handoff import fresh,is_stamp
                timing=stored.get("_timing") or {}
                gate_vals=(r["p1"],r["p2"],r["office"])
                desc=stored.get("desc")
                eligible=(getattr(w,"DOT_FINAL_REVIEW",False) is True
                    and all(type(x) in (float,int) and math.isfinite(x) and 0<=x<=1 for x in gate_vals)
                    and gate_vals[0]>=w.DEC_S1 and gate_vals[1]>=w.DEC_S2 and gate_vals[2]<w.DEC_OFFICE
                    and isinstance(desc,str) and 80<=len(desc)<12000 and bool(stored.get("company"))
                    and fresh(stored,r["checked"],now) and is_stamp(timing.get("full"))
                    and not mandatory_abroad_site(desc,stored.get("country"))
                    and r["score"] is None and not any(stored.get(k) for k in ("_gemini","_check1","_check2","_prior_score","_prior_reason"))
                    and "text" not in timing)
                if eligible:
                    attempts=stored.get("_text_missing_attempts",0)
                    attempts=attempts+1 if type(attempts) is int and 0<=attempts<2 else 1
                    stored["_text_missing_attempts"]=attempts
                    if attempts>=2:
                        stored.setdefault("_timing",{})["dot_pending"]=time.time()
                        n+=db.execute("""update jobs set stage='review_needed',reason='dot_text_unavailable',
                            score=NULL,retry=0,data=? where id=? and stage='prescore' and data=?""",
                            (json.dumps(stored,ensure_ascii=False),vid,r["data"])).rowcount
                        continue
                    db.execute("update jobs set retry=?,data=? where id=? and stage='prescore' and data=?",
                        (time.time()+180,json.dumps(stored,ensure_ascii=False),vid,r["data"]))
                else:
                    db.execute("update jobs set retry=? where id=? and stage='prescore' and data=?",
                               (time.time()+180,vid,r["data"]))
                continue
            v.pop("_text_missing_attempts",None)
            v.pop("_gate_fit",None)
            v["_screened"]=time.time()
            v.setdefault("_timing",{})["text"]=time.time()
            n+=db.execute("update jobs set stage=?,retry=0,data=? where id=? and stage='prescore' and data=?",
                       ("shortlist" if decision else "pre_no",json.dumps(v,ensure_ascii=False),vid,r["data"])).rowcount
    if not any(type(x) is bool for x in pre.values()):
        raise RuntimeError("no preliminary scores")
    return n



def shortlist_tick(db,w):
    now=time.time()
    rows=db.execute("""select id,data,p2,checked,retry from jobs where stage='shortlist' and retry<=?
        order by coalesce(json_extract(data,'$._fast_until')>?,0) desc,
        coalesce(json_extract(data,'$._prior_score'),0) desc,checked limit 40""",(now,now)).fetchall()
    if not rows:
        return 0
    if rows[0]["retry"]:
        rows=rows[:3]
    vs=[dict(json.loads(r["data"]),_gate_fit=r["p2"] or 0) for r in rows]
    if len(rows)<8 and all(now-v.get("_screened",0)<45 and v.get("_fast_until",0)<=now for v in vs):
        return 0
    results=w.core.finalists(vs)
    n=0
    with db:
        for v,r in zip(vs,rows):
            stage=results.get(v["id"])
            if stage not in ("screen_no","review_needed","gpt"):
                db.execute("update jobs set retry=? where id=? and stage='shortlist' and data=?",
                           (now+180,v["id"],r["data"]))
                continue
            v.pop("_gate_fit",None)
            v["_screened"]=now
            v.setdefault("_timing",{})["shortlist"]=now
            check=v.get("_check2") or v.get("_check1") or {}
            reason="gemini_final"
            if stage=="review_needed":
                from shortlist import custom_response
                reason="employer_request" if custom_response(v) or check.get("action")=="manual" else "conflicting_assessments"
            n+=db.execute("""update jobs set stage=?,data=?,retry=0,reason=?
                where id=? and stage='shortlist' and data=?""",
                (stage,json.dumps(v,ensure_ascii=False),reason if stage!="gpt" else "",v["id"],r["data"])).rowcount
    return n


def reconsider(db, attempts):
    """One migration. Never reopen any submitted, attempted or reserved job."""
    if get(db,"shortlist_v1"):
        return
    db.execute("update jobs set stage='shortlist' where stage='gpt'")
    for row in db.execute("""select id,score,reason,data from jobs where stage='gpt_no' and
        (score>=6 or (score=5 and reason in ('manual_work','fit','full_check','unclear'))
        or (score>=4 and json_extract(data,'$._gemini.a')>=8))""").fetchall():
        if str(row["id"]) in attempts or json.loads(row["data"]).get("_proposal"):
            continue
        db.execute("""update jobs set stage='shortlist',retry=0,
            data=json_set(data,'$._prior_score',score,'$._prior_reason',reason,'$._screened',0),
            score=null,reason='' where id=? and stage='gpt_no'""",(row["id"],))
    put(db,"shortlist_v1",True)


def review(db, w, model=None):
    """Фиксировать решения по всем кандидатам, в том числе по отказам."""
    import applications as a
    import candidate

    now = time.time()
    ids, names, letters = a.prior(w)
    q = "select id,data,checked from jobs where stage='gpt' and "
    recent = db.execute(q + "seen>0 order by coalesce(json_extract(data,'$._fast_until')>?,0) desc,p2 desc,checked limit 15",(now,)).fetchall()
    history = db.execute(q+"seen=0 order by p2 desc,checked limit 15").fetchall()
    # Full briefs are unchanged. Batch older roles; never wait on a new one.
    urgent=sum(a.is_new(json.loads(r["data"]),now) for r in recent)
    batch=15
    take = min(len(recent), max(urgent,8,batch-len(history)))
    original = {r["id"]:r["data"] for r in recent+history}
    group = []
    with db:
        for r in recent[:take] + history[: batch - take]:
            v = json.loads(r["data"])
            if str(v["id"]) in ids or a.key(v) in names:
                move(db, r["id"], "duplicate")
            elif now - r["checked"] > 86400:
                move(db, r["id"], "details", "stale")
            elif not a.eligible(v, now):
                move(db, r["id"], "manual", "ineligible")
            else:
                group.append(v)
    if not group:
        return 0
    # Opt-in: use the already-reviewed-letter route instead of spending the
    # final ChatGPT/Codex model quota. Never generate or promote a proposal here.
    if model is None and getattr(w,"DOT_FINAL_REVIEW",False) is True:
        moved=0
        with db:
            for v in group:
                moved+=db.execute("""update jobs set stage='review_needed',reason='dot_final',retry=0,
                     data=json_set(data,'$._timing.dot_pending',?) where id=? and stage='gpt' and data=?""",(now,v["id"],original[v["id"]])).rowcount
        return moved
    if (model is None and len(group)<batch and not any(a.is_new(v,now) for v in group)
            and all(now-v.get("_screened",0)<300 for v in group)):
        return 0
    if model is not None:
        results=candidate.evaluate(group,model)
    else:
        results=candidate.score_batch(group,w.pick)
    with db:
        for v, d in zip(group, results):
            stage = "gpt_no"
            reason = d["reason"]
            if reason == "draft":
                if not w.pick.verdict(v, d)[0]:
                    reason = "age_or_demand"
                elif d["letter"] in letters:
                    reason = "identical"
                elif candidate.valid_letter(d["letter"], v):
                    stage = "ready"
                    v["_proposal"] = d
            # A high-fit but ambiguous rating must be surfaced for review, not
            # silently finalized as a rejection. It cannot produce a proposal.
            ambiguous = reason == "unclear" and (d.get("track") == "A" or (
                d.get("track") == "B" and d.get("auto_pct", 0) >= 80))
            if stage=="gpt_no" and d["score"]>=6 and (ambiguous or reason in (
                    "unverified","employer_request","age_or_demand","manual","identical")):
                stage = "review_needed"
            v["_track"]=d.get("track","skip")
            v["_auto_pct"]=d.get("auto_pct")
            db.execute(
                "update jobs set stage=?,reason=?,score=?,reviewed=?,data=? where id=? and stage='gpt' and data=?",
                (stage, reason, d["score"], now, json.dumps(v, ensure_ascii=False), v["id"], original[v["id"]]),
            )
            w.log(candidate.ROUTE, v["id"], d["score"], stage, reason)
    return len(group)


def reviewed_matches(db, state, candidate):
    """Only promote explicitly reviewed, unchanged, unattempted openings."""
    for vid,item in candidate.CONF.get("reviewed_letters",{}).items():
        if vid in state["attempts"] or not vid.isdecimal():
            continue
        row=db.execute("select data from jobs where id=? and stage='review_needed'",(vid,)).fetchone()
        if not row:
            continue
        v=json.loads(row["data"])
        if not candidate.reviewed_letter(vid,item["letter"],item["resume"],v):
            continue
        if not 6<=item["score"]<=10 or v.get("_proposal"):
            continue
        v.setdefault("_timing",{})["dot_ready"]=time.time()
        v["_proposal"]=dict(model=candidate.ROUTE,generator="reviewed",reason="draft",
            reviewed_match=True,**{k:item[k] for k in ("letter","resume","score","track","auto_pct")})
        db.execute("""update jobs set stage='ready',reason='reviewed',score=?,data=?
            where id=? and stage='review_needed' and data=?""",
            (item["score"],json.dumps(v,ensure_ascii=False),vid,row["data"]))


def send_next(db, w, state, reader=refresh):
    import applications as a
    import candidate

    now = time.time()
    if not a.live() or state.get("paused") or not w.AUTO_APPLY:
        return
    recent = [at for at in state["attempts"].values() if now - at < 86400]
    if len(recent) >= w.APPLY_PER_DAY:
        return
    r = db.execute(
        """select id,data,score,checked from jobs where stage='ready'
           order by coalesce(json_extract(data,'$._fast_until')>?,0) desc,score desc,reviewed limit 1""",(now,)
    ).fetchone()
    if not r:
        return
    v = json.loads(r["data"])
    if now < a.next_allowed(w,state,v):
        return
    d = v.pop("_proposal")
    vid = str(v["id"])
    ids, names, letters = a.prior(w)
    if vid in ids or vid in state["attempts"] or a.key(v) in names or d["letter"] in letters:
        with db:
            move(db, r["id"], "duplicate")
        return
    if (
        d.get("track") not in ("A","B")
        or (d.get("track")=="B" and d.get("auto_pct",0)<80)
        or not candidate.valid_letter(d["letter"], v)
        or d.get("model") != candidate.ROUTE
        or d["score"] != r["score"]
        or not (d.get("generator") in (candidate.MODEL,candidate.BACKUP)
                or d.get("generator")=="reviewed" and candidate.reviewed_letter(vid,d["letter"],d["resume"],v))
    ):
        with db:
            move(db, r["id"], "manual", "policy")
        return
    # Ещё раз проверяем закрытие и текст прямо перед отправкой, даже у старой вакансии.
    try:
        stage, current = reader(v)
    except PermissionError:
        with db:
            move(db, r["id"], "restricted", "not_public")
        return
    except (ValueError, TypeError, KeyError):
        with db:
            move(db, r["id"], "manual", "unverified")
        return
    if stage != "full" or current["company"] in w.rejected():
        with db:
            move(db, r["id"], stage if stage != "full" else "manual")
        return
    if now - r["checked"] > 86400 or any(
        v.get(k) != current.get(k)
        for k in (
            "desc",
            "name",
            "company",
            "employer",
            "formats",
            "hours",
            "exp",
            "pub",
            "sal",
            "country",
            "test",
        )
    ):
        with db:
            move(
                db,
                r["id"],
                "gemini",
                "changed",
                data=json.dumps(current, ensure_ascii=False),
                score=None,
                p2=None,
                p1=None,
                office=None,
            )
        return
    if not a.eligible(current, time.time()) or not w.pick.verdict(current, d)[0]:
        with db:
            move(db, r["id"], "manual", "ineligible")
        return
    outcome = a.submit(w, state, current, d)
    if vid in state["attempts"]:
        with db:
            move(
                db,
                r["id"],
                "sent" if state.get("last_success") == vid else
                "needs_visibility" if outcome == "needs_visibility" else "attempted",
                "resume_hidden_for_employer" if outcome == "needs_visibility" else state.get("paused", ""),
            )


def search_tick(db, w):
    for src in SOURCES:
        if time.time() - get(db, "last" + src, 0) < 15:
            continue
        n, p, total = scan(db, src)
        w.log(
            "лента",
            src,
            "всего",
            total,
            "новых",
            n,
            "страниц свежих",
            p,
            "архив",
            get(db, "history" + src),
        )


def filter_tick(db, w):
    try:
        n = gate(db, w.core.dec_gate, w.DEC_S1,limit=500)
    finally:
        m = full_gate(db, w)
    if n or m:
        w.log("Decision", n, "по описаниям", m)
    return n + m


def run(w):
    import contextlib
    import threading

    import applications as a
    import candidate

    def worker(tag, work, period):
        with contextlib.closing(database()) as db:
            while a.live():
                start = time.time()
                wait = period
                try:
                    work(db, w)
                except (
                    OSError,
                    sqlite3.Error,
                    ValueError,
                    RuntimeError,
                    TypeError,
                    LookupError,
                    AttributeError,
                    subprocess.SubprocessError,
                ) as exc:
                    db.rollback()
                    # Логи не содержат URL, аргументов команд или данных соискателя.
                    w.log("ошибка этапа", tag, type(exc).__name__)
                    wait = max(120, period)
                    if isinstance(exc, candidate.SubscriptionUnavailable):
                        wait = 1800
                    if isinstance(exc, RuntimeError) and str(exc).startswith("site "):
                        wait = 900
                time.sleep(max(3, wait - (time.time() - start)))

    with contextlib.closing(database()) as db:
        seed(db)
        w.log("потоки BY и REMOTE, Gemini Decision 2, Pi ChatGPT Astra, без чатов")
        for task, period in [
            (search_tick, 75),
            (filter_tick, 12),
            (details, 45),
            (review, 25),
            (catalog_tick, 90),
        ]:
            threading.Thread(target=worker, args=(task.__name__, task, period), daemon=True).start()
        while a.live():
            state = a.read(a.STATE, {"attempts": {}})
            try:
                send_next(db, w, state)
            except (
                OSError,
                sqlite3.Error,
                ValueError,
                RuntimeError,
                TypeError,
                LookupError,
                AttributeError,
                subprocess.SubprocessError,
            ) as exc:
                db.rollback()
                w.log("ошибка этапа отправки", type(exc).__name__)
                time.sleep(120)
            time.sleep(15)


# Карточки старше общей выдачи просматриваем по штатному каталогу специализаций сайта.
# Счётчики категорий меняются, поэтому сверяем их с фактически полученными id.
def partitions(groups, key="professional_role", target=1300):
    from urllib.parse import urlencode

    entries = [
        (str(k), v["count"], v.get("title", "")) for k, v in groups.items() if v["count"] > 0
    ]
    entries.sort(
        key=lambda x: (
            not re.search(
                "аналитик|разработчик|тестиров|данных|интеллект|программист|инженер",
                x[2],
                re.IGNORECASE,
            ),
            -x[1],
        )
    )
    batch = []
    size = 0
    for value, n, _ in entries:
        if batch and (size + n > target or len(batch) >= 8):
            yield urlencode(batch)
            batch = []
            size = 0
        batch.append((key, value))
        size += n
    if batch:
        yield urlencode(batch)


def catalog(db, src, load=None):
    from urllib.parse import parse_qs

    import core

    instrument=load is None
    if load is None:
        load=public
    key = "catalog_" + src
    state = get(db, key, {})
    base = "search/vacancy?" + SOURCES[src] + "&" + ORDER
    if not state:
        top = load(base + "&page=0")
        roles = top["searchClusters"]["professional_role"]["groups"]
        state = {
            "queries": list(partitions(roles)),
            "page": 0,
            "done": 0,
            "received": 0,
            "nroles": sum(v["count"] > 0 for v in roles.values()),
            "partial": 0,
            "started": time.time(),
        }
    if not state["queries"]:
        return 0
    query = state["queries"][0]
    page = state["page"]
    timing={}
    path=base + "&" + query + "&page=" + str(page)
    data = load(path,feed_timing=timing) if instrument else load(path)
    result = data["vacancySearchResult"]
    criteria = result["criteria"]
    expected = parse_qs(query)
    if int(criteria["page"]) != page or any(
        set(map(str, criteria.get(k) or [])) != set(vals) for k, vals in expected.items()
    ):
        raise ValueError("unconfirmed catalog scope")
    rows = [core.norm(v) for v in result["vacancies"]]
    if instrument:
        rows=stamp_feed_rows(rows,timing,page)
    total = int(result["totalResults"])
    nxt = (result.get("paging") or {}).get("next") or {}
    more = nxt.get("page") == page + 1 and not nxt.get("disabled", False)
    state["received"] += len(rows)
    children = []
    if page == 0 and total > 2000:
        if len(expected["professional_role"]) > 1:
            children = ["professional_role=" + x for x in expected["professional_role"]]
        elif "experience" not in expected:
            xp = data["searchClusters"]["experience"]["groups"]
            children = [query + "&experience=" + x for x, v in xp.items() if v["count"] > 0]
        elif "industry" not in expected:
            sectors = data["searchClusters"]["industry"]["groups"]
            children = [query + "&" + x for x in partitions(sectors, "industry")]
            state["partial"] += 1  # у части компаний может не быть отрасли
    if children or not more:
        state["queries"] = children + state["queries"][1:]
        state["done"] += 1
        state["page"] = 0
        if not children and (page + 1) * 100 < total:
            state["partial"] += 1
    else:
        state["page"] += 1
    with db:
        n = ingest(db, rows, src, feed_kind="catalog")
        put(db, key, state)
    return n


def catalog_tick(db, w):
    for src in SOURCES:
        state = get(db, "catalog_" + src, {})
        if state and not state["queries"]:
            continue
        try:
            n = catalog(db, src)
        except Exception as exc:
            _mark_feed_error(exc,src,"catalog",state.get("page"))
            raise
        w.log("специальности", src, "новых", n)
        time.sleep(2)
