import json, os, re, sys, time
from patchright.sync_api import sync_playwright
DIR = os.path.dirname(os.path.abspath(__file__))
PROFILE = os.path.join(DIR, "browser-profile")
BASE = "https://rabota.by"
PLACEHOLDER = re.compile(r"\[[A-ZА-ЯЁ_ ]{3,}\]|\{[a-zа-яё_]+\}|<[A-ZА-ЯЁ_ ]{3,}>|XXX|ХХХ")

def profile_status(ctx):
    """Проверка по видимой странице, без повторов и восстановления сессии из файла."""
    page = ctx.new_page()
    try:
        response = page.goto(f"{BASE}/applicant/resumes", wait_until="domcontentloaded", timeout=30000)
        if not page.url.startswith(BASE + "/"):
            return "unexpected_host"
        status = response.status if response else 0
        if status not in (200, 403):
            return f"http_{status}"
        text = " ".join(page.inner_text("body").casefold().split())
        if "капч" in text or "я не робот" in text or "подтвердите, что вы" in text:
            return "captcha"
        # rabota.by показывает форму авторизации и на 403 /applicant/resumes.
        if ("войдите в профиль для поиска работы" in text
                or (status == 200 and ("account/login" in page.url or "войдите в профиль" in text))):
            return "not_logged_in"
        if status != 200:
            return f"http_{status}"
        # После входа сайт открывает новый раздел профиля. Карточки рисуются после DOMContentLoaded.
        def profile_url():
            path = page.url.split("?", 1)[0].split("#", 1)[0].rstrip("/")
            return path in (BASE + "/applicant/resumes", BASE + "/applicant/profile/me")

        if not profile_url():
            return "unexpected_path"
        for attempt in range(13):
            if attempt:
                page.wait_for_timeout(500)
                text = " ".join(page.inner_text("body").casefold().split())
            if not profile_url():
                return "unexpected_path"
            if "мои резюме" in text and "python-разработчик" in text:
                return "ready"
        return "unconfirmed"
    finally:
        page.close()

def out(**kw):
    print(json.dumps(kw, ensure_ascii=False), flush=True)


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


def visible_unsent_popup(page, vid):
    titles = page.locator('[data-qa="resume-title"]')
    form = page.locator('[data-qa="vacancy-response-submit-popup"]')
    url = page.url.split("?", 1)[0].split("#", 1)[0].rstrip("/")
    return (url == f"{BASE}/vacancy/{vid}"
            and titles.count() and titles.first.is_visible()
            and form.count() and form.first.is_visible()
            and "Вы откликнулись" not in page.inner_text("body"))


def hidden_resume_result(page, vid, resume, writes):
    """Only attest the exact vacancy and selected resume in an unsent popup.

    Keep the old conservative result if any potentially mutating request has
    occurred on this page, or the form/resume cannot be corroborated.
    """
    result = dict(ok=False, reason="resume_hidden_for_employer")
    if (not writes and visible_unsent_popup(page, vid)
            and page.locator('[data-qa="resume-title"]').first.inner_text().strip() == resume
            and page.locator('[data-qa="hidden-resume-warning"]').is_visible()):
        result["pre_submit"] = {"proof": "hidden_warning_no_write_v1",
                                "vacancy": str(vid), "resume": resume}
    return result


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

def open_context(pw):
    browser=pw.chromium.launch(headless=True,args=["--lang=ru-RU"])
    return browser.new_context(storage_state="login.json",locale="ru-RU",timezone_id="Europe/Minsk",
                               viewport={"width":1280,"height":900})


def check():
    with sync_playwright() as pw:
        ctx=open_context(pw)
        try:
            status=profile_status(ctx)
            if status=="ready":
                ctx.storage_state(path="login.json")
            return status
        finally:
            ctx.close()


def apply(vid, resume, letter):
    import applications, candidate
    if not applications.live() or resume not in candidate.RESUMES or not (candidate.valid_letter(letter) or candidate.reviewed_letter(vid,letter,resume)):
        return out(ok=False, reason="policy")
    if re.search(r"mnist|digit recognition network",letter,re.I):
        return out(ok=False,reason="policy")
    with sync_playwright() as pw:
        ctx=open_context(pw)
        page=ctx.new_page()
        try:
            status=profile_status(ctx)
            if status!="ready":
                return out(ok=False,reason=status)
            # Passive observation only. Do not visit settings or alter visibility.
            writes = []
            def observe(request):
                if request.method.upper() not in ("GET", "HEAD", "OPTIONS"):
                    writes.append(True)
            page.on("request", observe)
            state=open_popup(page,vid)
            if state!="popup":
                return out(ok=False,reason=state)
            if page.locator('[data-qa="hidden-resume-warning"]').is_visible():
                result = hidden_resume_result(page, vid, resume, writes)
                if ("pre_submit" in result or writes or not visible_unsent_popup(page, vid)):
                    return out(**result)
                # The default may be another resume (e.g. CRM); select only the
                # explicitly requested resume in the existing unsent form.
                # A warning at entry never authorizes pressing the submit button.
                if not choose_resume(page, resume) or writes:
                    return out(**result)
                return out(**hidden_resume_result(page, vid, resume, writes))
            if resume and not choose_resume(page, resume):
                return out(ok=False, reason="resume_not_found")
            # The chosen resume may have a different visibility restriction.
            if page.locator('[data-qa="hidden-resume-warning"]').is_visible():
                return out(**hidden_resume_result(page, vid, resume, writes))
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
            if box.first.input_value() != letter:
                return out(ok=False, reason="letter_not_filled")
            submit = page.locator('[data-qa="vacancy-response-submit-popup"]')
            if not submit.count():
                return out(ok=False, reason="no_submit")
            if not applications.live() or box.first.input_value()!=letter:
                return out(ok=False,reason="policy")
            with page.expect_response(lambda r: "/applicant/vacancy_response/popup" in r.url
                                      and r.request.method == "POST", timeout=20000) as resp:
                submit.first.click()
            data = resp.value.json()
            label = data.get("response_label") or ""
            reason = str(data.get("error") or "")
            if (data.get("hhcaptcha") or {}).get("isBot"):
                return out(ok=False, reason="captcha")
            elif data.get("success") != "true" and not reason:  # пустой отказ сервера: часто вакансию уже сняли
                page_html = ctx.request.get(f"{BASE}/vacancy/{vid}").text()
                reason = "archived" if '"status":{"archived":true' in page_html else "unknown: " + json.dumps(data, ensure_ascii=False)[:250]
            out(ok=data.get("success") == "true", reason=reason, label=label,
                letter_sent="without-letter" not in label)
        except Exception:
            return out(ok=False,reason="unconfirmed")
        finally:
            ctx.close()


if __name__=="__main__" and len(sys.argv)==4 and sys.argv[1].isdecimal():
    apply(sys.argv[1],sys.argv[2],open(sys.argv[3]).read())
