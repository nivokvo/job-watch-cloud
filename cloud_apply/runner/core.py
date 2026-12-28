import re, json, html, subprocess, time, os, tempfile
import json
from pathlib import Path
CONF=json.loads(Path("private.json").read_text())
def norm(v):
    c = v.get("compensation") or {}
    sal = ""
    if "from" in c or "to" in c:
        sal = f"{c.get('from', '')}–{c.get('to', '')} {c.get('currencyCode', '')}".replace("BYR", "BYN")
    s = v.get("snippet") or {}
    flat = lambda key, el: sum([x.get(el, []) for x in (v.get(key) or []) if isinstance(x, dict)], [])
    return dict(id=v["vacancyId"], name=v["name"], company=(v.get("company") or {}).get("visibleName") or "", employer=str((v.get("company") or {}).get("id") or ""),
                area=v["area"]["name"], sal=sal, pub=v["publicationTime"]["$"][:16], resp=v.get("responsesCount"),
                exp=v.get("workExperience"), hours=flat("workingHours", "workingHoursElement"),
                formats=flat("workFormats", "workFormatsElement"),
                letter=v.get("@responseLetterRequired"), test=v.get("userTestPresent"),
                antifraud="HH_ANTIFRAUD" in json.dumps(v.get("vacancyProperties") or {}),
                contract=[CONTRACT.get(x, x) for c in (v.get("civilLawContracts") or []) if isinstance(c, dict)
                          for x in c.get("civilLawContractsElement", [])],
                req=html.unescape(re.sub("<[^>]+>", "", s.get("req") or "")),
                resp_text=html.unescape(re.sub("<[^>]+>", "", s.get("resp") or "")),
                url=f"https://rabota.by/vacancy/{v['vacancyId']}")


CONTRACT = {"SELF_EMPLOYED": "самозанятый", "INDIVIDUAL_ENTREPRENEUR": "ИП", "INDIVIDUAL_PERSON": "ГПХ с физлицом"}
EXP = {"noExperience": "без опыта", "between1And3": "1–3 года", "between3And6": "3–6 лет", "moreThan6": "6+ лет"}
DISABLED = r"инвалидност|ограниченными возможностями"
GATE_PROFILE=CONF["GATE_PROFILE"]
GATE_Q1=CONF["GATE_Q1"]
GATE_Q2=CONF["GATE_Q2"]
GATE_QO=CONF["GATE_QO"]
DEC_KEYS="gemini.env"
def _gate_line(v, full):
    head = (f"«{v['name']}» | {v.get('company', '')} | " + ("" if full else f"{v.get('area', '')} | ") +
            f"формат: {','.join(v.get('formats') or []) or 'не указан'} | зп: {v.get('sal') or 'не указана'} | опыт: {v.get('exp') or '?'} | ")
    if full:
        d = re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", v.get("desc") or ""))).strip()
        return head + "описание: " + d[:2500]
    snip = ((v.get("req") or "") + " " + (v.get("resp_text") or "")).strip() or (v.get("desc") or "")[:300]
    return head + snip[:300]


from concurrent.futures import ThreadPoolExecutor
import math

_cursor = 0
METRICS = {"parallel":0, "requests":0, "successes":0, "keys_used":0}
_successful = set()


def _decision_batch(vs, full, key):
    questions = {}
    for v in vs:
        line = _gate_line(v, full)
        questions[f"v{v['id']}"] = {"type":"noul", "instructions":(GATE_Q2 if full else GATE_Q1)+line}
        if full:
            questions[f"o{v['id']}"] = {"type":"noul","instructions":GATE_QO+line}
    body=json.dumps({"model":"gemini-decision-2","input":GATE_PROFILE,"questions":questions},ensure_ascii=False)
    answers=_request_decision(body,key)
    scores={k:float(v["noul"]) for k,v in answers.items() if k in questions}
    return {int(k[1:]): ({"fit":val,"office":scores.get("o"+k[1:])} if full else val)
            for k,val in scores.items() if k.startswith("v")}


