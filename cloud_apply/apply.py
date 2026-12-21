"""Отклик на вакансию rabota.by через настоящий браузер с сохранённым входом.

login                              открыть окно, ты входишь в rabota.by сам, вход сохраняется в browser-profile/
check                              проверить, что вход ещё жив
apply VACANCY_ID "РЕЗЮМЕ" LETTER   откликнуться выбранным резюме (часть названия) с письмом из файла LETTER
probe VACANCY_ID                   открыть окно отклика и ничего не отправлять (отладка)
responses                          состояние всех откликов (приглашения, отказы, новые сообщения)
chat CHAT_ID                       переписка по отклику (последние 15 сообщений)
say CHAT_ID FILE                   отправить в чат текст из FILE (только по просьбе Глеба) и дождаться ответа
click CHAT_ID "КНОПКА"             нажать кнопку бота работодателя в чате (например «Да»)
raise                              поднять в поиске все резюме, у которых кнопка уже доступна
Печатает одну строку JSON с результатом.
"""
import json, os, re, sys, time
from patchright.sync_api import sync_playwright
import replier  # общий предохранитель: запрещённая тема в тексте людям не уходит (правило проекта)

DIR = os.path.dirname(os.path.abspath(__file__))
PROFILE = os.path.join(DIR, "browser-profile")
BASE = "https://rabota.by"


# 23.11 БОФТ получил письмо с «[МОДЕЛЬ]» и «[ЧИСЛО]»: модель оставила дырки под факты, которых нет в резюме
PLACEHOLDER = re.compile(r"\[[A-ZА-ЯЁ_ ]{3,}\]|\{[a-zа-яё_]+\}|<[A-ZА-ЯЁ_ ]{3,}>|XXX|ХХХ")


def launch(pw, visible):
    # профиль общий у сторожа, облачной синхронизации и ручных команд: если занят, ждём, а не падаем
    for attempt in range(12):
        try:
            return _launch(pw, visible)
        except Exception as e:
            if "ProcessSingleton" not in str(e) and "SingletonLock" not in str(e) or attempt == 11:
                raise
            time.sleep(10)


def _launch(pw, visible):
    # в облаке (GitHub Actions) вход берётся из файла сессии, выгруженного с мака
    state = os.environ.get("RABOTA_STATE_FILE")
    if state:
        browser = pw.chromium.launch(headless=True, args=["--lang=ru-RU"])
        ctx = browser.new_context(storage_state=state, locale="ru-RU", timezone_id="Europe/Minsk",
                                  viewport={"width": 1280, "height": 900})
        ctx.close_browser = browser.close
        return ctx
    # внутри песочницы Claude прямой выход закрыт: браузер идёт через локальный xray, а тот пускает rabota.by
    # напрямую с домашнего IP (как у демона). Демон (launchd) песочницы не знает и ходит напрямую, как раньше.
    proxy = {"server": "http://127.0.0.1:12334"} if os.environ.get("CLAUDE_NET_JAILED") else None
    # visible only for login; otherwise headless so no window ever steals focus
    if not visible:
        return pw.chromium.launch_persistent_context(PROFILE, headless=True, channel="chromium", locale="ru-RU",
                                                     timezone_id="Europe/Minsk", viewport={"width": 1280, "height": 900},
                                                     args=["--lang=ru-RU"], proxy=proxy)
    return pw.chromium.launch_persistent_context(PROFILE, headless=False, channel="chromium", no_viewport=True,
                                                 locale="ru-RU", timezone_id="Europe/Minsk",
                                                 args=["--lang=ru-RU", "--window-size=1280,900"], proxy=proxy)


SESSION = os.path.join(DIR, ".session.json")  # 22.12: копия кук входа на маке (права 600, в git не идёт)


def _in(ctx):
    """True/False = вошли или нет. Заглушка защиты или сбой сервера это не «вышли»: пробуем ещё, потом исключение."""
    for i in range(3):
        r = ctx.request.get(f"{BASE}/applicant/resumes", max_redirects=5)
        t = r.text()  # 18.12: у нового аккаунта без резюме нет «Мои резюме», поэтому смотрим на просьбу войти
        if "account/login" in r.url or "войдите в профиль" in t:
            return False
        if r.ok:
            return True
        time.sleep(3 * (i + 1))
    raise RuntimeError(f"rabota.by не ответил: HTTP {r.status}")


