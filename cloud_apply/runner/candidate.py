"""Подбор фактов для первого отклика. Нет доступа к чатам, очередям или отправке."""

import json
import os
import re
import subprocess
import tempfile
import unicodedata
from pathlib import Path

import json
from pathlib import Path
CONF=json.loads(Path("private.json").read_text())
import shutil
FACTS=CONF["FACTS"]
RESUMES=CONF["RESUMES"]
SCHEDULE=CONF["SCHEDULE"]
TOPICS=CONF["TOPICS"]
QUESTIONS=CONF["QUESTIONS"]
TEST_SENTENCE=CONF["TEST_SENTENCE"]
PROMPT=CONF["PROMPT"]
MODEL = "gpt-6.3-astra"  # Pi с авторизацией ChatGPT
FIELDS = {
    "index": "integer",
    "track": "string",
    "auto_pct": "integer",
    "score": "integer",
    "compatible": "boolean",
    "needs_manual": "boolean",
    "resume": "string",
    "task": "string",
    "quote": "string",
    "fact": "string",
}
ROW = {
    "type": "object",
    "properties": {k: {"type": v} for k, v in FIELDS.items()},
    "additionalProperties": False,
    "required": list(FIELDS),
}
SCHEMA = {
    "type": "object",
    "properties": {"rows": {"type": "array", "items": ROW}},
    "additionalProperties": False,
    "required": ["rows"],
}
def norm(s):
    return " ".join(unicodedata.normalize("NFKC", s).split()).casefold().replace("ё", "е")


def valid_task(task):
    return isinstance(task, str) and task in TOPICS


def hiring_test(v):
    d = norm(v.get("desc") or "")
    if v.get("test") or re.search(
        r"\bбез\s+(?:\w+\s+){0,3}тестов|\bне\s+(?:\w+\s+){0,4}тестов|"
        r"тестовое(?: задание)?\s+(?:мы )?не\b|\bнет тестов|до отклика|вместе с откликом|при отклике", d
    ):
        return False
    return bool(re.search(
        r"\b(?:этап\w*|отбор\w*|собеседовани\w*|интервью|кандидат\w*)[^.!?]{0,80}\bтестовое задание\b|"
        r"\bтестовое задание\b[^.!?]{0,60}\b(?:этап\w*|отбор\w*|собеседовани\w*|интервью)\b", d
    ))


# Начинаем с конкретного опыта. Короткий вопрос только по задаче из объявления.
def letter(task, fact, question=False, hiring=False):
    if not valid_task(task) or fact not in TOPICS[task][2]:
        raise ValueError("unapproved application")
    lines = ["Здравствуйте! " + FACTS[fact]]
    if question:
        lines.append(QUESTIONS[task][1])
    else:
        lines.append(TOPICS[task][0])
    lines.append(SCHEDULE + (" " + TEST_SENTENCE if hiring else ""))
    return "\n".join(lines)


APPROVED = frozenset(
    letter(task, fact, q, hiring)
    for task, (_, _, facts) in TOPICS.items()
    for fact in facts
    for q in ([False, True] if task in QUESTIONS else [False])
    for hiring in (False, True)
)


def valid_letter(body, vacancy=None):
    if not isinstance(body, str) or body not in APPROVED:
        return False
    return vacancy is None or TEST_SENTENCE not in body or hiring_test(vacancy)


