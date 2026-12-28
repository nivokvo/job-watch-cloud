# -*- coding: utf-8 -*-
"""Откликаться или нет: одно правило для мака и облака.
Opus решает по score (6+). Модель добавляет до MODEL_PER_DAY своих откликов с оценкой 5:
чем выше её шанс приглашения, тем чаще берёт. Шанс показываем в Telegram только после экзамена на новых откликах (GATE)."""
import datetime, random, re
import model

MIN_SCORE = 6  # 04.12 Глеб: порог 6 (5-6 отвечают в 15% против 8% у 7, research/2026-12-04-рубрика.md); копия в code/cloud/worker.js: меняй обе
RESERVE_8 = 2  # последние слоты дня держим только для 8+, мак и облако
MODEL_MIN = 5
MODEL_PER_DAY = 3
GATE = 0.6  # AUC главного экзамена (model.live): прогноз записан при отклике, итог пришёл позже; 0.5 = монетка
PAY_FLOOR = 0  # 20.11 Глеб: фильтра по зарплате нет, подработки бывают дешёвые, отбирает сам
# 04.12 по архиву (227 откликов): у вакансий с 50+ откликами 0 ответов человека из 33, у старше 3 дней 0 из 16,
# у свежих с откликами меньше 50 — 18 из 125. Такие не берём, кроме оценки 9+ (ИСХ №3).
RESP_MAX = 50
AGE_MAX = 3
CROWD_OK = 9
RATES = ((r"BYN|Br", 29), (r"USD|\$", 80), (r"EUR|€", 90), (r"KZT|₸", 0.15), (r"RUR|RUB|₽|руб", 1))
# 04.12: запрет режем, только когда рядом целое слово ИИ (или синоним) и нет отрицания (ЖС №10, ревью 05.12).
# «запрет ИИ не указан», «ИИ не запрещён», «запрета ИИ нет» — не запрет; «запрет на публикации» — не про ИИ.
AI = re.compile(r"(?<![а-яёa-z0-9])(?:ИИ|(?i:нейросет\w*|chatgpt|gpt|ai|искусственн\w*\s+интеллект\w*))(?![а-яёa-z0-9])")
PROHIBIT = re.compile(r"запрет\w*|запрещ\w*|нельзя")
NEG = re.compile(r"(?:^|\s)не\s+(?:указ|назв|запрещ)|нет\s+запрет|запрет\w*[^.;!?]{0,30}\bнет\b")
BAD = r"посредник|реферал"


def pays(sal):
    nums = [int(x) for x in re.findall(r"\d+", re.sub(r"[\s  ]", "", sal or ""))]
    rate = next((r for p, r in RATES if re.search(p, sal or "")), None)
    return not nums or not rate or max(nums) * rate >= PAY_FLOOR


def age(pub):
    """Сколько дней вакансия опубликована (по дате, минское время): пустая или битая дата = 0."""
    try:
        return ((datetime.datetime.utcnow() + datetime.timedelta(hours=3)).date() - datetime.date.fromisoformat((pub or "")[:10])).days
    except (TypeError, ValueError):
        return 0


def bans_ai(why):
    """Работодатель запрещает ИИ: такая вакансия не для автоматизации."""
    t = why or ""
    if re.search(r"договорн\w*\s+запрет\w*\s+автоматизац\w*", t, re.I):  # так это называет рубрика: режем осознанно
        return True
    for m in PROHIBIT.finditer(t):
        pre, post = t[max(0, m.start() - 50):m.start()], t[m.end():m.end() + 50]
        if not (AI.search(post) or AI.search(pre)):
            continue
        seg = pre[-8:] + t[m.start():m.end()] + post  # отрицание считаем только у самой пары, не у соседней фразы
        if not NEG.search(seg):
            return True
    return False


def chance(v, w=None):
    """Шанс приглашения, только если модель сдала экзамен. Иначе None: показывать непроверенное незачем."""
    w = w or model.load()
    return model.p(v, w) if w and (w.get("auc") or 0) >= GATE else None


def verdict(v, sc, model_today=0, w=None):
    """('opus'|'model'|None, почему отказали). worth() отдаёт только первый элемент; 05.12: отказ 6+ больше не молчит."""
    s = sc.get("score") or 0
    why = sc.get("why") or ""
    if not pays(v.get("sal")):
        return None, "оплата не подходит"
    if re.search(BAD, why, re.I):
        return None, "посредник или реферал"
    if bans_ai(why):
        return None, "запрет ИИ"
    # Age and demand are preferences. Only a verified active matching role
    # with a second full-description check can use the reduced threshold.
    popular = (v.get("resp") or 0) >= RESP_MAX
    qualified = sc.get("reviewed_match") is True and bool(v.get("verified_active")) and (
        sc.get("track")=="A" or (sc.get("track")=="B" and sc.get("auto_pct",0)>=80))
    flexible_remote = "REMOTE" in (v.get("formats") or []) and re.search(
        r"гибк(?:ий|ого|им) (?:рабоч(?:ий|его|им) )?график|частичн\w* занятост",
        v.get("desc") or "", re.I)
    cutoff = (8 if popular and not flexible_remote else 7) if qualified else CROWD_OK
    if s < cutoff and (popular or age(v.get("pub")) > AGE_MAX):
        return None, "50+ откликов или старше 3 дней"
    if s >= MIN_SCORE:
        return "opus", ""
    if s < MODEL_MIN or model_today >= MODEL_PER_DAY:
        return None, "ниже 5 или слоты модели кончились"
    if re.search(r"(?<!без )(?<!нет )выезд|(?<!без )разъезд", sc.get("why") or "", re.I):  # пробный отклик только на удалёнку: 20.11 ушёл на обход точек в Борисове
        return None, "выезды"
    w = w or model.load()
    p = model.p({**v, "llm": sc}, w) if w else None  # оценка Opus (часы, автоматизация) тоже признак модели. 14.12: LLM-предсказатель убран
    if p is None:
        return None, "нет весов модели"
    # чем выше шанс, тем чаще берём: при шансе в 1.5 раза выше среднего всегда, при среднем в 2 случаях из 3.
    # Слабые тоже иногда пробуем, иначе модель никогда не узнает, что ошибалась
    return ("model", "") if random.random() < p / (1.5 * w["base"]) else (None, "модель не выбрала")


