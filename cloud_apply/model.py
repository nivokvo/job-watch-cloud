# -*- coding: utf-8 -*-
"""Шанс, что после отклика позовут (собес, тестовое или живая переписка), по истории откликов Глеба.
Логистическая регрессия на чистом Python: признаки из полей вакансии, без LLM. Учится на маке (там исходы),
веса кладёт в ~/job-hunt/cloud/model.json (только числа), облако читает тот же файл.
  python3 model.py train  — обучить, сохранить веса и показать экзамены (без аргумента только показать текущие):
    auc       главный: прогноз записан при отклике, итог пришёл позже (нужно 20 таких откликов)
    auc_cv    перекрёстная проверка на истории; auc_prior — одни стартовые веса; auc_opus — оценка Opus"""
import json, math, os, re, sys, time, html, subprocess
from datetime import date

HERE = os.path.dirname(os.path.abspath(__file__))
WEIGHTS = os.path.expanduser("~/job-hunt/cloud/model.json")  # мак и облако: корень облачного репо
if not os.path.isdir(os.path.dirname(WEIGHTS)):
    WEIGHTS = os.path.join(os.path.dirname(HERE), "model.json")
BY_RE = r"Минск|Беларус|Брест|Гомель|Гродно|Витебск|Могил|Бобруйск|Барановичи|Борисов|Пинск|Орша|Мозырь|Солигорск|Лида|Молодечно|Полоцк|Жодино|Слуцк|Речица"
ROLES = {"dev": r"engineer|developer|разработчик|программист|fullstack|backend|frontend|\bqa\b|devops|инженер",
         "content": r"контент|копирайт|рерайт|редактор|seo|писател|youtube|ютуб",
         "data": r"данн|оператор|ввод|модерат|верифик|разметк|асессор|каталог",
         "market": r"маркетплейс|wildberries|ozon|озон|авито|e-commerce",
         "analyst": r"аналитик|analyst"}
RULE = r"мониторинг|сверк|проверк|аудит|контрол|отч[её]т"
JUNIOR = r"стаж[её]р|junior|джун|начинающ|ученик|без опыта|intern|студент"
RATE = ((r"BYN|BYR|Br|бел", 1), (r"USD|\$", 3.2), (r"EUR|€", 3.5), (r"RUR|RUB|₽|руб", 1 / 29), (r"KZT|₸", 0.0065))  # в BYN; без валюты BYN


def pay_byn(sal):
    """Нижняя граница зарплаты в BYN: «от 1 500 Br», «2 500–3 000 руб.», «1000 $». 29.11: re.match не видел «от», \xa0 рвал число, ₽ шёл как BYN."""
    s = re.sub(r"\s+", "", sal or "")  # \s в str ловит и неразрывный, и узкий пробел
    m = re.search(r"\d+", s)
    return float(m.group()) * next((r for p, r in RATE if re.search(p, s, re.I)), 1) if m else 0
# Стартовые веса заданы руками 11.11 (вклад в логит шанса): студент без стажа, рынок hh. На ~50 исходах обучение
# с нуля ничего не находит, поэтому модель стартует отсюда и отходит от этих чисел, только когда данные настаивают.
PRIOR_BIAS = -1.4  # шанс около 20% у «средней» вакансии
# 29.11: контент и маркетплейсы это НЕ ЕГО СФЕРЫ (cloud/rubric.md), стартовый вклад отрицательный, как у role_dev.
# Веса в model.json выучены на исходах, где контент отвечал: их переучит model.py train, руками в model.json выставлены
# те же отрицательные значения, чтобы старая выучка не тянула мусор вверх.
PRIOR = {"exp_1_3": -0.4, "exp_3plus": -1.5, "junior": 0.6, "role_dev": -0.8, "role_data": 0.4, "role_content": -0.8,
         "role_market": -0.6, "role_analyst": 0.0, "rule": 0.2, "by": 0.2, "remote": 0.2, "flex": 0.0,
         "pay_high": -0.5, "no_pay": 0.0, "crowd": -0.4, "few": 0.2, "fresh": 0.0,
         # 16.11 из архива: оценка нейросети при отборе (sc). До 25 ч в неделю зовут чаще (работодатель отказал: «нужен на связи весь день»),
         # высокая доля автоматизации это роли разработчика, где 0 приглашений из 28. На 114 исходах: CV 0.59 → 0.66, по времени 0.45 → 0.53
         "part": 0.4, "auto_hi": -0.3}