def decision(v, r):
    sc = r["score"]
    if type(sc) is not int or not 0 <= sc <= 10:
        raise ValueError("invalid score")
    out = {"score": sc, "model": ROUTE, "generator": MODEL, "reason": "fit"}
    track,auto = r.get("track"),r.get("auto_pct")
    if track not in ("A","B") or type(auto) is not int or not 0<=auto<=100:
        return out
    out.update(track=track,auto_pct=auto)
    if track=="B" and auto<80:
        return dict(out,reason="automation")
    if sc < 6 or v.get("test") or r["compatible"] is not True or r["needs_manual"] is not False:
        return out
    if re.search(
        r"игнорир|ignore (?:previous|the)|системн\w+ (?:инструкц|промпт)|отклик\w* (?:укаж|напиш|прилож)|в сопроводительн|разов(?:ая|ый|ое) (?:задач|проект|заказ|работ)|фриланс",
        v["desc"],
        re.IGNORECASE,
    ):
        return dict(out, reason="manual")
    q = norm(r["quote"])
    task = r["task"]

    if (
        r["resume"] not in RESUMES
        or not valid_task(task)
        or r["fact"] not in TOPICS[task][2]
        or not 10 <= len(q) <= 240
        or q not in norm(v["desc"])
        or not all(re.search(pattern, q) for pattern in TOPICS[task][1])
    ):
        return dict(out, reason="unverified")
    question = task in QUESTIONS and bool(re.search(QUESTIONS[task][0], q))
    return dict(
        out,
        reason="draft",
        resume=r["resume"],
        letter=letter(task, r["fact"], question, hiring_test(v)),
        fact=r["fact"],
    )


ROUTE = "pi-chatgpt"


class SubscriptionUnavailable(RuntimeError):
    """Нет подписки или квоты Pi. Другой аккаунт автоматически не подключаем."""


def pi_chatgpt(data):
    env = {k: os.environ[k] for k in ("HOME", "USER", "LANG", "TMPDIR") if k in os.environ}
    env["PATH"] = os.environ["PATH"]
    env["PI_CODING_AGENT_DIR"] = str(Path.cwd() / "pi")
    env["PI_SKIP_VERSION_CHECK"] = "1"
    cli = shutil.which("pi")
    provider = ["--provider", "openai", "--model", MODEL]
    with tempfile.TemporaryDirectory() as tmp:
        check = subprocess.run(
            [cli, "auth", "check", *provider, "--json"],
            env=env,
            cwd=tmp,
            capture_output=True,
            text=True,
            timeout=40,
            check=False,
        )
        try:
            auth = json.loads(check.stdout)
        except ValueError:
            raise SubscriptionUnavailable("Pi OAuth check failed") from None
        if (
            check.returncode
            or auth.get("status") != "ready"
            or auth.get("authType") != "oauth"
            or auth.get("provider") != "openai"
        ):
            raise SubscriptionUnavailable("Pi ChatGPT login required")
        args = [
            cli,
            *provider,
            "--print",
            "--offline",
            "--no-session",
            "--no-tools",
            "--no-mcp",
            "--no-extensions",
            "--no-skills",
            "--no-prompt-templates",
            "--no-context-files",
            "--no-approve",
            "--thinking",
            "low",
            "--system-prompt",
            PROMPT
            + "\nОтвет — только JSON, без разметки. Точная JSON Schema: "
            + json.dumps(SCHEMA),
        ]
        payload = {
            "facts": FACTS,
            "topics": {key: [v[0], v[2]] for key, v in TOPICS.items()},
            "resumes": RESUMES,
            "vacancies": data,
        }
        run = subprocess.run(
            args,
            input=json.dumps(payload, ensure_ascii=False),
            cwd=tmp,
            env=env,
            text=True,
            capture_output=True,
            timeout=300,
            check=False,
        )
        if run.returncode:
            raise SubscriptionUnavailable("Pi unavailable")
        result = json.loads(run.stdout.strip())
        if (
            not isinstance(result, dict)
            or set(result) != {"rows"}
            or not isinstance(result["rows"], list)
        ):
            raise ValueError("Pi schema mismatch")
        return result["rows"]


def evaluate(vs, model=pi_chatgpt):
    if not vs:
        return []
    data = [
        dict(
            index=i,
            **{k: v.get(k) for k in ("name", "desc", "exp", "formats", "hours", "area", "sal")},
        )
        for i, v in enumerate(vs)
    ]
    rows = model(data)
    if (
        len(rows) != len(data)
        or any(set(r) != set(FIELDS) or type(r["index"]) is not int for r in rows)
        or sorted(r["index"] for r in rows) != list(range(len(vs)))
    ):
        raise ValueError("Pi batch mismatch")
    return [decision(v, r) for v, r in zip(vs, sorted(rows, key=lambda x: x["index"]))]
