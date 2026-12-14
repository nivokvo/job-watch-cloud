"""Предохранители автоответа: python3 test_replier.py. Сеть и Claude подменены."""
import os
from unittest.mock import ANY
os.environ.setdefault("ROUTINE_KEY", "x")
import replier
import sys, tempfile
sys.path.insert(0, os.path.expanduser("~/job-hunt/code"))
try:  # общая память crm.py есть только на маке; в тестах её журнал и кэши временные
    import crm
    crm.JOURNAL, crm.DIR = tempfile.mktemp(), tempfile.mkdtemp()
except ImportError:
    crm = None

mem, posted = {}, []
answer = {}


def api(path, body=None):
    if path == "/chat/mem":
        if body:
            mem.update(body)
        return dict(mem)
    if path == "/chat/lease":
        return {"ok": True}
    posted.append((path, body))
    return {}


def ask(text, system=None):
    return {"ok": answer.get("critic", True), "why": "факт не подтверждён"} if system else dict(answer["opus"])


replier.api, replier.ask = api, ask
replier.RABOTA_AUTO = True  # проверки ниже про путь автоответа; правило 14.12 (rabota.by не отвечает сам) проверяется в конце файла
T = {"chat": "1", "vacancy": 5, "name": "v", "company": "c"}
GOOD = {"kind": "question", "reply": "Да, удалённо из Минска.", "quotes": ["контекст"], "auto": True, "attention": [], "need": "", "manual": "", "meeting": ""}  # есть в любом тестовом контексте


def run(opus, critic=True, **kw):
    answer.update(opus={**GOOD, **opus}, critic=critic)
    return replier.draft(dict(T), "контекст", "b", "q", **kw)


assert run({})["auto"]                                                   # обычный вопрос, проверка пройдена: шлём сами
assert mem["autos"] == {"1": 1}
assert not run({}, critic=False)["auto"]                                 # проверяющий против: карточка
assert not run({"auto": False})["auto"]                                  # Opus не уверен
assert not run({"need": "Есть ли ИП?", "reply": ""})["auto"]             # не хватает факта: вопрос Глебу
assert not run({"attention": ["просят паспорт"]})["auto"]
assert not run({"manual": "заполнить форму"})["auto"]
assert not run({"reply": "я" * 701})["auto"]
assert not run({}, auto_ok=False)["auto"]                                # Telegram: только кнопка
assert not run({}, edit="короче")["auto"]                                # обычные правки: снова карточка
# лог отправок: причина первой карточки переживает правки
assert run({}, critic=False)["first_why"].startswith("проверка")
assert run({}, edit="короче", prev={"first_why": "проверка: x"})["first_why"] == "проверка: x"
assert run({}, edit="ИП нет", fact=True)["auto"]                         # ответ на вопрос бота: можно слать
c = run({"quotes": ["три года в Яндексе"]})                               # цитаты нет в блоках: факт выдуман, карточка
assert not c["auto"] and c["why_card"].startswith("цитаты нет")
assert run({"quotes": [" КОНТЕКСТ "]})["auto"]                           # цитата есть (регистр и пробелы не в счёт): шлём
# 05.12: длинный ответ анкеты (до 700) уходит сам, обычный длиннее 450 нет
mem.clear()
assert run({"kind": "form", "reply": "я" * 600})["auto"]
mem.clear()
assert not run({"reply": "я" * 600})["auto"]
# 05.12: первый ответ с Telegram, второй вызов чистый: уходит сам, предохранители смотрят на новый текст
calls = []
def ask2(text, system=None):
    if system:
        return {"ok": True, "why": ""}
    calls.append(text)
    return dict({**GOOD, "reply": "Да, удалённо. Я в Telegram, @nivokvo."} if len(calls) == 1 else {**GOOD, "reply": "Да, удалённо."})
