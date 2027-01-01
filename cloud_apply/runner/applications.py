"""Локальный цикл для первичных откликов. Чат, рассылка, старые очереди и облако не запускаются."""

import datetime as dt
import fcntl
import json
import os
import random
import time
from pathlib import Path

import candidate

ROOT = Path.cwd()
LIVE = ROOT / "applications.on"
STATE = ROOT / "applications.json"
QUEUE = ROOT / "applications_pending.json"
INTERVAL = 600


def read(path, default):
    return json.loads(path.read_text()) if path.exists() else default


def save(path, data):
    tmp = path.with_suffix(".tmp.json")
    tmp.write_text(json.dumps(data, ensure_ascii=False))
    os.replace(tmp, path)


def live():
    return LIVE.is_file() and LIVE.read_text().strip() == "applications-only"


def eligible(v, now):
    if (
        v.get("test")
        or v.get("audit")
        or v.get("antifraud")
        or not v.get("company")
        or not str(v["id"]).isdecimal()
        or not 80 <= len(v.get("desc") or "") < 12000
    ):
        return False
    try:
        posted = dt.datetime.fromisoformat(v["pub"]).timestamp()
    except (ValueError, KeyError, TypeError):
        return False
    verified = v.get("verified_active", 0)
    return (
        -3600 <= now - posted
        and (now - posted < 72 * 3600 or 0 <= now - verified < 86400)
        and 0 <= now - v["found_at"] < 86400
    )


def key(v):
    return [candidate.norm(v[k]) for k in ("company", "name")]


def prior(w):
    rows = [json.loads(line) for line in Path(w.APPLIED).read_text().split("\n") if line.strip()]
    topics = read(Path(w.NEGOTIATIONS), {}).values()
    ids = {str(r["id"]) for r in rows} | {str(t.get("vacancy")) for t in topics}
    names = [key(v) for v in list(topics) + rows if v.get("company") and v.get("name")]
    return ids, names, {r.get("letter") for r in rows if r.get("letter")}


def prepare(w, queue, state, now):
    ids, names, letters = prior(w)
    excluded = w.rejected()
    batch = []
    for v in queue:
        if (
            eligible(v, now)
            and str(v["id"]) not in ids
            and key(v) not in names
            and str(v["id"]) not in state["attempts"]
            and v["company"] not in excluded
            and not w.pick.bans_ai(v["desc"])
        ):
            batch.append(v)
            ids.add(str(v["id"]))
            names.append(key(v))
    batch.sort(key=lambda v: (not w.is_by(v), -v["found_at"]))
    group = batch[:5]
    scores = candidate.evaluate(group)
    chosen = None
    hold = []
    for v, d in sorted(zip(group, scores), key=lambda pair: -pair[1]["score"]):
        w.log(candidate.ROUTE, v["id"], d["score"], d["reason"])
        if (
            d["reason"] != "draft"
            or d["letter"] in letters
            or not w.pick.verdict(v, d)[0]
            or not candidate.valid_letter(d["letter"], v)
            or d["resume"] not in candidate.RESUMES
        ):
            continue
        if chosen is None:
            chosen = (v, d)
        else:
            hold.append(v)
    return chosen, hold + batch[5:]


def notice(w, state, reason, body):
    now = time.time()
    if now - state.get("alerts", {}).get(reason, 0) < (
        86400 if reason.startswith("sent-") else 43200
    ):
        return
    if w.core.tg(body, quiet=True):
        state.setdefault("alerts", {})[reason] = now
        save(STATE, state)


from timing import is_new


def next_allowed(w, state, v=None):
    if is_new(v,time.time()):
        return state.get("next_fresh",0)
    last = max(state["attempts"].values(), default=0)
    if not last:
        return 0
    if state.get("gap_from") != last:
        state["gap_from"] = last
        state["next_apply"] = last + random.uniform(w.GAP_MIN, w.GAP_MAX)
        save(STATE, state)
    return state["next_apply"]


