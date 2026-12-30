"""Offline Dot-to-JobHunter reviewed-letter handoff. No network, model or submission.
An operator supplies a review against a specific current queue snapshot. Output is
only a validated reviewed_letters entry, not a permission grant or automatic submit.
"""
import hashlib
import json
import re
import time
import unicodedata
from employment_letter import genuine_candidate_letter

MAX_AGE = 86400
MAX_EXPIRY = 4 * 3600
MAX_BATCH = 12
SAFE_FIELDS = ('id','name','company','desc','pub','formats','hours','exp','country','sal','resp',
               'test','antifraud','audit','contract','found_at','verified_active')
CHECKS = ('skills_match','schedule_match','location_match','pay_acceptable','automation_permitted',
          'application_requirements_met','no_unconfirmed_commitments','claims_checked',
          'employment_application','no_commercial_pitch')
MANUAL_REQUEST = re.compile(r'в сопроводительн|отклик\w*\s+(?:укаж|напиш|прилож)|вместе с откликом|'
                            r'как откликнуться[\s.:–—-]*(?:расскаж|напиш|пришл)|отклики без ответов', re.I)
PLACEHOLDER = re.compile(r'\[(?:имя|компания|встав|ссылка|ответ|уточн)|\{[^}]+\}|<[^>]+>', re.I)


def norm(s):
    return ' '.join(unicodedata.normalize('NFKC', s).casefold().replace('ё','е').split())


def is_stamp(x):
    return type(x) in (float,int) and x > 0


def fingerprint(v):
    body=json.dumps({k:v.get(k) for k in SAFE_FIELDS},ensure_ascii=False,sort_keys=True,separators=(',',':'))
    return hashlib.sha256(body.encode()).hexdigest()


def fresh(v, checked, now):
    return (all(is_stamp(t) and 0 <= now-t < MAX_AGE for t in (checked,v.get('found_at'),v.get('verified_active')))
            and not any(v.get(k) for k in ('test','antifraud','audit')) and not v.get('_proposal'))


def candidate_batch(db, attempted, *, now=None, limit=MAX_BATCH, prefilter=None):
    """Select recent, unattempted manual-review candidates; no state mutation.
    Caller uses a read-only in-memory checkpoint, never production writable DB.
    Return a small private dict with source posting text for human/Dot review.
    """
    now = time.time() if now is None else now
    if type(limit) is not int or not 1<=limit<=MAX_BATCH:
        raise ValueError('invalid limit')
    rows=db.execute("select id,data,checked,reason,score from jobs where stage='review_needed' and checked>? order by (reason='dot_final') desc,checked desc,score desc",(now-MAX_AGE,))
    out=[]
    for vid, raw, checked, reason, score in rows:
        if str(vid) in attempted:
            continue
        v=json.loads(raw)
        if not fresh(v,checked,now) or str(v.get('id'))!=str(vid) or (prefilter is not None and not prefilter(v,reason)) :
            continue
        data={k:v.get(k) for k in SAFE_FIELDS}
        timing={k:t for k,t in v.get("_timing",{}).items() if k in ("published","ingest","brief","details","full","text","shortlist","dot_pending") and is_stamp(t)}
        out.append(dict(vacancy=data,checked=checked,reason=reason,model_score=score,binding=fingerprint(data),timing=timing))
        if len(out)==limit:
            break
    return out


def _grounded_quote(quote,text):
    return isinstance(quote,str) and isinstance(text,str) and 10<=len(norm(quote))<=240 and norm(quote) in norm(text)


