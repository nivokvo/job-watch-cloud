"""Облачный цикл откликов: python3 test_run.py. Воркер, Opus и браузер подменены."""
import os, sys
os.environ.setdefault("ROUTINE_KEY", "x")
sys.argv = ["run.py"]
import run

applied, verdict = [], []
replies = iter([{"ok": True}, {"ok": False, "reason": "captcha"}, {"ok": True}])
queue = [{"id": i, "name": "v", "sal": ""} for i in (1, 2, 3, 4)]


def curl(path, body=None):
    if path == "/queue":
        return [dict(v, manager="Анна") for v in queue]
    if path == "/cloudstat":
        return {"applied_today": 0, "mac_today": 0}
    verdict.append(body)
    return {"done": []}


run.curl, run.time.sleep = curl, lambda s: None
run.score = lambda vs: {v["id"]: {"score": 9, "letter": "письмо", "resume": run.RESUMES[0]} for v in vs}
run.apply = lambda v, sc: applied.append(v["id"]) or next(replies)
run.main()
assert applied == [1, 2], applied                                    # после капчи дальше не откликаемся
assert len(verdict) == 2 and [r["applied"] for v in verdict for r in v] == [True, False]  # вердикт по каждой сразу, остальные ждут следующего прогона
assert verdict[1][0]["apply_reason"] == "captcha"

applied.clear(), verdict.clear()
replies = iter([{"ok": True}] * 9)
run.CLOUD_PER_DAY = 3
run.main()
assert applied == [1, 2, 3], applied                                 # дневной лимит облака
assert [r for v in verdict for r in v][3]["apply_reason"] == "дневной лимит облачных откликов"

applied.clear(), verdict.clear()                                       # время прогона кончилось: новых откликов не начинаем
replies = iter([{"ok": True}] * 9)
run.CLOUD_PER_DAY, run.BUDGET = 7, -1
run.main()
assert applied == [] and {r["apply_reason"] for v in verdict for r in v} == {"прогон кончился по времени"}
run.BUDGET = 35 * 60

# 04.12: Opus отдал 7+ без письма (gh 27.11, оценки 8 и 9): просим письмо ещё раз и не теряем отклик
applied.clear(), verdict.clear()
calls = []
def two_step(vs):
    calls.append([v["id"] for v in vs])
    return {v["id"]: ({"score": 9, "resume": run.RESUMES[0]} if len(calls) == 1 else
                      {"score": 9, "letter": "письмо", "resume": run.RESUMES[0]}) for v in vs}
run.score = two_step
replies = iter([{"ok": True}] * 9)
run.main()
assert applied == [1, 2, 3, 4] and len(calls) == 5, calls                 # одно оценивание пачки и повтор письма для каждой
applied.clear(), verdict.clear()
run.score = lambda vs: {v["id"]: {"score": 9, "resume": run.RESUMES[0]} for v in vs}  # письма нет и во второй раз
run.main()
assert applied == [] and {r["apply_reason"] for v in verdict for r in v} == {"Opus не прислал письмо"}
applied.clear(), verdict.clear()                                        # слотов нет: письмо второй раз не просим
calls = []
run.CLOUD_PER_DAY = 0
def no_letter(vs):
    calls.append(1)
    return {v["id"]: {"score": 9, "resume": run.RESUMES[0]} for v in vs}
run.score = no_letter
run.main()
assert applied == [] and len(calls) == 1, calls
run.CLOUD_PER_DAY = 7
run.score = lambda vs: {v["id"]: {"score": 9, "letter": "письмо", "resume": run.RESUMES[0]} for v in vs}

# 04.12 порог 6 (Глеб): шестёрка откликается сама, пятёрка — только по выбору модели (здесь слотов модели нет)
applied.clear(), verdict.clear()
run.score = lambda vs: {v["id"]: {"score": {1: 6, 2: 5}.get(v["id"], 4), "letter": "письмо", "resume": run.RESUMES[0]} for v in vs}
saved = run.pick.MODEL_PER_DAY
run.pick.MODEL_PER_DAY = 0
replies = iter([{"ok": True}] * 9)
run.main()
run.pick.MODEL_PER_DAY = saved
assert applied == [1], applied
rows = {r["id"]: r for v in verdict for r in v}
assert rows[1]["pick"] == "opus" and rows[2]["pick"] is None and not rows[2]["good"], rows
run.score = lambda vs: {v["id"]: {"score": 9, "letter": "письмо", "resume": run.RESUMES[0]} for v in vs}

fails = []                                                             # воркер не ответил на вердикт: копим и шлём со следующим
def flaky(path, body=None):
    if path == "/verdict" and not fails:
        fails.append(1)
        raise RuntimeError("воркер не ответил")
    return curl(path, body)
run.curl = flaky
applied.clear(), verdict.clear()
replies = iter([{"ok": True}] * 9)
run.main()
assert [r["id"] for v in verdict for r in v] == [1, 2, 3, 4], verdict
run.curl = curl
assert run.safe("captcha") == "captcha" and run.safe("unknown: {\"html\": \"<div>\"}") == "unknown: см. в боте"
assert run.score.__name__ == "<lambda>"
import model
assert model.pay_byn("от 1 111 BYN") == 1111 and model.pay_byn("2\xa0222 – 3\u202f333 Br") == 2222
assert abs(model.pay_byn("29000 ₽") - 1000) < 1 and abs(model.pay_byn("1111 $") - 3555.2) < 0.01 and model.pay_byn("") == 0
print("ok")
