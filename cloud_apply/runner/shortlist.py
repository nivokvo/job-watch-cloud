"""Final Gemini review. No access to applications, personal files or credentials."""
import re

RULES = """
Финальный отбор до дорогой проверки. Оцени вакансию независимо по полным обязанностям.
Рекомендуй лишь если можешь обосновать, что кандидату стоит пройти собеседование.
a=8..10: ядро работы совпадает с навыками кандидата, студент может начать сейчас.
Прикладная аналитика, разработка, тесты, интеграции, обработка данных, разметка
и автоматизация процессов подходят и под нетехническим названием. Одного упоминания ИИ
или таблиц недостаточно. Опыт как плюс и необязательные годы в тегах не препятствие.
b=8..10: повторяемый вход, чёткие правила, проверяемый результат, можно безопасно
автоматизировать >=80% общего времени. Считай общение, согласования и ручную часть.
Проверь график, возможность удалёнки из Беларуси или совместимого с учёбой гибрида в Минске, обязательные навыки и оплату.
Явные условия в тексте важнее тегов. Гибкость и частичная занятость подходят.
Проектные задачи подходят в рамках трудоустройства или работы в команде, а не как предложение коммерческого заказа. Не считай удалёнку автоматически гибким графиком. Для полной смены без гибкости,
явно неподтверждённого обязательного опыта, звонков весь день, разового заказа, неоплачиваемого труда или
недоступности из Беларуси поставь соответствующий block. Не выдумывай препятствий.
Для подходящей вакансии evidence — дословная цитата КОНКРЕТНОЙ задачи, 10–150 символов.
Если обязательна анкета, специальный ответ, ссылка, код или внешний контакт ПРИ отклике,
поставь action=manual. Интервью или тест после отклика сами по себе не требуют этого.
action=final только для сильного соответствия А ИЛИ Б. Иначе action=skip.
"""

def grounded(v, r):
    norm=lambda s: " ".join(re.findall(r"\w+",s.casefold().replace("ё","е")))
    quote=norm(r["evidence"])
    body=norm(v.get("desc") or "")
    if 10<=len(quote)<=160 and quote in body:
        return True
    # Some responses include an ellipsis. Keep only a contiguous, verifiable span.
    words=quote.split()
    return any(len(part)>=26 and part in body for part in
               (" ".join(words[i:i+5]) for i in range(len(words)-4)))


def custom_response(v):
    # Same mandatory application instructions as the final letter validator.
    return bool(re.search(
        r"в сопроводительн|отклик\w* (?:укаж|напиш|прилож)|вместе с откликом|"
        r"как откликнуться[\s.:–—-]*(?:расскаж|напиш|пришл)|отклики без ответов",
        " ".join((v.get("desc") or "").split()),re.I))


def route(v, r, second=False):
    if custom_response(v) or r["action"]=="manual":
        if r["block"]!="none" or not all(r[k] for k in ("access_ok","skills_ok","time_ok")):
            return "uncertain" if not second and (strong(v) or v.get("_gate_fit",0)>=.75) else "screen_no"
        return "review_needed"
    if not grounded(v,r):
        return "review_needed" if second else "uncertain"
    g=v.get("_gemini") or {}
    prior=v.get("_prior_score") or 0
    signal=strong(v) or prior>=6 or v.get("_gate_fit",0)>=0.75
    if r["block"]!="none" or not all(r[k] for k in ("access_ok","skills_ok","time_ok")):
        if signal and not second:
            return "uncertain"
        return "review_needed" if prior>=7 else "screen_no"
    score=v.get("_gate_fit",0)
    # A weak Decision signal is not a veto. Two text judgements may independently
    # substantiate a specialist role or a repeatable workflow outside IT.
    if r.get("process") and r["action"]=="final" and (strong(v) or r["a"]>=8):
        return "gpt"
    a=r["a"]>=8
    b=r["b"]>=8 and r["auto"]>=80
    first=v.get("_check1",{})
    same_a=a and (g.get("a",0)>=8 or first.get("a",0)>=8)
    same_b=b and any(x.get("b",0)>=8 and x.get("auto",0)>=80 for x in (g,first))
    if r["action"]=="final" and (a or b):
        if score>=0.72 or prior>=7 or ((same_a or same_b) and
                (score>=0.35 or r["a"]>=9 or (r["b"]>=9 and r["auto"]>=90))):
            return "gpt"
        return "review_needed" if second else "uncertain"
    if signal and not second:
        return "uncertain"
    if second and r["action"]=="final" and (score>=0.75 or prior>=7) and r["a"]>=6:
        return "gpt"
    if second and prior>=7:
        # A previous approval failed on letter grounding or popularity, not suitability.
        if v.get("_prior_reason") in ("unverified","age_or_demand") and max(r["a"],r["b"])>=6:
            return "gpt"
        return "review_needed"
    return "screen_no"


def strong(v):
    g=v.get("_gemini") or {}
    return any(a>=8 or (b>=8 and auto>=80) for a,b,auto in
               [(g.get("a",0),g.get("b",0),g.get("auto",0)),(g.get("review") or [0,0,0])[:3]])

AUDIT = """
process=true только если сама ЦЕЛЬ найма — перестроить и автоматизировать
процессы или разработать интеграции. Даже при названии руководитель проекта
и координации коллег это направление A. Если конкретный обязательный стаж подтверждён или не требуется
и остальные условия выполнены, ставь action=final. В evidence цитируй цель,
а не координацию. Просто работать в готовой системе не означает process=true.
Проверь, что кандидат реально сможет здесь работать. Не оценивай просто близость сферы.
Ответь отдельно на вопросы с опорой на текст:
time_ok=true, если в описании или тегах есть совместимый режим (гибкий, проектная
нагрузка без смен, частичная занятость, свободные часы, стажировка с учёбой,
работа по результату) и нет несовместимых обязательных часов. Восемь часов с
фиксированным присутствием или полный день без гибкости означают false.
skills_ok=true, если конкретные обязательные навыки и стаж подтверждены профилем.
Общий коммерческий опыт есть, но не подменяет редкую квалификацию, конкретную технологию
или обязательный узкопрофильный стаж. Если конкретное обязательное требование не подтверждено,
skills_ok=false; желательное не значит обязательное. Заголовок middle/senior и общий тег стажа
сами по себе не означают, что навыков недостаёт.
access_ok=true, если из Беларуси можно работать удалённо или в гибридном режиме в Минске,
нет обязательной релокации, гражданства другой страны или прямого запрета. Не требуй упоминания Беларуси или REMOTE в тегах, если фактическое описание совместимо.
Если проверяемые задачи по сбору данных, QA, разметке, автоматизации, обработке
заявок или аналитике составляют ядро работы, это профильное A даже у помощника.
Не завышай B за саму возможность использовать ИИ, посчитай всё рабочее время.
В action учти требования к сопроводительному в конце текста.
"""