def dec_gate(vs, full=False):
    """Split bursts across independent keys. No repeated requests for a failed batch."""
    global _cursor
    if not vs:
        return {}
    with open(DEC_KEYS) as source:
        env=dict(line.strip().split("=",1) for line in source if "=" in line and not line.startswith("#"))
    keys=list(dict.fromkeys(env[k].strip() for k in sorted(env) if re.fullmatch(r"GEMINI_API_KEY(_\d+)?",k) and env[k].strip()))[:5]
    if not keys:
        raise RuntimeError("no screening credentials")
    cap=20 if full else 100
    out={}
    for offset in range(0,len(vs),cap*len(keys)):
        wave=vs[offset:offset+cap*len(keys)]
        width=min(len(keys),math.ceil(len(wave)/(8 if full else 20)))
        METRICS["parallel"]=max(METRICS["parallel"],width)
        with ThreadPoolExecutor(max_workers=width) as pool:
            jobs=[]
            for n in range(width):
                slot=(_cursor+n)%len(keys)
                jobs.append((slot,pool.submit(_decision_batch,wave[n::width],full,keys[slot])))
            _cursor=(_cursor+width)%len(keys)
            METRICS["requests"]+=width
            for slot,future in jobs:
                try:
                    scores=future.result()
                except (ValueError,TypeError,KeyError,OSError,subprocess.SubprocessError):
                    continue
                if scores:
                    out.update(scores)
                    _successful.add(slot)
                    METRICS["successes"]+=1
                    METRICS["keys_used"]=len(_successful)
    if not out:
        raise RuntimeError("no screening response")
    return out


def tg(text, quiet=True):
    import urllib.request
    token=CONF["tg"]["TOKEN"]
    try:
        req=urllib.request.Request("https://api.telegram.org/bot"+token+"/sendMessage",
            data=json.dumps(dict(chat_id=CONF["tg"]["CHAT_ID"],text=text,disable_notification=quiet)).encode(),
            headers={"Content-Type":"application/json"})
        with urllib.request.urlopen(req,timeout=12) as result:
            return bool(json.loads(result.read()).get("ok"))
    except OSError:
        return False


def _request_decision(body,key):
    with tempfile.NamedTemporaryFile(mode="w",encoding="utf-8") as header:
        header.write(f"x-goog-api-key: {key}\n")
        header.flush()
        result=subprocess.run(["curl","-fsS","-m","35","-X","POST",
            "https://generativelanguage.googleapis.com/v1beta/decisions",
            "-H","@"+header.name,"-H","content-type: application/json","--data-binary","@-"],
            input=body,capture_output=True,text=True,encoding="utf-8",timeout=42)
    return json.loads(result.stdout).get("answers") or {}

# jobwatch.prescore and core.dec_one: preserve the old 8-item screen,
# 5-point cutoff and independent second opinion on borderline roles.
PRE_MIN=5
DEC_RESCUE=1.2


def dec_one(v):
    import run as legacy
    keys=list(CONF["keys"].values())
    text=CONF["DEC_PROFILE"]+"\n"+legacy.brief(v)
    body=json.dumps(dict(model="gemini-decision-2",input=text,questions=CONF["DEC_Q"]),ensure_ascii=False)
    res=_request_decision(body,keys[int(v["id"])%len(keys)])
    a={k:float(x["score"] if x.get("type")=="score" else x["noul"]) for k,x in res.items()}
    if not set(CONF["DEC_Q"]).issubset(a):
        return None
    blocked=any(a[k]>=0.8 for k in CONF["DEC_BLOCK"])
    return a["fit"]>=DEC_RESCUE and not blocked


def prescore(store,vs):
    keep=("id","name","company","sal","exp","hours","req","resp_text","desc","formats","area")
    payload=[{k:v.get(k) for k in keep} for v in vs]
    for v in payload:
        v["desc"]=(v.get("desc") or "")[:1500]
    try:
        raw=json.loads(store.request("score",json.dumps(payload,ensure_ascii=False).encode(),"POST"))
        pre={int(k):x for k,x in raw.items() if isinstance(x,dict) and type(x.get("score")) in (float,int)}
    except (ValueError,OSError,AttributeError,TypeError):
        pre={}
    out={}
    second=[]
    for v in vs:
        result=pre.get(v["id"])
        if result is None:
            second.append(v)
        elif result["score"]>=PRE_MIN:
            out[v["id"]]=True
        elif result["score"]>=3 and "блокер" not in str(result.get("why","")).lower():
            second.append(v)
        else:
            out[v["id"]]=False
    if second:
        with ThreadPoolExecutor(max_workers=5) as pool:
            jobs=[(v["id"],pool.submit(dec_one,v)) for v in second]
            for vid,job in jobs:
                try:
                    out[vid]=job.result()
                except (ValueError,TypeError,KeyError,OSError,subprocess.SubprocessError):
                    pass
    return out