def logged_in(ctx):
    """Вход жив? На маке: жив — обновляем копию кук; нет — один раз возвращаем вход из копии."""
    ok = _in(ctx)
    if os.environ.get("RABOTA_STATE_FILE"):  # облако живёт на своей выгрузке
        return ok
    try:
        if not ok and os.path.exists(SESSION):
            ctx.add_cookies(json.load(open(SESSION))["cookies"])
            ok = _in(ctx)
            print("вход: копия кук", "помогла" if ok else "не помогла, сессию погасил сайт", file=sys.stderr)
        if ok and (not os.path.exists(SESSION) or time.time() - os.path.getmtime(SESSION) > 6 * 3600):
            tmp = SESSION + ".tmp"
            with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
                json.dump(ctx.storage_state(), f)
            os.replace(tmp, SESSION)
    except (OSError, ValueError, KeyError) as e:  # копия не должна ронять отклик
        print("вход: копия кук", type(e).__name__, file=sys.stderr)
    return ok


def out(**kw):
    print(json.dumps(kw, ensure_ascii=False), flush=True)


def login():
    with sync_playwright() as pw:
        ctx = launch(pw, True)
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        page.goto(f"{BASE}/account/login")
        for _ in range(200):  # до 10 минут ждём, пока войдёшь
            time.sleep(3)
            try:
                if logged_in(ctx):
                    out(ok=True, msg="вход сохранён")
                    break
            except Exception:
                pass
        else:
            out(ok=False, msg="не дождался входа")
        ctx.close()


def check():
    with sync_playwright() as pw:
        ctx = launch(pw, False)
        out(ok=logged_in(ctx))
        ctx.close()


def open_popup(page, vid):
    page.goto(f"{BASE}/vacancy/{vid}", wait_until="domcontentloaded")
    page.wait_for_timeout(1500)
    body = page.inner_text("body")
    if "Вы откликнулись" in body:
        return "already"
    btn = page.locator('[data-qa="vacancy-response-link-top"]').first
    if not btn.count():
        return "no_button"
    btn.click()
    page.wait_for_timeout(2500)
    # вакансия в другой стране (РФ): сторож берёт оттуда только удалёнку, так что подтверждаем
    confirm = page.locator('[data-qa="relocation-warning-confirm"]')
    if confirm.count() and confirm.first.is_visible():
        confirm.first.click()
        page.wait_for_timeout(2500)
    if "/applicant/vacancy_response" in page.url:  # отдельная страница: тест или вопросы работодателя
        return "questions"
    return "popup"


def choose_resume(page, title):
    titles = page.locator('[data-qa="resume-title"]')
    if titles.first.inner_text().strip() == title:
        return True
    titles.first.click()
    page.wait_for_timeout(1500)
    for i in range(1, titles.count()):
        t = titles.nth(i)
        if t.is_visible() and t.inner_text().strip() == title:
            t.click()
            page.wait_for_timeout(1500)
            break
    return page.locator('[data-qa="resume-title"]').first.inner_text().strip() == title


READ_Q = """() => [...document.querySelectorAll('[data-qa="task-body"]')].map((t, i) => {
  const ins = [...t.querySelectorAll('input,textarea,select')].filter(e => e.type !== 'hidden');
  const ch = ins.filter(e => e.type === 'radio' || e.type === 'checkbox');
  return {n: i + 1, q: ((t.querySelector('[data-qa="task-question"]') || {}).innerText || '').trim(),
    kind: ch.length ? (ch[0].type === 'radio' ? 'one' : 'many') : ins.length === 1 && ins[0].tagName === 'TEXTAREA' ? 'text' : 'other',
    name: (ch[0] || ins[0] || {}).name || '',
    options: ch.map(e => ({value: e.value, label: ((e.closest('label') || {}).innerText || '').trim()}))};
})"""


def fill_questions(page, qs, answers):
    """22.12: ответы на вопросы работодателя в форме отклика. answers: {"номер": {"text": ...} или {"options": [value]}}. Возвращает причину отказа или ''."""
    for q in qs:
        a = answers.get(str(q["n"])) or {}
        body = page.locator('[data-qa="task-body"]').nth(q["n"] - 1)
        picks, text = a.get("options") or [], (a.get("text") or "").strip()
        if q["kind"] == "text":
            if not text:
                return "question_not_filled"
        elif q["kind"] in ("one", "many"):
            known = {o["value"] for o in q["options"]}
            if not picks or not set(picks) <= known or (q["kind"] == "one" and len(picks) != 1) or ("open" in picks and not text):
                return "question_not_filled"
            for x in picks:
                box = body.locator(f'input[value="{x}"]')
                box.check(force=True)
                if not box.is_checked():
                    return "question_not_filled"
        else:
            return "question_unknown_kind"
        if q["kind"] == "text" or "open" in picks:
            area = body.locator("textarea").first
            area.fill(text)
            if area.input_value().strip() != text:
                return "question_not_filled"
    return ""