replier.ask = ask2
mem.clear()
c = replier.draft(dict(T), "контекст", "b", "Вы работаете удалённо?")
assert len(calls) == 2 and c["auto"] and c["reply"] == "Да, удалённо." and "TELEGRAM" in calls[1].upper()
calls.clear(); mem.clear()
replier.ask = lambda text, system=None: (calls.append(text) or {**GOOD, "reply": "Да, удалённо. Я в Telegram, @nivokvo.", "quotes": ["чужое"]}) if not system else {"ok": True, "why": ""}
c = replier.draft(dict(T), "контекст", "b", "Вы работаете удалённо?")
assert not c["auto"] and len(calls) == 2  # после повтора Telegram остался и цитаты нет в блоках: карточка
replier.ask = ask
assert replier.tg_extra({"reply": "пишите в тг"}, "вы работаете?") and replier.tg_extra({"reply": "мой tg @nivokvo"}, "?") and replier.tg_extra({"reply": "в телеге отвечаю быстрее"}, "?")
# 05.12: Telegram как технология не контакт: ответ про ботов не должен уходить в карточку «лишний Telegram»
assert not replier.tg_extra({"reply": "Делаю ботов в Telegram, своего Telegram-бота «Билет БЖД» собрал сам: t.me/bilet_bzd_bot"}, "Расскажите о проектах")
assert not replier.tg_extra({"reply": "пишите в тг"}, "созвонимся?") and replier.tg_extra({"reply": "пишите в тг"}, "список связанных задач")
assert replier.tg_extra({"reply": "Я в Telegram, @nivokvo"}, "meeting в пятницу") and not replier.tg_extra({"reply": "Я в Telegram, @nivokvo"}, "скиньте файл")
mem.clear()
# 05.12: Telegram в ответе только если просили контакт, созвон или файл
mem.clear()
tgr = {"reply": "Да, удалённо. Я в Telegram, @nivokvo."}
answer.update(opus={**GOOD, **tgr}, critic=True)
c = replier.draft(dict(T), "контекст", "b", "Вы работаете удалённо?")
assert not c["auto"] and c["why_card"] == "лишний Telegram"
c = replier.draft(dict(T), "контекст", "b", "Оставьте, пожалуйста, контакт для связи")
assert c["auto"]
assert not replier.tg_extra({"reply": "Да, удалённо."}, "q") and replier.tg_extra({"reply": "пишите t.me/nivokvo"}, "вы работаете?")
mem.clear()
c = run({"quotes": []})                                                  # ответ без цитат: проверять кодом нечего, карточка
assert not c["auto"] and c["why_card"] == "нет цитат"
assert run({"quotes": [], "reply": "", "button": "Да"}, buttons=("Да",))["auto"]  # только кнопка: цитаты не нужны
k = dict(chat="7", basis="b", reply="Да,  удалённо")
assert replier.send_key(k) == replier.send_key({**k, "reply": "Да, удалённо\n"}) != replier.send_key({**k, "basis": "c"})  # повтор = тот же ключ
for kind in ("invite", "offer", "test", "scam"):                         # позвали: руль у Глеба, и дальше тоже
    mem.clear()
    c = run({"kind": kind})
    assert not c["auto"] and c["handoff"] and mem["handoff"] == {"1": 1}
    assert not run({})["auto"]
mem.clear()
assert not run({}, invited=True)["auto"]                                 # статус отклика «приглашение»
mem.clear()
assert not run({"meeting": "2026-11-12T17:00:00+03:00"})["auto"]         # назначают время
assert not crm or crm.state("1")["due"] == "2026-11-12T17:00"            # и срок созвона ушёл в журнал (напоминание, пульт)
mem.clear()
if crm:
    open(crm.JOURNAL, "w").write("")
for _ in range(replier.AUTO_PER_CHAT):
    assert run({})["auto"]
assert not run({})["auto"]                                               # четвёртый свой ответ подряд в одном чате

if crm:  # город: один разговор в двух каналах знает одно и то же
    crm.write(key="9", who="closed", need="ушёл в Telegram")
    crm.write(key="9", link="tg5")
    crm.write(key="tg5", event="созвонились, отправил условия 999 ₽")
    assert crm.group("tg5") == {"9", "tg5"} == crm.group("9") and crm.moved() == {"9"}
    seen = []
    replier.ask = lambda text, system=None: seen.append(text) or ({"ok": True} if system else {**GOOD})
    mem.clear()
    c = replier.draft({**T, "chat": "tg5"}, "контекст", "b", "q")
    assert "999 ₽" in seen[0] and "ЖУРНАЛ" in seen[0]                  # журнал из другого канала в промпте
    assert not c["auto"] and c["handoff"]                                # в журнале разговор закрыт: руль у Глеба
    assert any("передал Глебу" in (j.get("event") or "") for j in crm.rows())  # бот сам записал это в журнал
    open(crm.JOURNAL, "w").write("")
    crm.write(key="3", link="tg8")
    mem.clear()
    mem["handoff"] = {"3": 1}
    assert not replier.draft({**T, "chat": "tg8"}, "контекст", "b", "q")["auto"]  # руль у Глеба на rabota.by = и в Telegram
    assert replier.draft({**T, "chat": "tg77"}, "контекст", "b", "q")["auto"]   # чужой разговор это не задевает
    crm.write(key="4", who="you", need="созвон", due="2026-11-17T15:00")
    import datetime as dt
    assert [j["key"] for j in crm.due_soon(dt.datetime(2026, 11, 17, 13, 0))] == ["4"] and not crm.due_soon(dt.datetime(2026, 11, 17, 10, 0))
    replier.ask = ask

