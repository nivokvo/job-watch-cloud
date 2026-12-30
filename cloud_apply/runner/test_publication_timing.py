"""Precision-only timestamps; not a new identity/filter or additional model call."""
import datetime as dt,json,os,tempfile
from pathlib import Path
import vacancy_flow as flow
from timing import publication_timestamp
stamp='2026-12-30T16:16:39.183+03:00'
assert publication_timestamp(stamp)==dt.datetime.fromisoformat(stamp).timestamp()
assert publication_timestamp('2026-12-30T13:16:39.183Z')==publication_timestamp(stamp)
assert publication_timestamp(None) is None
assert publication_timestamp('invalid') is None
assert publication_timestamp('2026-12-30T16:16:39') is None  # avoid assuming missing timezone
with tempfile.TemporaryDirectory() as d:
    old=Path.cwd();os.chdir(d)
    try:
        Path('private.json').write_text(json.dumps({k:'x' for k in ('GATE_PROFILE','GATE_Q1','GATE_Q2','GATE_QO')}))
        import core
        v=core.norm({'vacancyId':42,'name':'Synthetic','area':{'name':'Example'},'publicationTime':{'$':stamp}})
        assert v['pub']=='2026-12-30T16:16'  # unchanged repost key
        assert v['publication_ts']==publication_timestamp(stamp)
    finally:os.chdir(old)
db=flow.database(':memory:')
assert flow.ingest(db,[v],'BY')==1
row=db.execute('select data,first from jobs').fetchone();data=json.loads(row[0]);assert data['_timing']['published']==publication_timestamp(stamp)
flow.move(db,42,'gemini_no',p1=0.001)
assert flow.ingest(db,[v],'BY')==0
actual=db.execute('select stage,p1,first from jobs').fetchone();assert tuple(actual)==('gemini_no',0.001,row[1])
# Extra timing metadata must not change the proposal binding.
from dot_review_handoff import candidate_batch, fingerprint
now=__import__('time').time();data.update(desc='Synthetic job',found_at=now,verified_active=now)
flow.move(db,42,'review_needed','dot_final',checked=now,data=json.dumps(data))
item=candidate_batch(db,set(),now=now)[0]
assert item['timing']['published']==publication_timestamp(stamp)
assert 'publication_ts' not in item['vacancy'] and item['binding']==fingerprint(item['vacancy'])
print('PASS: full timezone-aware publication timestamp measured, minute identity unchanged, no repeat screening')