def apply(vid, resume, letter, dry=False, manual=False, answers=None):
    if replier.stop_text(letter or "", f"письмо {vid}"):
        return out(ok=False, reason="letter_has_mnist")
    with sync_playwright() as pw:
        ctx = launch(pw, manual)
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        try:
            if not logged_in(ctx):
                return out(ok=False, reason="not_logged_in")
            state = open_popup(page, vid)
            qs = []
            if state == "questions":
                page.wait_for_timeout(1000)
                qs = page.evaluate(READ_Q)
                if not qs or answers is None:  # без ответов отдаём сами вопросы: ответы готовит questions.py
                    intro = page.locator('[data-qa="test-description"]')
                    return out(ok=False, reason="questions", questions=qs, intro=intro.first.inner_text()[:1500] if intro.count() else "")
                if [q["q"] for q in qs] != answers.get("q"):  # работодатель поменял вопросы, пока писались ответы
                    return out(ok=False, reason="questions_changed")
            elif state != "popup":
                return out(ok=False, reason=state)
            if page.locator('[data-qa="hidden-resume-warning"]').is_visible():
                return out(ok=False, reason="resume_hidden_for_employer")
            if resume and not choose_resume(page, resume):
                return out(ok=False, reason="resume_not_found")
            # когда письмо необязательное, поле прячется за кнопкой «Добавить сопроводительное»
            for qa in ("add-cover-letter", "vacancy-response-letter-toggle"):
                toggle = page.locator(f'[data-qa="{qa}"]')
                if toggle.count() and toggle.first.is_visible():
                    toggle.first.click()
                    page.wait_for_timeout(800)
                    break
            box = page.locator('[data-qa="vacancy-response-popup-form-letter-input"]')
            if not letter or not letter.strip():
                return out(ok=False, reason="no_letter_text")
            if PLACEHOLDER.search(letter):
                return out(ok=False, reason="letter_has_placeholder")
            if not box.count() or not box.first.is_visible():
                return out(ok=False, reason="no_letter_field")
            box.first.click()
            box.first.fill(letter)
            # без письма не отправляем никогда: проверяем, что текст реально в поле
            if box.first.input_value().strip()[:50] != letter.strip()[:50]:
                return out(ok=False, reason="letter_not_filled")
            submit = page.locator('[data-qa="vacancy-response-submit-popup"]')
            if not submit.count():
                return out(ok=False, reason="no_submit")
            if qs:
                bad = fill_questions(page, qs, answers)
                if bad:
                    return out(ok=False, reason=bad)
            if dry:
                if qs:
                    page.screenshot(path=os.path.join(DIR, "questions-dry.png"), full_page=True)
                return out(ok=True, reason="dry_run", letter_chars=len(box.first.input_value()))
            if manual:
                # капча: всё заполнено, «Откликнуться» и капчу жмёт Глеб сам в открытом окне. Ждём до 15 минут
                page.bring_to_front()
                deadline = time.time() + 900
                while time.time() < deadline:
                    try:
                        with page.expect_response(lambda r: "/applicant/vacancy_response/popup" in r.url
                                                  and r.request.method == "POST", timeout=30000) as resp:
                            pass
                        if resp.value.json().get("success") == "true":
                            return out(ok=True, reason="", label="manual", letter_sent=True)
                    except Exception:
                        if "Вы откликнулись" in page.inner_text("body"):
                            return out(ok=True, reason="", label="manual", letter_sent=True)
                return out(ok=False, reason="manual_timeout")
            if qs:  # страница с вопросами: форма может уйти и переходом, поэтому итог проверяем по самой вакансии
                with page.expect_response(lambda r: "/applicant/vacancy_response" in r.url
                                          and r.request.method == "POST", timeout=20000) as resp:
                    submit.first.click()
                try:
                    data = resp.value.json()
                except Exception:
                    data = {}
                if not (data.get("hhcaptcha") or {}).get("isBot"):
                    page.wait_for_timeout(3000)
                    page.goto(f"{BASE}/vacancy/{vid}", wait_until="domcontentloaded")
                    page.wait_for_timeout(1500)
                    sent = "Вы откликнулись" in page.inner_text("body")
                    return out(ok=sent, reason="" if sent else "questions_unconfirmed: " + str(data.get("error") or resp.value.status)[:100],
                               label="questions", letter_sent=sent)
                return out(ok=False, reason="captcha")
            with page.expect_response(lambda r: "/applicant/vacancy_response/popup" in r.url
                                      and r.request.method == "POST", timeout=20000) as resp:
                submit.first.click()
            data = resp.value.json()
            label = data.get("response_label") or ""
            reason = str(data.get("error") or "")
            if (data.get("hhcaptcha") or {}).get("isBot"):  # 15.12 Глеб: капчу (русские буквы) решаем сами, до 3 попыток
                data = solve_captcha(page, submit) or data
                label = data.get("response_label") or ""
                reason = str(data.get("error") or "")
            if (data.get("hhcaptcha") or {}).get("isBot"):  # не вышло: пауза и очередь, как раньше
                reason = "captcha"
            elif data.get("success") != "true" and not reason:  # пустой отказ сервера: часто вакансию уже сняли
                page_html = ctx.request.get(f"{BASE}/vacancy/{vid}").text()
                reason = "archived" if '"status":{"archived":true' in page_html else "unknown: " + json.dumps(data, ensure_ascii=False)[:250]
            out(ok=data.get("success") == "true", reason=reason, label=label,
                letter_sent="without-letter" not in label)
        except Exception as e:
            out(ok=False, reason=f"error: {e}"[:300])
        finally:
            ctx.close()


