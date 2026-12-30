"""Test Dot review handoff against real runner promotion and mocked sender. No network."""
import datetime,json,os,tempfile,time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import vacancy_flow as flow
import dot_review_handoff as handoff

with tempfile.TemporaryDirectory() as tmp:
    os.chdir(tmp)
    now=time.time()
    facts={'DEMO':'I built a verified test data integration with Python.'}
    resumes=['R']
    cfg=dict(FACTS=facts,RESUMES=resumes,SCHEDULE='',TOPICS={},QUESTIONS={},TEST_SENTENCE='',PROMPT='')
    Path('private.json').write_text(json.dumps(cfg))
    import candidate as c
    import applications as a
    db=flow.database(':memory:')
    posting='Automate daily reporting by connecting a spreadsheet to an internal data API. This is a fully remote flexible project.'
    v=dict(id=42,name='Example role',company='Example',desc=posting,pub=datetime.datetime.now().isoformat(),formats=['REMOTE'],hours=['FLEXIBLE'],found_at=now,verified_active=now)
    flow.ingest(db,[v],'BY')
    flow.move(db,42,'gpt',data=json.dumps(v),checked=now)
    with patch.object(a,'prior',return_value=(set(),[],set())),patch.object(c,'score_batch',side_effect=AssertionError('model must not run')):
        assert flow.review(db,SimpleNamespace(DOT_FINAL_REVIEW=True))==1
    assert tuple(db.execute('select stage,reason from jobs').fetchone())==('review_needed','dot_final')
    item=handoff.candidate_batch(db,set(),now=now)[0]
    review=dict(binding=item['binding'],decision='approve',score=9,track='A',auto_pct=30,resume='R',
                task_evidence='connecting a spreadsheet to an internal data API',letter='Здравствуйте. I built a verified test data integration with Python. I can automate your daily report by connecting the spreadsheet to your data API.',
                claims=[dict(fact_key='DEMO',proof_quote='verified test data integration with Python',letter_phrase='verified test data integration with Python')],
                application_mode='ordinary',required_answers=[],requires_external_action=False,requires_personal_work=False,
                **{k:True for k in handoff.CHECKS})
    def assert_rejected(i=item, r=review, attempted=set(), when=now):
        try: handoff.prepare_handoff(i,r,facts=facts,resumes=resumes,attempted=attempted,now=when)
        except ValueError: return
        raise AssertionError('unsafe review accepted')
    for field in handoff.CHECKS:
        assert_rejected(r=dict(review,**{field:False}))
    assert_rejected(r=dict(review,track='B',auto_pct=79))
    assert_rejected(r=dict(review,task_evidence='made up nonexistent quote'))
    assert_rejected(r=dict(review,claims=[dict(fact_key='made-up',proof_quote='unknown proof',letter_phrase='verified test data integration with Python')]))
    assert_rejected(r=dict(review,requires_external_action=True))
    assert_rejected(r=dict(review,requires_personal_work=True))
    assert_rejected(r=dict(review,letter=review['letter']+' [вставить ссылку]'))
    assert_rejected(attempted={'42'})
    assert_rejected(when=now+86400)
    changed=dict(item,vacancy=dict(item['vacancy'],desc=posting+' Revised.'))
    assert_rejected(i=changed)
    mandatory=dict(item,vacancy=dict(item['vacancy'],desc=posting+' В сопроводительном письме ответьте, когда можете начать.'))
    mandatory['binding']=handoff.fingerprint(mandatory['vacancy'])
    assert_rejected(i=mandatory,r=dict(review,binding=mandatory['binding']))
    r=dict(review,binding=mandatory['binding'],application_mode='answered_inline',required_answers=[dict(request_quote='В сопроводительном письме ответьте, когда можете начать.',response_phrase='I can automate your daily report',confirmed=False)])
    assert_rejected(i=mandatory,r=r)
    checked_letter=review['letter']+' I am available on the confirmed schedule.'
    approved_inline=dict(r,letter=checked_letter,required_answers=[dict(request_quote='В сопроводительном письме ответьте, когда можете начать.',response_phrase='I am available on the confirmed schedule.',confirmed=True)])
    assert handoff.prepare_handoff(mandatory,approved_inline,facts=facts,resumes=resumes,attempted=set(),now=now)['42']['letter']==checked_letter
    patch_cfg=handoff.prepare_handoff(item,review,facts=facts,resumes=resumes,attempted=set(),now=now)
    c.CONF.update(handoff.merge_reviewed_letters(cfg,patch_cfg,now=now))
    assert c.reviewed_letter(42,review['letter'],'R',v)
    flow.reviewed_matches(db,{'attempts':{'42':now}},c)
    assert db.execute('select stage from jobs').fetchone()[0]=='review_needed'
    flow.reviewed_matches(db,{'attempts':{}},c)
    assert db.execute('select stage from jobs').fetchone()[0]=='ready'
    w=SimpleNamespace(GAP_MIN=180,GAP_MAX=480,APPLY_PER_DAY=180,AUTO_APPLY=True,rejected=lambda:set(),pick=SimpleNamespace(verdict=lambda v,d:(True,'')))
    state={'attempts':{}}
    calls=[]
    with patch.object(a,'live',return_value=True),patch.object(a,'next_allowed',return_value=0),patch.object(a,'prior',return_value=(set(),[],set())),patch.object(a,'submit',side_effect=lambda w,s,v,d:calls.append(d)):
        flow.send_next(db,w,state,reader=lambda v:('full',v))
        assert len(calls)==1 and calls[0]['generator']=='reviewed'
        flow.send_next(db,w,state,reader=lambda v:('full',dict(v,desc=v['desc']+' Changed.')))
        assert len(calls)==1
        assert db.execute('select stage from jobs').fetchone()[0]=='gemini'
    assert cfg.get('reviewed_letters') is None  # merge never touches original dict
    print('PASS: grounded review promoted, actual sender mocked; changed/duplicate/stale/unclear facts blocked')