# отправка: send сам продлевает аренду и перечитывает чат прямо перед Enter
job = {"chat": "7", "vacancy": 5, "name": "v", "company": "c", "status": "approved", "basis": "b", "reply": "Да"}
LEASE, JOBS, calls, made = {"ok": True}, [job], [], []
def fake_api(path, body=None):
    if path == "/chat/jobs":
        return {"jobs": [dict(j) for j in JOBS]}
    if path == "/chat/lease":
        return dict(LEASE)
    posted.append((path, body))
    return {}
def chat_is(*msgs):
    replier.run_apply = lambda *a, **k: calls.append(a[0]) or ({"ok": True, "messages": list(msgs)} if a[0] == "chat" else {"ok": True})
replier.api, real_make = fake_api, replier.make
replier.make = lambda t, **k: made.append(t["chat"])
Q = {"mine": False, "text": "Удалёнка?", "id": "b"}
def go():
    posted.clear(); calls.clear(); made.clear(); replier.jobs()
    return [c for c in calls if c != "chat"], posted

replier.run_apply = lambda *a, **k: {"ok": False}
assert go() == ([], [("/chat/done", {"chat": "7", "ok": False, "why": ANY})])        # чат не прочитался: не шлём, карточка «не ушло»
chat_is(Q)
assert go()[0] == ["say"] and ("/chat/done", {"chat": "7", "ok": True, "why": ANY}) in posted  # прочитали, нового нет: шлём
chat_is(Q, {"mine": True, "text": "Да", "id": "c"})
assert go() == ([], [("/chat/done", {"chat": "7", "ok": True, "why": ANY})])         # ответ уже в чате («не ушло» при ушедшем): дубль не шлём
chat_is({"mine": True, "text": " Да\n", "id": "c"}, {"mine": False, "text": "Ок, а когда?", "id": "d"})
assert go() == ([], [("/chat/done", {"chat": "7", "ok": True, "why": ANY})]) and not made  # basis выпал из окна 15, ответ в окне: ушёл
chat_is(Q, {"mine": False, "text": "Приглашаем завтра в 15:00", "id": "d"})
assert go() == ([], []) and made == ["7"]                                # работодатель написал ещё: не шлём, переписываем
chat_is(Q)
lists = []
replier.api = lambda path, body=None: {"jobs": [job] if not lists else [{**job, "status": "revise", "edit": "короче"}]} if path == "/chat/jobs" and not lists.append(1) else fake_api(path, body)
assert go() == ([], []) and len(lists) == 2                              # Глеб прислал правку, пока задача ждала очереди: старое не шлём
replier.api = fake_api
LEASE = {"ok": False, "owner": "gh-1"}
assert go() == ([], [])                                                  # чат арендован облаком: не трогаем, задача остаётся approved
calls.clear(); posted.clear()
replier.send(job)
assert not calls and posted == [("/chat/done", {"chat": "7", "ok": False, "why": ANY})]  # аренду перехватили перед Enter: не шлём, карточка Глебу
mem.clear()
replier.api = lambda path, body=None: dict(LEASE) if path == "/chat/lease" else api(path, body)
posted.clear()
assert not run({})["auto"] and not any(p == "/chat/draft" for p, _ in posted)  # шаг шёл дольше аренды: черновик не кладём
LEASE = {"ok": True}
replier.make = real_make

try:  # say: успех только если ушёл именно этот текст (patchright есть не в каждом питоне)
    import apply
except ImportError:
    apply = None
if apply:
    assert apply.is_mine([{"mine": True, "text": "Да,  удалённо\n"}], "Да, удалённо")
    assert not apply.is_mine([{"mine": True, "text": "написал руками"}], "Да, удалённо")  # своё, но другое: не успех
    assert not apply.is_mine([{"mine": False, "text": "Да, удалённо"}], "Да, удалённо")