CAPTCHA_IMG = ['[data-qa="account-captcha-picture"]', 'img[src*="captcha"]']
CAPTCHA_INPUT = ['[data-qa="account-captcha-input"]', 'input[name="captchaText"]', 'input[name*="aptcha"]']


def first_visible(page, sels):
    for sel in sels:
        loc = page.locator(sel)
        if loc.count() and loc.first.is_visible():
            return loc.first
    return None


def read_captcha(png):
    """Буквы с картинки капчи: macOS Vision (code/ocr, исходник ocr.swift; Claude капчу читать отказывается). Пустая строка, если не вышло."""
    ocr = os.path.join(DIR, "ocr")
    if not os.path.exists(ocr):  # облако (Linux): распознавать нечем, капча уходит в паузу, как раньше
        return ""
    import subprocess
    try:
        raw = subprocess.run([ocr, png], capture_output=True, text=True, timeout=30).stdout
    except Exception as e:
        print(f"captcha: ocr {e}"[:200], file=sys.stderr)
        return ""
    return re.sub(r"[^0-9A-Za-zА-Яа-яЁё]", "", raw)


def wait_answer(png):
    """Капчу читает агент (Claude Code в чате с Глебом): ждём captcha-answer.txt до 5 мин, только если есть флаг captcha-human."""
    flag, ans = os.path.join(DIR, "captcha-human"), os.path.join(DIR, "captcha-answer.txt")
    if not os.path.exists(flag):
        return ""
    if os.path.exists(ans):
        os.remove(ans)
    open(os.path.join(DIR, "captcha-wait"), "w").write(png)
    deadline = time.time() + 300
    while time.time() < deadline:
        if os.path.exists(ans):
            t = open(ans).read().strip()
            os.remove(ans)
            os.remove(os.path.join(DIR, "captcha-wait"))
            return t
        time.sleep(1)
    os.remove(os.path.join(DIR, "captcha-wait"))
    return ""


def solve_captcha(page, submit, tries=3):
    """Ответ сервера после верно введённой капчи или None. Нет картинки: снимок страницы в captcha-probe.* для разбора."""
    png = os.path.join(DIR, "captcha.png")
    for _ in range(tries):
        page.wait_for_timeout(2000)
        img, box = first_visible(page, CAPTCHA_IMG), first_visible(page, CAPTCHA_INPUT)
        if not img or not box:
            page.screenshot(path=os.path.join(DIR, "captcha-probe.png"), full_page=True)
            open(os.path.join(DIR, "captcha-probe.html"), "w").write(page.content())
            return None
        img.screenshot(path=png)
        open(os.path.join(DIR, "captcha-probe.html"), "w").write(page.content())
        text = read_captcha(png) or wait_answer(png)
        if not text:
            return None
        box.fill(text)
        ok_btn = page.locator('[data-qa="modal-footer"] button:visible').last  # своя кнопка у окна капчи
        try:
            with page.expect_response(lambda r: "/applicant/vacancy_response/popup" in r.url
                                      and r.request.method == "POST", timeout=20000) as resp:
                ok_btn.click()
        except Exception:  # окно капчи закрылось без отправки: жмём «Откликнуться» ещё раз
            with page.expect_response(lambda r: "/applicant/vacancy_response/popup" in r.url
                                      and r.request.method == "POST", timeout=20000) as resp:
                submit.first.click()
        data = resp.value.json()
        if not (data.get("hhcaptcha") or {}).get("isBot"):
            return data
    return None