def prepare_handoff(item, review, *, facts, resumes, attempted, now=None):
    """Require structured affirmative review, real proof and a vacancy-bound letter.
    Manual assertions are supplied by Dot after reviewing full evidence; this is not
    a classifier and does not infer factual truth from a Boolean or quoted phrase.
    Never allow a form, own-work restriction or unknown evidence to be auto-sent.
    """
    now = time.time() if now is None else now
    v=item.get('vacancy',{}); vid=str(v.get('id',''))
    if not vid.isdecimal() or vid in attempted or not fresh(v,item.get('checked'),now):
        raise ValueError('stale or ineligible candidate')
    if item.get('binding')!=fingerprint(v) or review.get('binding')!=item['binding']:
        raise ValueError('candidate changed')
    if review.get('decision')!='approve' or not all(review.get(k) is True for k in CHECKS):
        raise ValueError('review not fully verified')
    if not all(isinstance(v.get(k),str) and v.get(k).strip() for k in ('name','company','desc')):
        raise ValueError('vacancy incomplete')
    if not _grounded_quote(review.get('task_evidence'),v['desc']):
        raise ValueError('vacancy evidence not grounded')
    score,track,auto=review.get('score'),review.get('track'),review.get('auto_pct')
    if type(score) is not int or not 6<=score<=10 or track not in ('A','B') or type(auto) is not int or not 0<=auto<=100 or (track=='B' and auto<80):
        raise ValueError('fit fails existing limits')
    letter,resume=review.get('letter'),review.get('resume')
    if not isinstance(letter,str) or not 100<=len(letter.strip())<=2000 or PLACEHOLDER.search(letter) or resume not in resumes or not genuine_candidate_letter(letter):
        raise ValueError('letter or resume invalid')
    if review.get('requires_external_action') is not False or review.get('requires_personal_work') is not False:
        raise ValueError('requires separate human action')
    claims=review.get('claims')
    if not isinstance(claims,list) or not claims:
        raise ValueError('no supported experience')
    for claim in claims:
        if not isinstance(claim,dict):
            raise ValueError('invalid claim')
        fact_key=claim.get('fact_key'); quote=claim.get('proof_quote'); phrase=claim.get('letter_phrase')
        if not isinstance(fact_key,str) or fact_key not in facts or not _grounded_quote(quote,facts[fact_key]) or not _grounded_quote(phrase,letter):
            raise ValueError('unsupported claim reference')
    mode=review.get('application_mode')
    if mode=='ordinary':
        if MANUAL_REQUEST.search(v['desc']) or review.get('required_answers'):
            raise ValueError('explicit application requirements need individual verified answers')
    elif mode=='answered_inline':
        answers=review.get('required_answers')
        if not isinstance(answers,list) or not answers:
            raise ValueError('missing mandatory response')
        for answer in answers:
            if not isinstance(answer,dict) or not _grounded_quote(answer.get('request_quote'),v['desc']) or not _grounded_quote(answer.get('response_phrase'),letter) or answer.get('confirmed') is not True:
                raise ValueError('unverified mandatory response')
    else:
        raise ValueError('unsupported application mode')
    expires=min(now+MAX_EXPIRY,item['checked']+MAX_AGE,v['found_at']+MAX_AGE,v['verified_active']+MAX_AGE)
    if expires<=now:
        raise ValueError('review expires before handoff')
    # Existing candidate.reviewed_letter() binds these exact fields, and send_next
    # then checks freshness, duplicate/attempt state, score, eligibility and browser.
    return {vid:{k:v[k] for k in ('name','company','desc')} | dict(letter=letter,resume=resume,score=score,track=track,auto_pct=auto,expires=expires)}


def merge_reviewed_letters(private_config, proposed, *, now=None):
    """Pure merge helper for an eventual authorized writer; does not write anywhere.
    Compare fresh state again before live merge. The current Worker has no CAS, so
    a single writer or conditional update must be established before remote PUT.
    """
    now=time.time() if now is None else now
    existing=private_config.get('reviewed_letters',{})
    if not isinstance(existing,dict):
        raise ValueError('bad existing review configuration')
    merged=dict(existing)
    for vid,entry in proposed.items():
        if not vid.isdecimal() or not isinstance(entry,dict) or entry.get('expires',0)<=now:
            raise ValueError('invalid or expired review')
        if vid in merged and merged[vid]!=entry:
            raise ValueError('conflicting existing review')
        merged[vid]=entry
    return dict(private_config,reviewed_letters=merged)
