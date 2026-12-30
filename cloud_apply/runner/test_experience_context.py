"""Offline current-path prompt delivery and existing gate behavior with fixture outputs.

This never predicts a model's actual ratings and calls no provider.
"""
import json
import os
from pathlib import Path
import tempfile
from unittest.mock import patch

with tempfile.TemporaryDirectory() as tmp:
    os.chdir(tmp)
    Path('private.json').write_text(json.dumps({
        'GATE_PROFILE':'fixture outdated profile', 'GATE_Q1':'brief', 'GATE_Q2':'full', 'GATE_QO':'office',
        'MIDDLE_PROMPT':'fixture text profile','REVIEW_PROMPT':'fixture second read'}))
    import core
    import shortlist
    items=[
        dict(id=140862276,name='Middle бизнес-аналитик/QA',desc='ТЗ, архитектура, тестирование, применение AI; удаленно 4 часа в день.',exp='between1And3'),
        dict(id=140620445,name='QA-инженер',desc='Практический опыт QA или проверки качества данных/AI-результатов, тест-дизайн, эталоны, API.',exp='between3And6'),
        dict(id=136750040,name='Программист 1С УТ',desc='Обязателен практический опыт именно 1С:Управление торговлей 11.',exp='between1And3'),
        dict(id=141159746,name='AI model coding evaluator',desc='Обязательно законченное высшее образование и опыт разработки от 2 лет.',exp='between1And3'),
        dict(id=141130563,name='Senior инженер данных 1С',desc='Обязателен специализированный опыт DWH/ETL и 1С, заявлено 6+ лет.',exp='moreThan6'),
    ]
    # Synthetic results only validate the unchanged deterministic branch logic.
    positive={0,1}
    for i,v in enumerate(items):
        v['_gate_fit']=.8 if i in positive else .2
        v['req']=v['desc']
        v['_gemini']={'a':8 if i in positive else 2,'b':2,'auto':25}
    facts=core.EXPERIENCE_CONTEXT
    assert all(x in facts for x in ('с июня 2024 года','трёх клиентов','не доказывает непрерывный узкопрофильный','недоказанный обязательный','не считаются выполненными','не отменяет график'))
    # D2 sends exactly one request per existing batch in either lane, same question IDs and model.
    def decision(body,key):
        request=json.loads(body)
        assert request['model']=='gemini-decision-2' and request['input']=='fixture outdated profile'+facts
        assert key=='fixture'
        for v in items: assert v['desc'] in request['questions'][f"v{v['id']}"]['instructions']
        return {k:{'noul':.1} for k in request['questions']}
    with patch.object(core,'_request_decision',side_effect=decision) as send:
        assert len(core._decision_batch(items,False,'fixture'))==len(items)
        assert len(core._decision_batch(items,True,'fixture'))==len(items)
        assert send.call_count==2
        for i,call in enumerate(send.call_args_list):
            q=json.loads(call.args[0])['questions']
            assert len(q)==len(items)*(1 if i==0 else 3)
    # Exact profile is in all existing text variants, including final shortlist.
    for final,recheck in ((False,False),(False,True),(True,False),(True,True)):
        def text(body,key,url):
            req=json.loads(body); system=req['systemInstruction']['parts'][0]['text']
            assert system.count(facts)==1 and system.startswith('fixture text profile')
            assert key=='fixture' and url.startswith('models/gemini-')
            supplied=json.loads(req['contents'][0]['parts'][0]['text'])
            assert [v['desc'] for v in supplied]==[v['desc'] for v in items]
            if final:
                assert 'конкретные обязательные навыки и стаж подтверждены' in system
                assert 'Общий коммерческий опыт есть' in system
                assert 'явно неподтверждённого обязательного опыта' in system
                assert 'Если конкретный обязательный стаж подтверждён или не требуется' in system
            rows=[]
            for i,v in enumerate(items):
                fit=i in positive
                row=dict(i=i,a=8 if fit else 2,b=2,auto=25,block='none' if fit else 'senior',evidence=v['desc'])
                if final: row.update(skills_ok=fit,time_ok=True,access_ok=True,process=False,action='final' if fit else 'skip')
                rows.append(row)
            return {'candidates':[{'finishReason':'STOP','content':{'parts':[{'text':json.dumps(rows)}]}}]}
        with patch.object(core,'_google',side_effect=text) as send:
            out=core._text_batch(items,'fixture',final=final,recheck=recheck)
            assert send.call_count==1 and len(out)==len(items)
        for i,v in enumerate(items):
            r=out[v['id']]
            if final:
                assert shortlist.route(v,r,second=True)==('gpt' if i in positive else 'screen_no')
            else:
                assert core._screen(v,r)==('pass' if i in positive else 'blocked')
print('PASS: existing D2 brief/full + text prescore/recheck/final payloads share verified experience context; synthetic hard-negatives remain blocked; no model')