def responses():
    """Состояние всех откликов: приглашения, отказы, новые сообщения."""
    import re, html as h
    with sync_playwright() as pw:
        ctx = launch(pw, False)
        try:
            if not logged_in(ctx):
                return out(ok=False, reason="not_logged_in")
            topics, names = [], {}
            for page_no in range(5):
                r = ctx.request.get(f"{BASE}/applicant/negotiations?page={page_no}")
                m = re.search(r'id="HH-Lux-InitialState"[^>]*>(.*?)</template>', r.text(), re.S)
                d = json.loads(h.unescape(m.group(1)), strict=False)
                for v in (d.get("vacanciesShort") or {}).get("vacanciesList", []):
                    names[v["vacancyId"]] = (v.get("name", ""), (v.get("company") or {}).get("visibleName", ""))
                topics += d["applicantNegotiations"]["topicList"]
                if page_no + 1 >= int(d["applicantNegotiations"].get("pageCount") or 1):
                    break
            # 17.11: отклик на вакансию, которую работодатель убрал в архив, пропадает из /applicant/negotiations, а писать
            # в чат он может (так потерялось сообщение 21:03). Новые сообщения берём из списка чатов: там все чаты, свежие сверху
            last, extra, known = {}, [], {str(t.get("chatId")) for t in topics}
            try:
                cj = ctx.request.get("https://chatik.rabota.by/chatik/api/chats").json()
                res = cj.get("resources") or {}
                for c in (cj.get("chats") or {}).get("items", []):
                    lm, cid = c.get("lastMessage") or {}, str(c.get("id"))
                    if c.get("type") != "NEGOTIATION":
                        continue
                    if str(lm.get("participantId")) != str(c.get("currentParticipantId")) and (lm.get("text") or "").strip():
                        last[cid] = str(lm.get("id"))
                    if cid in known:
                        continue
                    rs = c.get("resources") or {}
                    tid, vid = (rs.get("NEGOTIATION_TOPIC") or ["0"])[0], (rs.get("VACANCY") or ["0"])[0]
                    v, nt = (res.get("vacancies") or {}).get(vid) or {}, (res.get("negotiation_topics") or {}).get(tid) or {}
                    extra.append({"id": int(tid), "vacancyId": int(vid), "lastState": nt.get("currentApplicantState") or "RESPONSE",
                                  "hasNewMessages": bool(c.get("unreadCount")), "chatId": c.get("id"), "viewedByOpponent": True,
                                  "creationTime": ""})
                    names[int(vid)] = (v.get("name", ""), (v.get("company") or {}).get("visibleName") or (v.get("company") or {}).get("name", ""))
            except Exception as e:  # список чатов только дополняет: без него работаем как раньше
                print("chatik", type(e).__name__, file=sys.stderr)
            out(ok=True, topics=[{"id": t["id"], "vacancy": t["vacancyId"], "name": names.get(t["vacancyId"], ("", ""))[0],
                                  "company": names.get(t["vacancyId"], ("", ""))[1], "state": t["lastState"],
                                  "new": t.get("hasNewMessages", False), "msgs": t.get("conversationMessagesCount", 0),
                                  "chat": t.get("chatId"), "viewed": t.get("viewedByOpponent", False),
                                  "created": t.get("creationTime", "")[:16], "last_them": last.get(str(t.get("chatId")), "")}
                                 for t in topics + extra])
        finally:
            ctx.close()