# 17.11 вакансия в архиве: счётчик отклика не растёт, но в списке чатов новое сообщение работодателя. Берём в работу один раз
SEEN = {"9": {"n": 3, "id": "old"}}
replier.api = lambda path, body=None: {"seen": SEEN} if path == "/chat/seen" and body is None else fake_api(path, body)
replier.make = lambda t, **k: made.append(t["chat"])
chat_is({"mine": False, "text": "Вопросы перед тестовым", "id": "new"})
made.clear(); replier.poll([{"chat": "9", "msgs": 0, "state": "RESPONSE", "last_them": "new"}])
assert made == ["9"], made
SEEN["9"]["id"] = "new"
made.clear(); replier.poll([{"chat": "9", "msgs": 0, "state": "RESPONSE", "last_them": "new"}])
assert not made
# 18.11 лимит Claude посреди разбора: сообщение остаётся неразобранным, следующий круг возьмёт его снова
SEEN = {"9": {"n": 3, "id": "old"}}
def fail(err):
    def make(t, **k):
        raise err
    return make
last_seen = lambda: [b for p, b in posted if p == "/chat/seen"][-1]
replier.make = fail(RuntimeError("You've hit your 5-hour limit · resets 2am"))
posted.clear(); replier.poll([{"chat": "9", "msgs": 4, "state": "RESPONSE", "last_them": "new"}])
assert last_seen() == {"9": {"n": 3, "id": "old"}}, posted
replier.make = fail(ValueError("битый JSON от Opus"))  # Opus уже отработал: повтор стоил бы лимита, не повторяем
posted.clear(); replier.poll([{"chat": "9", "msgs": 4, "state": "RESPONSE", "last_them": "new"}])
assert last_seen() == {"9": {"n": 4, "id": "new"}}, posted
assert any(p == "/chat/draft" and b["chat"] == "9" and not b["auto"] for p, b in posted), posted  # но Глеб узнаёт: карточка «посмотри сам»
replier.make = real_make

assert not replier.public_url("http://127.0.0.1:37701/") and not replier.public_url("http://localhost/x")  # ссылки работодателя на мак не открываем
replier.api = api
mem.clear()
assert not replier.draft(dict(T), "контекст\n\nСТРАНИЦА http://x:\nтекст", "b", "q")["auto"]  # чужая страница в промпте: сам не шлём

if crm:  # id вакансии вместо id чата в журнале: пишется под чатом
    import json
    json.dump({"1": {"vacancy": 555, "chat": 777}}, open(os.path.join(crm.DIR, "negotiations.json"), "w"))
    crm.write(key="555", who="you", need="x")
    assert crm.state("777")["need"] == "x"
if crm:
    open(os.path.join(crm.DIR, "negotiations.json"), "w").write("{}")
