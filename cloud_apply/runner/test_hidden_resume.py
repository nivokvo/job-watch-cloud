"""Offline regression for 140862276 / employer 10613285. No personal data or HTTP."""
import contextlib
import datetime as dt
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import time
from types import ModuleType, SimpleNamespace
from unittest.mock import patch

import vacancy_flow as flow

VID, EMPLOYER, RESUME = '140862276', '10613285', 'fixture-resume'

# CI has no browser dependency; exercise the real browser decision with inert fakes.
api = ModuleType('patchright.sync_api')
api.sync_playwright = None
sys.modules['patchright'] = ModuleType('patchright')
sys.modules['patchright.sync_api'] = api
import browser

class Locator:
    def __init__(self, value='', visible=True):
        self.value, self.visible, self.first = value, visible, self
    def count(self): return int(self.visible)
    def is_visible(self): return self.visible
    def inner_text(self): return self.value
    def click(self): raise AssertionError('no submit or visibility click permitted')

class Titles:
    def __init__(self, page): self.page=page
    @property
    def first(self):
        title=Locator(self.page.title)
        title.click=lambda: setattr(self.page,'expanded',True)
        return title
    def count(self): return 2 if self.page.expanded and self.page.can_select else 1
    def nth(self,i):
        assert i==1
        title=Locator(RESUME)
        def select():
            self.page.title=RESUME
            self.page.expanded=False
            if self.page.selection_write: self.page.listen(SimpleNamespace(method='POST'))
            if self.page.warning_disappears: self.page.warning=False
        title.click=select
        return title

class Page:
    def __init__(self,title=RESUME,can_select=False,selection_write=False,warning_disappears=False):
        self.url = browser.BASE + '/vacancy/' + VID
        self.title = title
        self.listen = None
        self.expanded=False
        self.can_select=can_select
        self.selection_write=selection_write
        self.warning_disappears=warning_disappears
        self.warning=True
    def on(self, name, fn):
        assert name == 'request'
        self.listen = fn
    def locator(self, selector):
        if 'resume-title' in selector: return Titles(self)
        if 'hidden-resume-warning' in selector: return Locator(visible=self.warning)
        if 'vacancy-response-submit-popup' in selector: return Locator()
        raise AssertionError(selector)
    def wait_for_timeout(self, _): pass
    def inner_text(self, _): return 'fixture vacancy popup'

with tempfile.TemporaryDirectory() as tmp:
    os.chdir(tmp)
    Path('private.json').write_text(json.dumps(dict(FACTS={},RESUMES=[RESUME],SCHEDULE='',TOPICS={},
                                                   QUESTIONS={},TEST_SENTENCE='',PROMPT='')))
    import candidate as c
    import applications as a
    import review_inbox

    def response(title=RESUME, write=False, **options):
        page=Page(title, **options)
        ctx=SimpleNamespace(new_page=lambda:page, close=lambda:None)
        def popup(p, vid):
            assert vid==VID
            if write: p.listen(SimpleNamespace(method='POST'))
            return 'popup'
        output=io.StringIO()
        with patch.object(a,'live',return_value=True), patch.object(c,'valid_letter',return_value=True), \
             patch.object(browser,'sync_playwright',return_value=contextlib.nullcontext(None)), \
             patch.object(browser,'open_context',return_value=ctx), patch.object(browser,'profile_status',return_value='ready'), \
             patch.object(browser,'open_popup',side_effect=popup), contextlib.redirect_stdout(output):
            browser.apply(VID,RESUME,'fixture letter')
        return json.loads(output.getvalue())

    hidden=response()
    assert hidden == {'ok':False,'reason':'resume_hidden_for_employer','pre_submit':{
        'proof':'hidden_warning_no_write_v1','vacancy':VID,'resume':RESUME}}
    assert 'pre_submit' not in response('other-resume')
    assert response('other-resume',can_select=True)==hidden
    assert 'pre_submit' not in response('other-resume',can_select=True,selection_write=True)
    assert 'pre_submit' not in response('other-resume',can_select=True,warning_disappears=True)
    assert 'pre_submit' not in response(write=True)
    assert 'needs_visibility' in review_inbox.TERMINAL

    cases=[(hidden,'needs_visibility',''),
           (response(write=True),'attempted','resume_hidden_for_employer'),
           (response('other-resume'),'attempted','resume_hidden_for_employer'),
           ({**hidden,'pre_submit':{**hidden['pre_submit'],'vacancy':'123'}},'attempted','resume_hidden_for_employer'),
           ({'ok':False,'reason':'captcha'},'attempted','captcha'),
           ({'ok':False,'reason':'unconfirmed'},'attempted','unconfirmed')]
    for i,(result,expected_stage,expected_pause) in enumerate(cases):
        now=time.time()
        state=dict(attempts={'999':now-80000},paused='')
        db=flow.database(':memory:')
        v=dict(id=int(VID),name='Business analyst and QA',company='fixture employer',employer=EMPLOYER,
               pub=dt.datetime.now().isoformat(),found_at=now,desc='fixture '*20)
        d=dict(reason='draft',track='A',score=8,letter='fixture letter',resume=RESUME,model=c.ROUTE,generator=c.MODEL)
        db.execute("insert into jobs(id,source,data,stage,first,score,checked) values(?,?,?,?,?,?,?)",
                   (int(VID),'BY',json.dumps({**v,'_proposal':d}),'ready',now,8,now))
        log=Path(f'applied-{i}.jsonl'); log.touch()
        w=SimpleNamespace(APPLIED=log,NEGOTIATIONS=Path('empty.json'),GAP_MIN=180,GAP_MAX=480,
                          APPLY_PER_DAY=20,AUTO_APPLY=True,rejected=lambda:set(),log=lambda *x:None,
                          pick=SimpleNamespace(verdict=lambda *_:(True,'')))
        called=[]
        def run_apply(*_):
            assert state['paused']=='unconfirmed' and VID in state['attempts']
            called.append(True)
            return result
        w.run_apply=run_apply
        with patch.object(a,'live',return_value=True),patch.object(c,'valid_letter',return_value=True), \
             patch.object(a,'notice'),patch.object(a,'next_allowed',return_value=0):
            # next_allowed normally initializes this pacing field from reservation.
            state['next_apply']=now+180
            flow.send_next(db,w,state,reader=lambda _:('full',v))
            stage,reason=db.execute('select stage,reason from jobs').fetchone()
            assert stage==expected_stage,(stage,reason)
            assert state['paused']==expected_pause
            assert state['attempts']['999']==now-80000 and VID in state['attempts']
            row=json.loads(log.read_text())
            assert not row['ok'] and not row['letter_sent']
            if expected_stage=='needs_visibility':
                assert state['visibility_holds'][VID]==row['visibility_hold']=={
                    'vacancy':VID,'employer':EMPLOYER,'reason':'needs_visibility'}
                assert reason=='resume_hidden_for_employer'
            else: assert 'visibility_holds' not in state
            # Even explicit re-publication must not resurrect the reserved vacancy.
            flow.ingest(db,[{**v,'name':'fixture repost','pub':dt.datetime.now().isoformat()}],'BY')
            assert db.execute('select stage from jobs').fetchone()[0]==expected_stage
            flow.send_next(db,w,state,reader=lambda _:('full',v))
            assert len(called)==1
        db.close()
print('hidden-resume: exact popup hold; mismatch/write/captcha/unknown pause; reservation and repost dedup preserved')