def raise_resumes():
    """Жмёт «Поднять в поиске» у всех резюме, где можно. Остальные показывают «Поднять в ЧЧ:ММ»."""
    import re
    with sync_playwright() as pw:
        ctx = launch(pw, False)
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        try:
            if not logged_in(ctx):
                return out(ok=False, reason="not_logged_in")
            page.goto(f"{BASE}/applicant/resumes", wait_until="domcontentloaded")
            page.wait_for_timeout(8000)
            raised = 0
            # 05.12: сайт сменил вёрстку (data-qa="resume-update-button" пропал), подъём молча не работал с октября: ищем по подписи
            # 14.12: в подписи неразрывный пробел («Поднять в\xa0поиске»), а locator("visible=true") искал потомков: кнопок всегда 0
            btns = page.locator("a:visible, button:visible").filter(has_text=re.compile(r"^\s*поднять\s+в\s+поиске\s*$", re.I))
            while raised < 8 and btns.count():
                n = btns.count()
                btns.first.click()
                page.wait_for_timeout(2500)
                raised += 1
                if btns.count() >= n:  # нажатие ничего не изменило: не долбим ту же кнопку
                    break
            page.reload(wait_until="domcontentloaded")
            page.wait_for_timeout(6000)
            nxt = sorted(set(re.findall(r"Поднять\s+в\s+(\d\d:\d\d)", page.inner_text("body"))))
            if not raised and not nxt:
                return out(ok=False, reason="raise_not_found")  # ни кнопки, ни времени следующего подъёма: вёрстка снова сменилась
            out(ok=True, raised=raised, next=nxt)
        finally:
            ctx.close()


def stats():
    """Аналитика резюме, только чтение: показы, просмотры и приглашения по видимым резюме. Глеб разрешил 05.12, раз в неделю."""
    import re, html
    with sync_playwright() as pw:
        ctx = launch(pw, False)
        try:
            if not logged_in(ctx):
                return out(ok=False, reason="not_logged_in")
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            page.goto(f"{BASE}/applicant/resumes", wait_until="domcontentloaded")
            page.wait_for_timeout(7000)
            cards = page.locator('[data-qa="resume"]').evaluate_all(
                "els => els.filter(e => !e.innerText.includes('Сделать видимым')).map(e => [(e.querySelector('[data-qa^=\"resume-card-link-\"]') || {dataset: {}}).dataset.qa, (e.querySelector('[data-qa=\"resume-title\"]') || {}).innerText || '']).filter(x => x[0])")
            res = {}
            for qa, title in cards:
                h = qa.removeprefix("resume-card-link-")
                time.sleep(11)
                r = ctx.request.get(f"{BASE}/applicant/resumeview/history?resumeHash={h}")
                if not r.ok or "account/login" in r.url or "captcha" in r.url:
                    return out(ok=False, reason=f"stats {r.status}")  # отказ сайта: без повторов, следующая попытка через неделю
                m = re.search(r'id="HH-Lux-InitialState"[^>]*>(.*?)</template>', r.text(), re.S)
                d = json.loads(html.unescape(m.group(1)), strict=False) if m else {}
                c3 = lambda c: [c["shownCount"], c["viewCount"], c["invitationCount"]]  # показы, просмотры, приглашения
                res[h] = {"title": title.strip(), "weeks": [{"start": w["weekStart"], "me": c3(w["resume"]), "p50": c3(w["resumeByGradeProfessionP50counter"])}
                                                            for w in (d.get("applicantResumeActivity") or {}).get("weeks", [])]}
            out(ok=True, resumes=res)
        finally:
            ctx.close()


def suitable():
    """«Подходящие вакансии» rabota.by для каждого видимого резюме (подбор самого сайта, его видят и работодатели)."""
    import re, html
    with sync_playwright() as pw:
        ctx = launch(pw, False)
        try:
            if not logged_in(ctx):
                return out(ok=False, reason="not_logged_in")
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            page.goto(f"{BASE}/applicant/resumes", wait_until="domcontentloaded")
            page.wait_for_timeout(7000)
            # только видимые резюме: у скрытых и пустых шаблонов на карточке «Сделать видимым»
            hashes = page.locator('[data-qa="resume"]').evaluate_all(
                "els => els.filter(e => !e.innerText.includes('Сделать видимым')).map(e => (e.querySelector('[data-qa^=\"resume-card-link-\"]') || {dataset: {}}).dataset.qa).filter(Boolean)")
            found = {}
            for h in [x.removeprefix("resume-card-link-") for x in hashes]:
                t = ctx.request.get(f"{BASE}/search/vacancy?resume={h}&order_by=publication_time&items_on_page=50").text()
                m = re.search(r'id="HH-Lux-InitialState"[^>]*>(.*?)</template>', t, re.S)
                if m:
                    for v in json.loads(html.unescape(m.group(1)), strict=False)["vacancySearchResult"]["vacancies"]:
                        # только поля для core.norm: целиком выдача не лезет в stdout
                        keep = ("vacancyId", "name", "company", "area", "compensation", "snippet", "publicationTime", "responsesCount", "workExperience",
                                "workingHours", "workFormats", "@responseLetterRequired", "userTestPresent", "civilLawContracts")
                        found[v["vacancyId"]] = {k: v.get(k) for k in keep} | {"vacancyProperties": "HH_ANTIFRAUD" if "HH_ANTIFRAUD" in json.dumps(v.get("vacancyProperties") or {}) else ""}
                time.sleep(2)
            out(ok=True, vacancies=list(found.values()))
        finally:
            ctx.close()