# 29.11 ревью: цитата из текста работодателя или в пару букв «факт» не подтверждает
mem.clear()
ctx = "ГЛЕБ:\nучится на мехмате\n\nВАКАНСИЯ: v · c\nтри года в Яндексе\n\nПЕРЕПИСКА:\nРаботодатель: у вас же три года в Яндексе?"
answer.update(opus={**GOOD, "quotes": ["три года в Яндексе"]}, critic=True)
c = replier.draft(dict(T), ctx, "b", "q")
assert not c["auto"] and c["why_card"].startswith("цитаты нет"), c["why_card"]
answer.update(opus={**GOOD, "quotes": ["учится на мехмате"]})
assert replier.draft(dict(T), ctx, "b", "q")["auto"]                    # цитата из блока ГЛЕБ: шлём
assert replier.unquoted({"quotes": ["", " а "]}, "а а а") == ["", " а "]  # пустые и короткие цитаты не в счёт
assert replier.unquoted({"quotes": "учится"}, "учится")                  # не список: не верим
assert replier.unquoted({"quotes": ["Глеб знает Python"]}, "", ) and not replier.unquoted({"quotes": ["знает Python"]}, replier.trusted("x", mem={"facts": [{"q": "язык", "a": "знает Python"}]}))
# handoff и autos: шлём только свой чат, воркер сливает (старый снимок не затирает чужие записи)
mem.clear(); mem["autos"] = {"other": 2}
sent = []
replier.api = lambda path, body=None: sent.append(body) or api(path, body) if path == "/chat/mem" and body else api(path, body)
answer.update(opus=dict(GOOD), critic=True)
replier.draft(dict(T), "контекст", "b", "q")
assert sent[-1]["autos"] == {"1": 1}, sent
replier.api = api
# описание вакансии не загрузилось: отвечаем только карточкой
replier.vacancy = lambda vid: {"id": vid, "name": "", "company": "", "sal": "", "exp": "", "desc": "", "manager": None}
assert replier.NO_DESC in replier.context(dict(T), [{"mine": False, "text": "Вопрос", "id": "1", "time": "2026-11-29T10:00"}], [], "")
# JSON из ответа Opus: скобки в приписках не ломают разбор
assert replier.first_json('Вот {черновик}: {"a": {"b": 1}} и ещё }', dict) == {"a": {"b": 1}}
assert replier.first_json('[1] Вакансии: [{"id": 5}] [x]', list, lambda v: all(isinstance(x, dict) and "id" in x for x in v)) == [{"id": 5}]
assert replier.first_json("нет json", dict) is None
# сбой claude: таймаут и сеть повторяем, остальное нет
assert replier.RETRY.search("claude -p таймаут") and replier.RETRY.search("claude -p упал, код 1 (сеть)") and not replier.RETRY.search("битый JSON")
# poll: чат не прочитался — счётчик не трогаем, сообщение не теряется
SEEN = {"9": {"n": 3, "id": "old"}}
replier.api = lambda path, body=None: {"seen": SEEN} if path == "/chat/seen" and body is None else fake_api(path, body)
replier.run_apply = lambda *a, **k: {"ok": False}
replier.make = lambda t, **k: made.append(t["chat"])
made.clear(); posted.clear(); replier.poll([{"chat": "9", "msgs": 4, "state": "RESPONSE", "last_them": "new"}])
assert not made and not any(p == "/chat/seen" and "9" in (b or {}) for p, b in posted), posted
replier.make = real_make
replier.api = api
# 04.12 пилот вместо бесплатного тестового: правило уходит модели, условия лежат фактом в me.md, такой ответ сам не уходит
me = open(os.path.join(replier.ROOT, "me.md"), encoding="utf-8").read()
assert "первый этап за 5 дней" in me and "сопровождение" in me, "условия пилота не в me.md"
assert "месячная ставка" in me  # сопровождение не зарплата (блокер 3)
assert replier.PILOT.search(replier.PROMPT) and "2 час" in replier.PROMPT  # правило и граница «до 2 часов» в промпте
prompts = []
replier.ask = lambda text, system=None: prompts.append(text) or ({"ok": True} if system else dict(answer["opus"]))
ctx = "ГЛЕБ:\n" + me + "\n\nВАКАНСИЯ: v · c\nу нас пилотный проект\n\nПЕРЕПИСКА:\nРаботодатель: Соберите отчёт по нашим данным, часов на 6."
mem.clear()
answer.update(opus={**GOOD, "kind": "question", "quotes": ["первый этап за 5 дней"],
                     "reply": "Могу вместо этого пилот: первый этап 1111 BYN за 5 дней, оплата по акту на счёт в банке РБ. Или сделаю короткое тестовое до 2 часов."}, critic=True)
c = replier.draft(dict(T), ctx, "b", "q")
assert "первый этап 1111 BYN за 5 дней" in c["reply"] and not c["auto"] and c["why_card"] == "пилот: руль у Глеба", c["why_card"]
assert not c["handoff"] and "handoff" not in mem  # пилот не уводит чат к Глебу навсегда
assert "первый этап за 5 дней" in prompts[0]  # условия из me.md и правило дошли до модели одним промптом
for text in ("Платный пробный этап: 1111 BYN за 5 дней, оплата по акту.",  # перефразировки без слова «пилот» (блокер 1)
             "Можно сделать оплачиваемый первый этап: 1111 BYN, 5 дней.",
             "Готов взяться за pilot: 1111 BYN за 5 дней.",
             "Соберу отчёт за 1111 BYN за 5 дней, оплата по акту.",
             "Дальше сопровождение 2222–3333 BYN в месяц, если понадобится.",
             ["Платный пробный этап 1111 BYN за 5 дней"]):  # список вместо строки: тоже ловим
    answer.update(opus={**GOOD, "kind": "question", "quotes": ["контекст"], "reply": text}, critic=True)
    c = replier.draft(dict(T), "контекст", "b", "q")
    assert not c["auto"] and c["why_card"].startswith("пилот"), (text, c["why_card"])
