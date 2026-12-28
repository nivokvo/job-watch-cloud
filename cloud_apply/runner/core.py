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


def dec_gate(vs, full=False):
    """По названию и сниппету: {id: вероятность «подходит»}. По описанию (full=True): {id: {"fit": .., "office": ..}},
    office = вероятность «удалённо нельзя». Все ключи упали = исключение."""
    env = dict(l.split("=", 1) for l in open(DEC_KEYS).read().splitlines() if "=" in l and not l.startswith("#"))
    keys = [env[k].strip().strip("\"'") for k in sorted(env, key=lambda k: (len(k), k)) if re.fullmatch(r"GEMINI_API_KEY(_\d+)?", k) and env[k].strip()]
    out, step = {}, 20 if full else 100
    for i in range(0, len(vs), step):
        qs = {f"v{v['id']}": {"type": "noul", "instructions": (GATE_Q2 if full else GATE_Q1) + _gate_line(v, full)} for v in vs[i:i + step]}
        if full:
            qs.update({f"o{v['id']}": {"type": "noul", "instructions": GATE_QO + _gate_line(v, full)} for v in vs[i:i + step]})
        body = json.dumps({"model": "gemini-decision-2", "input": GATE_PROFILE, "questions": qs},ensure_ascii=False)
        err = ""
        for n in range(len(keys) * 2):
            key = keys[(_gate_key[0] + n) % len(keys)]
            # Large batches exceed the Linux per-argument size. Both credentials
            # and payload stay out of process arguments.
            with tempfile.NamedTemporaryFile(mode="w",encoding="utf-8") as header:
                header.write(f"x-goog-api-key: {key}\n")
                header.flush()
                r = subprocess.run(["curl", "-sS", "-m", "120", "-X", "POST",
                                    "https://generativelanguage.googleapis.com/v1beta/decisions",
                                    "-H", "@"+header.name, "-H", "content-type: application/json",
                                    "--data-binary", "@-"], input=body, capture_output=True,
                                   text=True, encoding="utf-8", timeout=150)
            try:
                res = json.loads(r.stdout or "{}")
            except ValueError:
                res = {}
            if res.get("answers"):
                _gate_key[0] = (_gate_key[0] + n + 1) % len(keys)
                a = {k: float(x["noul"]) for k, x in res["answers"].items()}
                out.update({int(k[1:]): ({"fit": x, "office": a.get("o" + k[1:])} if full else x) for k, x in a.items() if k[0] == "v"})
                break
            err = "no valid answers"
            time.sleep(2 if n < len(keys) - 1 else 20)
        else:
            raise RuntimeError("decision: " + err)
    return out


_gate_key = [0]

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
