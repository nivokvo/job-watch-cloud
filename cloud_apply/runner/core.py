import re, json, html, subprocess, time, os, tempfile
import json
from pathlib import Path
from timing import publication_timestamp
CONF=json.loads(Path("private.json").read_text())
def norm(v):
    c = v.get("compensation") or {}
    sal = ""
    if "from" in c or "to" in c:
        sal = f"{c.get('from', '')}–{c.get('to', '')} {c.get('currencyCode', '')}".replace("BYR", "BYN")
    s = v.get("snippet") or {}
    flat = lambda key, el: sum([x.get(el, []) for x in (v.get(key) or []) if isinstance(x, dict)], [])
    return dict(id=v["vacancyId"], name=v["name"], company=(v.get("company") or {}).get("visibleName") or "", employer=str((v.get("company") or {}).get("id") or ""),
                area=v["area"]["name"], sal=sal, pub=v["publicationTime"]["$"][:16], publication_ts=publication_timestamp(v["publicationTime"]["$"]), resp=v.get("responsesCount"),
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
# Latest confirmed preferences override stale format-only wording; all jobs in
# the feeds still receive Decision 2 first. Missing tags are not a negative fact.
FORMAT_POLICY=" Уточнение кандидата: полная удалёнка или гибрид в Минске, если совместим с учёбой; частичная занятость, проектные задачи в рамках трудоустройства или работы в команде и стажировки подходят; разовый коммерческий заказ не подходит. Не считай отсутствие тега REMOTE или странное название отказом: оцени реальные обязанности, график и место из текста. Вне Минска обязательное присутствие — препятствие; неопределённые условия не означают запрет."
OFFICE_POLICY=" Считай высоким офисный риск только при явно обязательном присутствии вне Минска или графике/присутствии, несовместимом с учёбой. Гибрид в Минске с гибким режимом не блокер; отсутствие REMOTE не подтверждает офис."
# Latest verified applicant facts, already present in the tracked profile/proofs.
# Only this compact update travels in existing model requests; no additional calls.
EXPERIENCE_CONTEXT=(" Актуальное уточнение профиля (при расхождении с прежним текстом используй его): "
    "студент, занимается IT-разработкой с июня 2024 года; есть коммерческие заказы для трёх клиентов "
    "(служба контроля звонков, ML-модель, сайт). Подтверждены Python, JavaScript/TypeScript, SQL, API, "
    "Linux, тестирование, работа по ТЗ и архитектура. Общий опыт не доказывает непрерывный узкопрофильный "
    "стаж, senior-уровень, редкую технологию или квалификацию. Название middle/senior/lead и общие теги "
    "стажа сами по себе не блокер. Проверяй конкретные обязательные требования по тексту и подтверждённым "
    "фактам; недоказанный обязательный специализированный стаж, технология, степень или квалификация "
    "не считаются выполненными; укажи дословное требование и оставь на проверку. Опыт как плюс не обязателен. "
    "Это уточнение не отменяет график, Беларусь, безопасность, договорные условия и остальные жёсткие ограничения.")

def _gate_line(v, full):
    head = (f"«{v['name']}» | {v.get('company', '')} | {v.get('area', '')} | " +
            f"формат: {','.join(v.get('formats') or []) or 'не указан'} | зп: {v.get('sal') or 'не указана'} | опыт: {v.get('exp') or '?'} | ")
    if full:
        d = re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", v.get("desc") or ""))).strip()
        return head + "описание: " + d[:12000]
    snip = ((v.get("req") or "") + " " + (v.get("resp_text") or "")).strip() or (v.get("desc") or "")[:300]
    return head + snip[:300]


from concurrent.futures import ThreadPoolExecutor
import math

_cursor = 0
METRICS = {"parallel":0, "requests":0, "successes":0, "keys_used":0, "d2_repeat_strong_missing_b":0}
_successful = set()


class D2Observation(dict):
    # One Boolean per eligible retry. Attributes never enter JSON or the queue.
    missing_b = False

    def __init__(self, item, min_fit, office_limit):
        super().__init__(item)
        self.min_fit, self.office_limit = min_fit, office_limit


def summary(v):
    """Keep the original prefix, plus a bounded excerpt for late work conditions."""
    d=v.get('desc') or ''
    m=re.search(r'удал[её]н|дистанционн|из дома|remote|гибрид|офис|график',d[1500:],re.I)
    if not m: return d[:1500]
    start=max(1500,1500+m.start()-110)
    return d[:1500]+(' … ' if start>1500 else '')+d[start:start+360]

def constraints(v):
    # A missing keyword never rejects the job. Limit extra input to relevant excerpts.
    d=v.get('desc') or ''
    hits=list(re.finditer(r'занятост|полн\w* (?:рабоч|день)|график|недел|час(?:а|ов)?\b|продаж|звон|обзвон|смен[ыау]|совмещ|студент|неполн|частичн|гибк|подработ|[2456][ /хx-]+[123]',d,re.I))
    if not hits: return ''
    if len(d)<=900: return d
    spans=[]
    for m in hits:
        a,b=max(0,m.start()-110),m.end()+130
        if spans and a<=spans[-1][1]: spans[-1]=(spans[-1][0],b)
        else: spans.append((a,b))
    text=" … ".join(d[a:b] for a,b in spans)
    # Don't veto a role on a fragment if another scheduling option could be missing.
    return text if len(text)<=1200 else ''


def _decision_batch(vs, full, key):
    questions = {}
    for v in vs:
        line = _gate_line(v, full)
        questions[f"v{v['id']}"] = {"type":"noul", "instructions":(GATE_Q2 if full else GATE_Q1)+FORMAT_POLICY+line}
        if full:
            questions[f"b{v['id']}"] = {"type":"noul","instructions":
                "Составляют ли основную часть работы повторяемые операции над данными, файлами или документами с проверяемым результатом, которые кандидат сможет автоматизировать даже вне ИТ? "+line}
            questions[f"o{v['id']}"] = {"type":"noul","instructions":GATE_QO+OFFICE_POLICY+line}
            if CONF.get("GATE_BLOCK") and (excerpt := constraints(v)):
                questions[f"c{v['id']}"] = {"type":"noul","instructions":CONF["GATE_BLOCK"]+v["name"]+" | "+excerpt}
    body=json.dumps({"model":"gemini-decision-2","input":GATE_PROFILE+EXPERIENCE_CONTEXT,"questions":questions},ensure_ascii=False)
    try:
        answers=_request_decision(body,key)
    except OSError as exc:
        # Split oversized full-text batches only, never retry a quota denial.
        if not full or len(vs)<2 or str(exc) not in ("400","413"):
            raise
        mid=len(vs)//2
        return _decision_batch(vs[:mid],full,key) | _decision_batch(vs[mid:],full,key)
    scores={k:float(v["noul"]) for k,v in answers.items() if k in questions}
    for item in (vs if full else ()):
        if not isinstance(item, D2Observation):
            continue
        suffix = str(item["id"])
        if sum(str(v["id"]) == suffix for v in vs) != 1:
            continue  # Ambiguous question binding in this provider batch.
        a, o = "v"+suffix, "o"+suffix
        if "b"+suffix not in answers and all(k in scores and
                type(answers[k]["noul"]) in (int, float) and 0 <= scores[k] <= 1 for k in (a, o)):
            item.missing_b = scores[a] >= item.min_fit and scores[o] < item.office_limit
    out={}
    for k,val in scores.items():
        if not k.startswith("v"):
            continue
        suffix=k[1:]
        if not full:
            out[int(suffix)]=val
        elif "b"+suffix in scores:
            row={"fit":max(val,scores["b"+suffix]),"office":scores.get("o"+suffix)}
            conflict=scores.get("c"+suffix)
            if conflict is not None and 0<=conflict<=1:
                row["block"]=conflict
            out[int(suffix)]=row
    return out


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
    cap=8 if full else 100
    if full and sum(len(v.get("desc") or "") for v in vs)>30000:
        cap=4
    out={}
    for offset in range(0,len(vs),cap*len(keys)):
        wave=vs[offset:offset+cap*len(keys)]
        width=min(len(keys),math.ceil(len(wave)/(cap if full else 20)))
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
    return _google(body,key,"decisions").get("answers") or {}


def _google(body,key,endpoint,limit=None):
    limit=limit or (18 if endpoint.startswith("models/") else 22)
    with tempfile.NamedTemporaryFile(mode="w",encoding="utf-8") as header:
        header.write(f"x-goog-api-key: {key}\n")
        header.flush()
        result=subprocess.run(["curl","-fsS","-m",str(limit),"-X","POST",
            "https://generativelanguage.googleapis.com/v1beta/"+endpoint,
            "-H","@"+header.name,"-H","content-type: application/json","--data-binary","@-"],
            input=body,capture_output=True,text=True,encoding="utf-8",timeout=limit+10)
    if getattr(result,"returncode",0):
        # Count only a sanitized error category, never response bodies or headers.
        code=re.search(r"\b[45]\d{2}\b",result.stderr or "")
        category="timeout" if result.returncode==28 else (code[0] if code else "network")
        prefix="text" if endpoint.startswith("models/") else "decision"
        k=prefix+"_"+category
        TEXT_STATS[k]=TEXT_STATS.get(k,0)+1
        raise OSError(category)
    return json.loads(result.stdout)

# Retain jobwatch.prescore's five-point threshold and eight-item batches.
PRE_MIN=5

# The text stage uses the same eight-item briefs and distinct keys as the decision gate.
TEXT_MODEL = "gemini-3.5-flash-lite"
TEXT_STATS = dict(requests=0,successes=0,parallel=0,keys_used=0,rescued=0,errors=0)
_text_keys = set()
_text_cursor=0
_BLOCKS=("none","office","schedule","sales","senior","region","contract")
_TEXT_SCHEMA={
    "type":"array","items":{"type":"object","properties":{
        "i":{"type":"integer"},"a":{"type":"integer"},"b":{"type":"integer"},
        "auto":{"type":"integer"},"block":{"type":"string","enum":list(_BLOCKS)},
        "evidence":{"type":"string"}},
        "required":["i","a","b","auto","block","evidence"]}
}


def _text_batch(vs,key,*,recheck=False,final=False):
    schema=_TEXT_SCHEMA
    middle=CONF.get("SOL_MIDDLE") if os.environ.get("JOB_SOL")=="1" else None
    prompt=(middle or CONF["MIDDLE_PROMPT"])+FORMAT_POLICY+EXPERIENCE_CONTEXT
    if final:
        from shortlist import RULES, AUDIT
        schema=json.loads(json.dumps(schema))
        schema["items"]["properties"]["action"]={"type":"string","enum":["final","manual","skip"]}
        schema["items"]["required"].append("action")
        for key_name in ("skills_ok","time_ok","access_ok","process"):
            schema["items"]["properties"][key_name]={"type":"boolean"}
            schema["items"]["required"].append(key_name)
        prompt+=RULES+AUDIT
    elif recheck:
        prompt+=CONF["REVIEW_PROMPT"]
    fields=("name","exp","hours","formats","area","sal","req","resp_text","desc")
    data=[dict(i=i,**{k:v.get(k) for k in fields}) for i,v in enumerate(vs)]
    paired=os.environ.get("JOB_SOL")=="1" and not final and not recheck
    if paired:
        for record,v in zip(data,vs):
            record["desc"]=summary(v)
            record["company"]=v.get("company","")
    generation={"responseMimeType":"application/json","responseJsonSchema":schema,"temperature":0.1}
    if not paired:
        generation["thinkingConfig"]={"thinkingLevel":"minimal"}
    body=json.dumps({
        "systemInstruction":{"parts":[{"text":prompt}]},
        "contents":[{"role":"user","parts":[{"text":json.dumps(data,ensure_ascii=False)}]}],
        "generationConfig":generation},ensure_ascii=False)
    if paired:
        urgent=any(v.get("_priority_until",0)>time.time() for v in vs)
        models=("gemini-3.5-flash","gemini-3.8-flash","gemini-3.1-flash-lite")
        for model in models:
            limit=20 if urgent and model!=models[-1] else 70
            try:
                response=_google(body,key,"models/"+model+":generateContent",limit)
                break
            except OSError as exc:
                if model==models[-1] or str(exc) not in ("400","404","500","502","503","504","timeout","network"):
                    raise
                TEXT_STATS["alternate"]=TEXT_STATS.get("alternate",0)+1
    else:
        model="gemini-3.1-flash-lite" if recheck else TEXT_MODEL
        try:
            response=_google(body,key,"models/"+model+":generateContent")
        except OSError as exc:
            if recheck or str(exc) not in ("500","502","503","504","timeout"):
                raise
            TEXT_STATS["alternate"]=TEXT_STATS.get("alternate",0)+1
            response=_google(body,key,"models/gemini-3.1-flash-lite:generateContent")
    if len(response.get("candidates",[]))!=1:
        return {}
    result=response["candidates"][0]
    if result.get("finishReason")!="STOP":
        return {}
    rows=json.loads("".join(p.get("text","") for p in result["content"]["parts"] if not p.get("thought")))
    if not isinstance(rows,list):
        return {}
    out={}
    for r in rows:
        if not isinstance(r,dict) or type(r.get("i")) is not int or not 0<=r["i"]<len(vs):
            continue
        vid=vs[r["i"]]["id"]
        if vid in out:
            out[vid]=None
            continue
        if not all(type(r.get(k)) is int and 0<=r[k]<=limit for k,limit in (("a",10),("b",10),("auto",100))):
            continue
        if r.get("block") not in _BLOCKS or not isinstance(r.get("evidence"),str):
            continue
        if final and any(type(r.get(k)) is not bool for k in ("skills_ok","time_ok","access_ok","process")):
            continue
        if final and r.get("action") not in ("final","skip","manual"):
            continue
        out[vid]=r
    return {k:v for k,v in out.items() if v is not None}


def _screen(v,r):
    # A and B are alternatives. A genuine hard conflict needs a quote from this posting.
    quote=" ".join(r["evidence"].casefold().split())
    body=" ".join((v.get("desc") or "").casefold().split())
    grounded=10<=len(quote)<=160 and quote in body
    strong=r["a"]>=PRE_MIN or (r["auto"]>=75 and r["b"]>=PRE_MIN)
    if r["block"]!="none":
        if grounded and r["block"]=="contract":
            return "blocked"
        if not grounded or strong or v.get("_gate_fit",0)>=0.5:
            return "review"
        return "blocked"
    if strong:
        if grounded and (r["a"]>=9 or (r["auto"]>=85 and r["b"]>=8)):
            return "pass"
        if v.get("_gate_fit",0)<0.2 or not grounded:
            return "review"
        return "pass"
    if not grounded or r["a"]>=3 or r["auto"]>=65 or v.get("_gate_fit",0)>=0.3:
        return "review"
    return "weak"


def prescore(store,vs):
    global _text_cursor
    if not vs:
        return {}
    keys=list(dict.fromkeys(CONF["keys"].values()))[:5]
    if not keys or len(vs)>len(keys)*8:
        raise ValueError("invalid batch")
    # Keep one small request for a trickle, and up to five concurrent ones on bursts.
    width=min(len(keys),math.ceil(len(vs)/8))
    TEXT_STATS["parallel"]=max(TEXT_STATS["parallel"],width)
    out={}
    second=[]
    with ThreadPoolExecutor(max_workers=width) as pool:
        jobs=[]
        for i in range(width):
            slot=(_text_cursor+i)%len(keys)
            batch=vs[i*8:(i+1)*8]
            jobs.append((slot,batch,pool.submit(_text_batch,batch,keys[slot])))
        _text_cursor=(_text_cursor+width)%len(keys)
        TEXT_STATS["requests"]+=width
        for slot,batch,job in jobs:
            try:
                pre=job.result()
            except (ValueError,TypeError,KeyError,AttributeError,OSError,subprocess.SubprocessError):
                pre={}
            if pre:
                _text_keys.add(slot)
                TEXT_STATS.update(keys_used=len(_text_keys),successes=TEXT_STATS["successes"]+1)
            TEXT_STATS["errors"]+=len(batch)-len(pre)
            for v in batch:
                vid=v["id"]
                if vid not in pre:
                    continue
                r=pre[vid]
                verdict=_screen(v,r)
                v["_gemini"]={k:r[k] for k in ("a","b","auto","block")}
                v["_gemini"]["result"]=verdict
                if verdict=="review":
                    second.append((slot,v))
                else:
                    out[vid]=verdict=="pass"
    if second:
        # Keep each disputed brief on its own key. One second read per batch
        # rather than a separate Decision request per vacancy.
        batches={slot:[v for i,v in second if i==slot] for slot,_ in second}
        with ThreadPoolExecutor(max_workers=5) as pool:
            jobs=[(batch,pool.submit(_text_batch,batch,keys[slot],recheck=True))
                  for slot,batch in batches.items()]
            TEXT_STATS["reviews"]=TEXT_STATS.get("reviews",0)+len(jobs)
            for batch,job in jobs:
                try:
                    checks=job.result()
                except (ValueError,TypeError,KeyError,AttributeError,OSError,subprocess.SubprocessError):
                    checks={}
                for v in batch:
                    vid=v["id"]
                    r=checks.get(vid)
                    if r is None:
                        TEXT_STATS["review_missing"]=TEXT_STATS.get("review_missing",0)+1
                        continue
                    first=v["_gemini"]
                    quote=" ".join(r["evidence"].casefold().split())
                    grounded=10<=len(quote)<=160 and quote in " ".join((v.get("desc") or "").casefold().split())
                    if r["block"]!="none" and not grounded and first["block"]=="none":
                        choice=first["a"]>=6 or first["b"]>=6 and first["auto"]>=75
                    else:
                        choice=r["block"]=="none" and (r["a"]>=6 or r["b"]>=5 and r["auto"]>=75
                            or (v.get("_gate_fit",0)>=0.5 and max(r["a"],r["b"])>=4))
                    out[vid]=choice
                    first["review"]=[r["a"],r["b"],r["auto"],r["block"]]
                    first["result"]="rescued" if choice else "checked_no"
                    TEXT_STATS["rescued"]+=int(choice)
    return out


def finalists(vs):
    """Decide on descriptions, never fill a daily quota with weak roles."""
    import shortlist
    global _text_cursor
    keys=list(dict.fromkeys(CONF["keys"].values()))[:5]
    if not keys or len(vs)>8*len(keys):
        raise ValueError("invalid batch")
    out={}
    pending=vs
    for second in (False,True):
        if not pending:
            break
        batches=[pending[i:i+8] for i in range(0,len(pending),8)]
        pending=[]
        with ThreadPoolExecutor(max_workers=len(keys)) as pool:
            jobs=[(batch,pool.submit(_text_batch,batch,keys[(_text_cursor+i)%len(keys)],
                                    recheck=second,final=True)) for i,batch in enumerate(batches)]
            _text_cursor=(_text_cursor+len(batches))%len(keys)
            for batch,job in jobs:
                try:
                    checks=job.result()
                except (ValueError,TypeError,KeyError,AttributeError,OSError,subprocess.SubprocessError):
                    continue
                for v in batch:
                    r=checks.get(v["id"])
                    if r is None:
                        continue
                    stage=shortlist.route(v,r,second)
                    v["_check2" if second else "_check1"]={k:x for k,x in r.items() if k not in ("evidence","i")}
                    if stage=="uncertain":
                        pending.append(v)
                    else:
                        out[v["id"]]=stage
    return out