def chat(chat_id):
    """Переписка по отклику: последние сообщения, чьи они и текст."""
    with sync_playwright() as pw:
        ctx = launch(pw, False)
        try:
            r = ctx.request.get(f"https://chatik.rabota.by/chatik/api/chat_data?chatId={chat_id}&do_not_track_session_events=false")
            c = r.json()["chat"]
            me = str(c.get("currentParticipantId"))
            msgs = [{"id": m["id"], "mine": str(m.get("participantId")) == me, "time": m.get("creationTime", "")[:16],
                     "who": (m.get("participantDisplay") or {}).get("name", ""), "bot": (m.get("participantDisplay") or {}).get("isBot", False),
                     "state": (m.get("workflowTransition") or {}).get("applicantState"), "text": m.get("text") or ""}
                    for m in c["messages"]["items"]]
            last = c["messages"]["items"][-1] if c["messages"]["items"] else {}
            buttons = [b.get("text") for b in ((last.get("actions") or {}).get("text_buttons") or []) if b.get("text")]
            out(ok=True, chat=chat_id, can_write=(c.get("writePossibility") or {}).get("name"), messages=msgs[-15:], buttons=buttons)
        finally:
            ctx.close()


def is_mine(new, text):
    """Ушло именно это сообщение: своё и с тем же текстом (пробелы не в счёт). Своё сообщение с другим текстом,
    например написанное руками в ту же минуту, успехом не считается."""
    want = " ".join(text.split())
    return any(m["mine"] and " ".join(m["text"].split()) == want for m in new)


def say(chat_id, path, wait=True, key=None):
    """Отправить сообщение в чат по отклику тем же запросом, что шлёт сайт (chatik/api/send), и подождать ответ.
    17.11: через поле ввода в облаке (сессия из файла) Enter не срабатывал, запрос send не уходил. Прямой запрос одинаков на маке и в облаке,
    idempotencyKey не даёт сайту принять дубль при повторе: replier передаёт один ключ на один ответ (20.11, с Reddit: свежий uuid на каждый повтор дубль не ловил)."""
    import uuid
    text = open(path).read().strip()
    if PLACEHOLDER.search(text):
        return out(ok=False, reason="text_has_placeholder")
    if replier.stop_text(text, f"чат {chat_id}"):
        return out(ok=False, reason="text_has_mnist")
    with sync_playwright() as pw:
        ctx = launch(pw, False)
        try:
            api = f"https://chatik.rabota.by/chatik/api/chat_data?chatId={chat_id}&do_not_track_session_events=false"
            # новые сообщения узнаём по id, а не по числу: API отдаёт не всю историю, и 8 секунд ожидания мало
            # (12.11 «не ушло» при ушедшем ответе, Глеб нажал ещё раз, и работодателю ушёл дубль)
            before = {m["id"] for m in ctx.request.get(api).json()["chat"]["messages"]["items"]}
            xsrf = next((c["value"] for c in ctx.cookies("https://chatik.rabota.by") if c["name"] == "_xsrf"), "")
            r = ctx.request.post("https://chatik.rabota.by/chatik/api/send?hhtmSourceLabel=chat&hhtmSource=chat_hh_page",
                                 data=json.dumps({"chatId": int(chat_id), "idempotencyKey": key or str(uuid.uuid4()), "text": text}, ensure_ascii=False).encode(),
                                 headers={"content-type": "application/json", "x-requested-with": "XMLHttpRequest", "x-xsrftoken": xsrf})
            new = []
            for _ in range(30 if wait else 15 if r.ok else 0):  # ждём своё сообщение и ответ собеседника (для напоминаний только своё)
                time.sleep(2)
                c = ctx.request.get(api).json()["chat"]
                me = str(c.get("currentParticipantId"))
                new = [{"mine": str(m.get("participantId")) == me, "text": m.get("text") or ""}
                       for m in c["messages"]["items"] if m["id"] not in before]
                if is_mine(new, text) and (not wait or not new[-1]["mine"]):
                    break
            ok = is_mine(new, text)
            out(ok=ok, messages=new, why="" if ok else f"send {r.status}: {r.text()[:120]}" if not r.ok else f"сайт принял, но сообщения нет в чате ({len(new)} новых)")
        finally:
            ctx.close()