def submit(w, state, v, d):
    vid = str(v["id"])
    if (
        not live()
        or state.get("paused")
        or d.get("reason") != "draft"
        or d.get("model") != candidate.ROUTE
        or vid in state["attempts"]
        or not eligible(v, time.time())
        or time.time() < next_allowed(w, state, v)
        or not candidate.valid_letter(d["letter"], v)
        or d["resume"] not in candidate.RESUMES
    ):
        return
    ids, names, letters = prior(w)
    if vid in ids or key(v) in names or d["letter"] in letters:
        return
    if os.getenv("JOB_SOL")=="1" and not w.coordination(v,"claim")["granted"]:
        return
    path = ROOT / f"letter-{vid}.txt"
    path.write_text(d["letter"])
    # Записываем попытку до внешнего действия. Не повторяем отправку при неопределённом исходе.
    started = time.time()
    urgent = is_new(v,started)
    state["attempts"][vid] = started
    if urgent:
        state["next_fresh"] = started + 120
    state["paused"] = "unconfirmed"
    next_allowed(w, state)
    result = w.run_apply(v, d, str(path))
    ok = (
        result.get("ok") is True
        and result.get("letter_sent") is True
        and str(result.get("label", "")).endswith("with-letter")
    )
    reason = str(result.get("reason") or "") if not ok else ""
    if reason not in (
        "http_403",
        "already",
        "archived",
        "no_button",
        "questions",
        "resume_not_found",
        "no_letter_field",
        "captcha",
        "not_logged_in",
        "resume_hidden_for_employer",
        "busy",
        "policy",
        "letter_not_filled",
    ):
        reason = "" if ok else "unconfirmed"
    # An untrusted reason string alone is not proof of no submit. Only the
    # browser's exact pre-submit marker, matching this reservation, is eligible.
    visibility_hold = (
        reason == "resume_hidden_for_employer"
        and result.get("ok") is False
        and result.get("pre_submit") == {"proof": "hidden_warning_no_write_v1",
                                          "vacancy": vid, "resume": d["resume"]}
        and str(v.get("employer", "")).isdecimal()
    )
    now = dt.datetime.now()
    # Keep the interval from the browser result, including across restarts.
    if urgent:
        state["next_fresh"] = now.timestamp()+120
    state["next_apply"] += max(0,now.timestamp()-started)
    row = {
        "track":d.get("track"),
        "auto_pct":d.get("auto_pct"),
        "fresh":urgent,
        "queue_seconds":round(started-v.get("_timing",{}).get("ingest",v.get("_discovered"))) if type(v.get("_timing",{}).get("ingest",v.get("_discovered"))) in (int,float) else None,
        "stage_timing":{k:t for k,t in (v.get("_timing",{}) | {"attempt":started,"result":now.timestamp()}).items()
                        if k in ("published","ingest","brief","details","full","text","shortlist","dot_pending","dot_ready","attempt","result") and type(t) in (float,int)},
        "id": v["id"],
        "name": v["name"],
        "company": v["company"],
        "day": now.date().isoformat(),
        "at": now.isoformat(timespec="seconds"),
        "resume": d["resume"],
        "letter": d["letter"],
        "score": d["score"],
        "by": candidate.ROUTE,
        "generator": d.get("generator"),
        "ok": ok,
        "reason": reason,
        "label": result.get("label", ""),
        "letter_sent": ok,
    }
    if visibility_hold:
        row["visibility_hold"] = {"vacancy": vid, "employer": str(v["employer"]),
                                  "reason": "needs_visibility"}
        # Never release the reservation, even when no-submit is attested.
        # A future human-approved, freshly verified recovery is a separate task.
        state.setdefault("visibility_holds", {})[vid] = row["visibility_hold"]
    with open(w.APPLIED, "a") as out:
        out.write(json.dumps(row, ensure_ascii=False) + "\n")
    w.log("автоотклик", vid, {k: row[k] for k in ("ok", "reason", "label", "letter_sent")})
    state["paused"] = (
        reason
        if not visibility_hold and reason
        in (
            "http_403",
            "captcha",
            "not_logged_in",
            "unconfirmed",
            "policy",
            "letter_not_filled",
            "resume_not_found",
            "resume_hidden_for_employer",
        )
        else ""
    )
    if ok:
        state["last_success"] = vid
        state["sent"] = state.get("sent", 0) + 1
    save(STATE, state)
    if state["paused"]:
        notice(
            w, state, "pause",
            "На rabota.by появилась капча. Отправка приостановлена, очередь сохранена."
            if state["paused"]=="captcha" else "Автоотклики на паузе. Нужна проверка входа или результата отправки."
        )
    elif ok:
        notice(
            w,
            state,
            "sent-" + str(now.date()),
            "Первый подтверждённый отклик за сегодня · " + w.vac_line(v),
        )
    return "needs_visibility" if visibility_hold else None


def tick(w, state):
    now = time.time()
    if state.get("paused") or not live() or not w.AUTO_APPLY:
        return
    recent = [at for at in state["attempts"].values() if now - at < 86400]
    if len(recent) >= w.APPLY_PER_DAY or (recent and now - max(recent) < w.GAP_MIN):
        return
    if now - state.get("collected", 0) >= INTERVAL:
        fresh, count = w.collect()
        state["collected"] = time.time()
        save(STATE, state)
        w.log("поиск", fresh, "новых, в очередь", count)
    queue = read(QUEUE, [])
    if not queue:
        return
    choice, left = prepare(w, queue, state, time.time())
    if choice:
        submit(w, state, *choice)
    save(QUEUE, left)


def service(w):
    os.umask(0o077)
    w.PENDING = str(QUEUE)
    with open(ROOT / "applications.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        w.log("режим первичных откликов, без чатов", "активен" if live() else "выключен")
        if live():
            import vacancy_flow

            vacancy_flow.run(w)