mem.clear()
answer.update(opus={**GOOD, "reply": "Да, удалённо из Минска. Что за проект?", "quotes": ["только полная удалёнка"]}, critic=True)
c = replier.draft(dict(T), ctx, "b", "q")  # «пилотный проект» в вакансии, денег и срока в ответе нет: обычный путь
assert c["auto"] and not c["handoff"] and "handoff" not in mem, c["why_card"]
mem.clear()
answer.update(opus={**GOOD, "kind": "question", "quotes": ["контекст"], "reply": "Пилот: 1111 BYN за 5 дней."}, critic=True)
assert not replier.draft(dict(T), ctx, "b", "q")["auto"]
answer.update(opus={**GOOD, "reply": "Да, сделаю за полчаса и пришлю.", "quotes": ["для тестов и стажировок — сразу"]}, critic=True)
c = replier.draft(dict(T), ctx, "b", "q")  # после карточки с пилотом следующий обычный ответ идёт как обычно
assert c["auto"] and "handoff" not in mem, c["why_card"]
mem.clear(); prompts.clear()
answer.update(opus={**GOOD, "reply": "Да, сделаю за полчаса и пришлю.", "quotes": ["контекст"]}, critic=True)
c = replier.draft(dict(T), "контекст", "b", "q")
assert c["auto"] and not replier.PILOT.search(c["reply"])  # короткое тестовое: пилот не предлагаем, отвечаем как раньше
replier.ask = ask
print("ok")

# 05.12: старое сообщение работодателя сами не отвечаем, отдаём карточкой (01.12 ответили на приглашение от 26.08, 97 дней)
def _t(days):
    return (replier.datetime.datetime.now() - replier.datetime.timedelta(days=days)).strftime("%Y-%m-%dT%H:%M")
assert replier.stale([{"mine": False, "text": "приходите", "time": _t(97)}]) is True
assert replier.stale([{"mine": False, "text": "приходите", "time": _t(2)}]) is False
assert replier.stale([{"mine": False, "text": "приходите", "time": ""}]) is False
assert replier.stale([{"mine": True, "text": "наш ответ", "time": _t(96)}, {"mine": False, "text": "старое", "time": _t(97)}]) is True  # смотрим на последнее слово работодателя
print("ok stale")

# 14.12: Глеб отвечает работодателям на rabota.by сам. Чат без префикса: ни отправки, ни кнопки; карточка только на приглашение, тестовое, анкету, оффер, время созвона
replier.RABOTA_AUTO = False
sent = []
replier.send = lambda d: sent.append(d)
real_make2 = replier.make
replier.holding = lambda c: True
mem.clear(); posted.clear()
answer.update(opus={**GOOD}, critic=True)
c = replier.draft(dict(T), "контекст", "b", "q")                             # обычный вопрос в чате rabota.by
assert not c["auto"] and not posted and "autos" not in mem, (c, posted)       # ни карточки, ни автоответа
for kw in ({"kind": "invite"}, {"kind": "test"}, {"kind": "form"}, {"kind": "offer"}, {"meeting": "2026-12-20T15:00+03:00"}):
    mem.clear(); posted.clear()
    answer.update(opus={**GOOD, **kw}, critic=True)
    c = replier.draft(dict(T), "контекст", "b", "q")
    assert not c["auto"] and [p for p, _ in posted] == ["/chat/draft"] and posted[0][1]["reply"], (kw, posted)  # карточка с черновиком, не отправка
mem.clear(); posted.clear()
answer.update(opus={**GOOD}, critic=True)
c = replier.draft(dict(T), "контекст", "b", "q", invited=True)               # отклик в статусе приглашения: карточка
assert not c["auto"] and [p for p, _ in posted] == ["/chat/draft"]
mem.clear(); posted.clear()
c = replier.draft({**T, "chat": "mail7"}, "контекст", "b", "q")              # почта: как раньше, сам
assert c["auto"] and [p for p, _ in posted] == ["/chat/draft"] and mem["autos"] == {"mail7": 1}
mem.clear(); posted.clear()
c = replier.draft({**T, "chat": "tg7"}, "контекст", "b", "q")                # Telegram: как раньше
assert c["auto"] and [p for p, _ in posted] == ["/chat/draft"]
# make() для rabota.by не зовёт send, даже если бы карточка была auto
mem.clear(); posted.clear(); sent.clear()
replier.run_apply = lambda *a, **k: {"ok": True, "messages": [{"mine": False, "text": "Вы работаете удалённо?", "id": "m1", "time": "2026-12-14T10:00"}], "buttons": [], "can_write": ""}
real_make2(dict(T))
assert not sent and not posted, (sent, posted)  # молчим: ни отправки, ни карточки
print("ok rabota 14.12")
