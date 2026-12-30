"""Conservative check: applications must not advertise a commercial service.
A real reviewer must also verify the meaning; this is only an explicit phrase guard.
Do not rewrite prohibited text to escape moderation. Reject and review it instead.
"""
import re

COMMERCIAL=re.compile(r"\b(?:платн\w*\s+(?:пилот|проб|тест)|(?:предлагаю|могу|готов)\s+[^.!?\n]{0,40}платн\w*\s+проект|коммерческ\w*\s+предложен|"
    r"закаж(?:ите|ешь|и)\b|предлагаю\s+(?:вам\s+)?(?:сво[июе]\s+)?(?:услуг\w*|платн\w*\s+работ\w*)|"
    r"(?:сделаю|разработаю|настрою|выполню|автоматизирую)\s+(?:вам\s+)?[^.!?\n]{0,80}\s+за\s+\d[\d\s.,]*(?:руб|byn|rub|₽|\$|доллар)|"
    r"(?:price list|commercial offer|paid pilot|hire me for a project|order my services))",re.I)


def genuine_candidate_letter(text):
    return isinstance(text,str) and bool(text.strip()) and not COMMERCIAL.search(text)