SIGMA = 0.2  # насколько мы не уверены в стартовых весах. 11.11 на 51 исходе: 0.2 даёт AUC 0.65 на невиданных, 0.7 уже 0.43
# (обучение на таких данных ловит шум). Штраф 1/(SIGMA²·n) слабеет сам, когда исходов становится больше


def fresh(v):
    """Отклик в первые сутки после публикации: сюда смотрят сразу, когда откликов ещё мало."""
    try:
        return 0 <= (date.fromisoformat(v.get("day") or time.strftime("%Y-%m-%d")) - date.fromisoformat(v["pub"][:10])).days <= 1
    except (KeyError, TypeError, ValueError):
        return False


def num(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def feats(v):
    """v: вакансия в виде core.norm() (name, exp, formats, area, sal, hours, desc); v["llm"]: оценка при отборе (hours, auto), если есть."""
    name = (v.get("name") or "").lower()
    text = name + " " + (v.get("desc") or "")[:600].lower()
    exp = v.get("exp") or "noExperience"
    hours = " ".join(v.get("hours") or [])
    pay = pay_byn(v.get("sal"))
    f = {"exp_1_3": exp == "between1And3", "exp_3plus": exp in ("between3And6", "moreThan6"),
         "by": bool(re.search(BY_RE, v.get("area") or "")), "remote": "REMOTE" in (v.get("formats") or []),
         "flex": bool(re.search(r"FLEXIBLE|HOURS_[2-6]\b", hours)), "rule": bool(re.search(RULE, text)),
         "junior": bool(re.search(JUNIOR, text)), "pay_high": pay >= 2500, "no_pay": not pay,
         "crowd": (v.get("resp") or 0) >= 100, "few": v.get("resp") is not None and v["resp"] < 20,
         "fresh": fresh(v)}
    h, au = num((v.get("llm") or {}).get("hours")), num((v.get("llm") or {}).get("auto"))
    f.update(part=h is not None and h <= 25, auto_hi=au is not None and au >= 70)
    f.update({"role_" + k: bool(re.search(r, name)) for k, r in ROLES.items()})
    return {k: float(x) for k, x in f.items()}


def p(v, w=None):
    w = w or load()
    if not w:
        return None
    z = w["bias"] + sum(w["w"].get(k, 0) * x for k, x in feats(v).items())
    return 1 / (1 + math.exp(-z))


def load():
    try:
        return json.load(open(WEIGHTS))
    except (OSError, ValueError):
        return None


def fit(X, y, wt, steps=2000, lr=0.5):
    """Логрегрессия со штрафом за уход от стартовых весов PRIOR (байесовская оценка MAP)."""
    w, b = dict(PRIOR), PRIOR_BIAS
    n = sum(wt)
    lam = 1 / (SIGMA ** 2 * n)
    for _ in range(steps):
        gw, gb = {k: lam * (w[k] - PRIOR[k]) for k in w}, lam * (b - PRIOR_BIAS)
        for x, t, c in zip(X, y, wt):
            e = c * (1 / (1 + math.exp(-(b + sum(w[k] * x.get(k, 0) for k in w)))) - t) / n
            gb += e
            for k, xv in x.items():
                gw[k] += e * xv
        b -= lr * gb
        for k in w:
            w[k] -= lr * gw[k]
    return {"bias": b, "w": w}


# ---------- данные (только мак: исходы лежат там) ----------

def vac_page(vid):
    h = subprocess.run(["curl", "-s", "-L", "-m", "30", "-A", "Mozilla/5.0", f"https://rabota.by/vacancy/{vid}"],
                       capture_output=True, timeout=60).stdout.decode("utf-8", "replace")
    m = re.search(r'id="HH-Lux-InitialState"[^>]*>(.*?)</template>', h, re.S)
    try:
        x = json.loads(html.unescape(m.group(1)), strict=False)["vacancyView"]["vacancyFull"]["vacancy"]
    except (AttributeError, KeyError, ValueError):
        return None
    c = x.get("compensation") or {}
    return dict(name=x.get("name"), exp=x.get("workExperience"), formats=x.get("workFormats") or [], hours=x.get("workingHours") or [],
                area=(x.get("area") or {}).get("name"), sal=f"{c.get('from') or c.get('to') or ''} {c.get('currencyCode', '')}".strip(),
                desc=re.sub(r"\s+", " ", html.unescape(re.sub("<[^>]+>", " ", x.get("description") or "")))[:1500])


def moved():
    """Только на маке: чаты rabota.by, разговор по которым ушёл в Telegram или почту (связь link в журнале crm.py). В облаке пусто."""
    try:
        sys.path.append(os.path.expanduser("~/job-hunt/code"))  # запуск через симлинк: Python ищет модули рядом с оригиналом
        import crm
        return crm.moved()
    except ImportError:
        return set()


def from_archive(target):
    """На маке: исходы из архива ~/job-hunt/archive (code/archive.py). Он помнит и разговоры, выпавшие из negotiations.json,
    отказы из rejects.jsonl и разговоры, ушедшие в Telegram. В облаке архива нет: None, считаем по-старому."""
    try:
        sys.path.append(os.path.expanduser("~/job-hunt/code"))  # запуск через симлинк: Python ищет модули рядом с оригиналом
        import archive
    except ImportError:
        return None
    archive.build()
    rows = []
    for r in archive.rows():
        v, a = r.get("vacancy"), {**r["applied"], "id": r["id"]}
        if not v or r["outcome"] == "pending":
            continue
        v = {**v, "resp": a.get("resp"), "pub": a.get("pub"), "day": a.get("day"), "llm": (r.get("scores") or [{}])[-1]}
        good = r["outcome"] == "invite"
        if target == "open":
            opened = good or (r.get("negotiation") or {}).get("viewed") or r["outcome"] == "reject"
            lab = (1, 1.0) if opened else (0, 0.5)
        else:
            lab = (int(good), r["weight"])
        rows.append((v, lab[0], lab[1], a, int(good)))
    return rows


def dataset(fetch_new=10, target="invite"):
    """Отклики с исходом. target='invite' (продакшен): успех = собес/приглашение или переписка 3+ сообщений.
    target='open': успех = работодатель открыл отклик (просмотрел, ответил или отказал).
    Неудача в обоих: отказ (вес 1) или молчание 7+ дней (вес 0.5). Свежие без ответа не берём.
    Строка: (вакансия, исход по target, вес, запись отклика, позвали ли)."""
    cache_f = os.path.join(HERE, "vac_cache.json")
    cache = json.load(open(cache_f)) if os.path.exists(cache_f) else {}
    applied = {a["id"]: a for a in map(json.loads, open(os.path.join(HERE, "applied.jsonl"))) if a.get("ok")}
    neg = {t["vacancy"]: t for t in json.load(open(os.path.join(HERE, "negotiations.json"))).values()}
    changed = False
    for vid in [i for i in applied if str(i) not in cache and not applied[i].get("v")][:fetch_new]:
        cache[str(vid)] = vac_page(vid)
        changed = True
        time.sleep(1)
    if changed:
        json.dump(cache, open(cache_f, "w"), ensure_ascii=False)
    arch = from_archive(target)
    if arch is not None:
        return arch
    rows = []
    now = time.time()
    away = moved()  # 16.11: работодатель позвал в Telegram после 2 сообщений, а модель считала это молчанием
    for vid, a in applied.items():
        t = neg.get(vid)
        v = a.get("v") or cache.get(str(vid))
        if not t or not v:
            continue
        v = {**v, "resp": a.get("resp"), "pub": a.get("pub"), "day": a.get("day")}
        good = t["state"] == "INTERVIEW" or str(t.get("chat")) in away or (t["state"] != "DISCARD" and (t.get("msgs") or 0) >= 3)
        opened = good or t.get("viewed") or t["state"] == "DISCARD"
        age = (now - time.mktime(time.strptime(t["created"][:16], "%Y-%m-%dT%H:%M"))) / 86400 if t.get("created") else 99
        if target == "open":
            lab = (1, 1.0) if opened else (0, 0.5) if age >= 7 else None
        else:
            lab = (1, 1.0) if good else (0, 1.0) if t["state"] == "DISCARD" else (0, 0.5) if age >= 7 else None
        if lab:
            rows.append((v, lab[0], lab[1], a, int(good)))
    return rows


def auc(scores, y):
    pos = [s for s, t in zip(scores, y) if t]
    neg = [s for s, t in zip(scores, y) if not t]
    if not pos or not neg:
        return None
    return sum((a > b) + 0.5 * (a == b) for a in pos for b in neg) / (len(pos) * len(neg))


def arm(v):
    """Тип вакансии для исследования: что из этого реально зовёт."""
    name = (v.get("name") or "").lower()
    return next((k for k, r in ROLES.items() if re.search(r, name)), "other")


def oof(X, y, wt, folds=4, seed=0):
    """Прогноз для каждого отклика моделью, которая его не видела. Части с равной долей успехов:
    иначе на малых данных AUC занижается сам собой."""
    import random
    pos, neg = [i for i, t in enumerate(y) if t], [i for i, t in enumerate(y) if not t]
    random.Random(seed).shuffle(pos)
    random.Random(seed + 100).shuffle(neg)
    fold = {i: j % folds for j, i in enumerate(pos + neg)}
    pr = [0.0] * len(y)
    for k in range(folds):
        tr = [i for i in fold if fold[i] != k]
        w = fit([X[i] for i in tr], [y[i] for i in tr], [wt[i] for i in tr], steps=800)
        for i in fold:
            if fold[i] == k:
                pr[i] = w["bias"] + sum(w["w"].get(f, 0) * x for f, x in X[i].items())
    return pr


def cv(X, y, wt, y_eval=None, folds=4, seeds=3):
    """AUC на откликах, которых модель не видела. y_eval — по чему мерить, если учили на другой цели."""
    res = [auc(oof(X, y, wt, folds, s), y_eval or y) for s in range(seeds)]
    res = [a for a in res if a is not None]
    return round(sum(res) / len(res), 3) if res else None


def compare():
    """Какая цель лучше предсказывает приглашение: «приглашение» или «открыл»; помогает ли признак fresh.
    Все AUC на одних и тех же откликах, мерим по приглашению."""
    rows = dataset(target="open")
    X = [feats(r[0]) for r in rows]
    wt, y_open, y_inv = [r[2] for r in rows], [r[1] for r in rows], [r[4] for r in rows]
    no_fresh = [{k: v for k, v in x.items() if k != "fresh"} for x in X]
    prior = [PRIOR_BIAS + sum(PRIOR[k] * x for k, x in f.items()) for f in X]
    out = {"отклики": len(rows), "приглашения": sum(y_inv), "открыто": sum(y_open),
           "одни стартовые веса": round(auc(prior, y_inv) or 0, 3)}
    for name, XX in (("с fresh", X), ("без fresh", no_fresh)):
        out[f"цель приглашение, {name}"] = cv(XX, y_inv, wt, y_eval=y_inv)
        out[f"цель открыл, {name}"] = cv(XX, y_open, wt, y_eval=y_inv)
    out["цель открыл, предсказание самого открытия"] = cv(X, y_open, wt, y_eval=y_open)
    return out


def live(rows, need=20, key="p"):
    """Главный экзамен: прогноз записан в момент отклика (поле p, у LLM-предсказателя p_llm), итог пришёл позже. Подогнать нельзя."""
    got = [(r[3][key], r[1]) for r in rows if r[3].get(key) is not None]
    a = auc([g[0] for g in got], [g[1] for g in got])
    ok = len(got) >= need and sum(g[1] for g in got) >= 3
    return (round(a, 3) if a is not None and ok else None), len(got)


def train():
    """Обучить на всех исходах и сохранить веса, статистику по типам и итоги экзаменов."""
    rows = dataset()
    X, y, wt = [feats(r[0]) for r in rows], [r[1] for r in rows], [r[2] for r in rows]
    w = fit(X, y, wt)
    arms = {}
    for r in rows:
        a = arms.setdefault(arm(r[0]), [0, 0])
        a[0] += 1
        a[1] += r[1]
    prior = [PRIOR_BIAS + sum(PRIOR[k] * x for k, x in f.items()) for f in X]
    w["auc"], w["auc_n"] = live(rows)
    w["auc_llm"], w["auc_llm_n"] = live(rows, key="p_llm")  # code/llm_model.py: тот же экзамен для DeepSeek
    w.update(n=len(rows), pos=sum(y), base=round(sum(y) / max(1, len(y)), 3), auc_cv=cv(X, y, wt), auc_prior=round(auc(prior, y) or 0, 3),
             auc_opus=round(auc([r[3].get("score") if r[3].get("score") is not None else 5 for r in rows], y) or 0, 3),
             arms=arms, at=time.strftime("%Y-%m-%d %H:%M"))
    json.dump(w, open(WEIGHTS, "w"), ensure_ascii=False, indent=1)
    return w


if __name__ == "__main__":
    if "compare" in sys.argv:
        print(json.dumps(compare(), ensure_ascii=False, indent=1))
        sys.exit()
    w = train() if "train" in sys.argv else load()  # просто запуск не перезаписывает веса публичного репо
    print(json.dumps({k: w[k] for k in w if k != "arms"}, ensure_ascii=False, indent=1))