def click(chat_id, label):
    """Нажать кнопку бота работодателя (анкета «Да/Нет» и т.п.) и убедиться, что ответ ушёл."""
    if replier.stop_text(label, f"кнопка {chat_id}"):
        return out(ok=False, reason="text_has_mnist")
    with sync_playwright() as pw:
        ctx = launch(pw, False)
        try:
            api = f"https://chatik.rabota.by/chatik/api/chat_data?chatId={chat_id}&do_not_track_session_events=false"
            before = {m["id"] for m in ctx.request.get(api).json()["chat"]["messages"]["items"]}
            page = ctx.new_page()
            page.goto(f"{BASE}/chat/{chat_id}", wait_until="domcontentloaded")
            btn = page.get_by_role("button", name=label, exact=True).last
            btn.wait_for(timeout=30000)
            btn.click()
            for _ in range(15):  # ответ кнопкой виден в чате как своё сообщение с её текстом («Да», «НЕТ»)
                page.wait_for_timeout(2000)
                c = ctx.request.get(api).json()["chat"]
                me = str(c.get("currentParticipantId"))
                new = [{"mine": str(m.get("participantId")) == me, "text": m.get("text") or ""}
                       for m in c["messages"]["items"] if m["id"] not in before]
                if is_mine(new, label):
                    break
            out(ok=is_mine(new, label), messages=new)
        finally:
            ctx.close()


def export_state(path):
    """Выгрузить сессию rabota.by (куки) в файл для облачного отклика в GitHub Actions."""
    with sync_playwright() as pw:
        ctx = launch(pw, False)
        try:
            if not logged_in(ctx):
                return out(ok=False, reason="not_logged_in")
            old = os.umask(0o077)
            ctx.storage_state(path=path)
            os.umask(old)
            out(ok=True)
        finally:
            ctx.close()


def probe(vid):
    with sync_playwright() as pw:
        ctx = launch(pw, False)
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        state = open_popup(page, vid)
        qas = page.eval_on_selector_all("[data-qa]", "els => [...new Set(els.filter(e => e.offsetParent).map(e => e.dataset.qa))]")
        out(state=state, url=page.url, qa=[q for q in qas if "response" in q or "resume" in q or "letter" in q])
        ctx.close()


if __name__ == "__main__":
    cmd = sys.argv[1:2]
    if cmd == ["login"]:
        login()
    elif cmd == ["check"]:
        check()
    elif cmd == ["apply"] and len(sys.argv) >= 5:
        rest = sys.argv[5:]
        ans = next((json.load(open(x[10:])) for x in rest if x.startswith("--answers=")), None)
        apply(sys.argv[2], sys.argv[3], open(sys.argv[4]).read(), dry="--dry" in rest, manual="--manual" in rest, answers=ans)
    elif cmd == ["responses"]:
        responses()
    elif cmd == ["chat"] and len(sys.argv) == 3:
        chat(sys.argv[2])
    elif cmd == ["say"] and len(sys.argv) in (4, 5, 6):
        rest = sys.argv[4:]
        say(sys.argv[2], sys.argv[3], wait="--nowait" not in rest, key=next((a[6:] for a in rest if a.startswith("--key=")), None))
    elif cmd == ["click"] and len(sys.argv) == 4:
        click(sys.argv[2], sys.argv[3])
    elif cmd == ["export-state"] and len(sys.argv) == 3:
        export_state(sys.argv[2])
    elif cmd == ["suitable"]:
        suitable()
    elif cmd == ["raise"]:
        raise_resumes()
    elif cmd == ["stats"]:
        stats()
    elif cmd == ["probe"] and len(sys.argv) == 3:
        probe(sys.argv[2])
    else:
        print(__doc__)