def worth(v, sc, model_today=0, w=None):
    """'opus', 'model' или None."""
    return verdict(v, sc, model_today, w)[0]


if __name__ == "__main__":  # самопроверка
    assert pays("") and pays("1111 BYN") and pays("222 BYN") and pays("33333 RUR")
    w = {"base": 0.2, "auc": None, "bias": model.PRIOR_BIAS, "w": dict(model.PRIOR)}
    assert worth({"sal": ""}, {"score": 8}, w=w) == "opus"
    assert worth({"sal": "222 BYN"}, {"score": 9}, w=w) == "opus"
    assert worth({"sal": ""}, {"score": 6}, model_today=3, w=w) == "opus"  # 04.12: шестёрка откликается сама
    assert worth({"sal": ""}, {"score": 5}, model_today=MODEL_PER_DAY, w=w) is None  # пятёрка — только по выбору модели и пока есть слоты
    dev = {"name": "Senior Python разработчик", "exp": "between3And6", "resp": 20}
    easy = {"name": "Стажёр, модератор данных", "exp": "noExperience", "formats": ["REMOTE"], "resp": 5}
    take = lambda v: sum(worth(v, {"score": 5}, w=w) == "model" for _ in range(400))
    assert take(dev) < 60 < 340 < take(easy), (take(dev), take(easy))
    assert worth(easy, {"score": 5, "why": "выезды: 36 точек"}, w=w) is None
    assert worth({"name": "Python-разработчик (чат-боты, LLM)", "sal": ""}, {"score": 8}, w=w) == "opus"
    assert chance(easy, w) is None and chance(easy, {**w, "auc": 0.7}) > 0.3
    # 04.12 ИСХ №3: 50+ откликов и старше 3 дней не отвечают, 9+ пробуем всегда
    old = (datetime.date.today() - datetime.timedelta(days=5)).isoformat()
    assert worth({"sal": "", "resp": 49}, {"score": 8}, w=w) == "opus"
    assert worth({"sal": "", "resp": 300}, {"score": 8}, w=w) is None
    assert worth({"sal": "", "pub": old}, {"score": 8}, w=w) is None
    assert worth({"sal": "", "pub": ""}, {"score": 8}, w=w) == "opus"
    assert worth({"sal": "", "resp": 300}, {"score": 9}, w=w) == "opus"
    assert worth({"sal": "", "pub": old}, {"score": 9}, w=w) == "opus"
    # 04.12 ЖС №10 и ревью 05.12: отрицание — не запрет, запрет без ИИ рядом — не про ИИ, синонимы ИИ и договорной запрет — режем
    for why, cut in (("запрет автоматизации", False), ("запрет на публикации в компании", False),
                     ("ИИ не запрещён", False), ("запрета ИИ нет", False), ("формат и запрет ИИ не указан", False),
                     ("нейросети запрещены", True), ("запрет использования ChatGPT", True), ("договорной запрет автоматизации", True),
                     ("возможен запрет ИИ", True), ("запрещено использовать ИИ", True), ("ИИ использовать запрещено", True),
                     ("нет запрета на ИИ", False)):
        assert bans_ai(why) == cut, why
    assert worth({"sal": ""}, {"score": 8, "why": "формат и запрет ИИ не указан"}, w=w) == "opus"
    assert worth({"sal": ""}, {"score": 8, "why": "возможен запрет ИИ"}, w=w) is None
    assert worth({"sal": ""}, {"score": 8, "why": "запрещено использовать ИИ"}, w=w) is None
    assert worth({"sal": ""}, {"score": 8, "why": "ИИ использовать запрещено"}, w=w) is None
    assert worth({"sal": ""}, {"score": 8, "why": "запрет автоматизации"}, w=w) == "opus"
    assert worth({"sal": ""}, {"score": 8, "why": "нейросети запрещены"}, w=w) is None
    assert worth({"sal": ""}, {"score": 8, "why": "договорной запрет автоматизации"}, w=w) is None
    assert age(20261204) == 0  # pub бывает числом
    # 05.12: причина отказа 6+ видна, а не только None
    assert verdict({"sal": ""}, {"score": 8}, w=w) == ("opus", "")
    assert verdict({"sal": "", "resp": 300}, {"score": 8}, w=w) == (None, "50+ откликов или старше 3 дней")
    assert verdict({"sal": ""}, {"score": 8, "why": "запрещено использовать ИИ"}, w=w) == (None, "запрет ИИ")
    print("ok")
