"""Offline high-recall intake, no HTTP/models; scoped public shortlist only."""
import json,time
from unittest.mock import patch
import vacancy_flow as flow
import review_inbox as inbox

now=time.time()
db=flow.database(':memory:')
v=dict(id=42,name='Уборка странная',company='Example',desc='Проверять записи и заполнять таблицы по шаблону; график гибкий.'*2,formats=[],found_at=now,verified_active=now,unexpected='not-public')
flow.ingest(db,[v,dict(v,id=43,name='Example without remote tag')],'BY')
called=[]
def d2(rows):
    called.extend(x['id'] for x in rows)
    return {x['id']:.6 for x in rows}
assert flow.gate(db,d2,.008)==2 and set(called)=={42,43}  # no title/format exclusion before first D2
for row in db.execute('select data from jobs'):
    timing=json.loads(row[0])['_timing']
    assert 0<timing['ingest']<=timing['brief']
for x in (v,dict(v,id=43,name='Example without remote tag')):
    flow.move(db,x['id'],'review_needed','dot_final',checked=now,data=json.dumps(x))
class FakeStore:
    def __init__(self):self.payload=None
    def publish_shortlist(self,payload,generated):self.payload=payload
s=FakeStore()
assert inbox.publish_shortlist(s,db,{'attempts':{}},{'43'},now)==1
assert s.payload['candidates'][0]['vacancy']['id']==42
assert 'unexpected' not in s.payload['candidates'][0]['vacancy']
assert s.payload['candidates'][0]['vacancy']['formats']==[]
assert inbox.publish_shortlist(s,db,{'attempts':{},'paused':'captcha'},set(),now)==0 and s.payload['paused'] is True
# Full description with no format tag and country outside BY is not rejected by
# a tag guess; the existing D2/text/reviewer decides actual eligibility.
raw={'vacancyView':{'vacancyFull':{'vacancy':{'vacancyId':42,'status':{'archived':False,'approved':True},'area':{'countryIsoCode':'RU','name':'Example'},'workFormats':[],'description':'Удалённо, гибкий график, отчёты по задачам.','publicationTimeIso':'2026-12-30T12:00:00','name':'Example','company':{'visibleName':'Example'},'workingHours':[]}}}}
with patch.object(flow,'public',return_value=raw):
    result,current=flow.refresh(v)
assert result=='full' and current['formats']==[]
print('PASS: all valid titles/tags enter first Decision, no-tag full passage, private fields excluded, attempted/pause honored')

# A missing/inaccurate tag does not override actual remote text, and Minsk
# hybrid remains reviewable; explicitly mandatory abroad office is a blocker.
job=raw['vacancyView']['vacancyFull']['vacancy']
for country,formats,desc,outcome in [
    ('RU',['ON_SITE'],'Работа удалённо, свободный график.', 'full'),
    ('BY',['HYBRID'],'Минск, гибрид, частичная занятость по результату.', 'full'),
    ('RU',['ON_SITE'],'Требуется обязательное присутствие в офисе.', 'outside'),
    ('RU',['ON_SITE'],'Формат обсуждается на собеседовании.', 'full'),
    ('RU',['ON_SITE'],'Обязательное присутствие в офисе не требуется.', 'full'),
    ('RU',['ON_SITE'],'Не только в офисе: возможна удалённая работа.', 'full'),
    ('RU',[],'Работа исключительно в офисе; возможен гибрид.', 'full'),
    (None,[],'Обязательное присутствие в офисе.', 'full'),
    ('RU',[],'Работа исключительно в офисе. Опыт не требуется.', 'outside'),
    ('RU',[],'Только в офисе, удалённая работа не допускается.', 'outside'),
    ('RU',[],'Только в офисе: не допускается удалёнка.', 'outside'),
    ('RU',[],'Не требуется обязательное присутствие в офисе.', 'full'),
    ('RU',[],'Работа только в офисе. Возможно работать удалённо.', 'full'),
    ('RU',[],'Только в офисе. Remote work is not allowed.', 'outside'),
    ('RU',[],'Только в офисе. Невозможно работать удалённо.', 'outside'),
]:
    job.update(area={'countryIsoCode':country,'name':'Минск' if country=='BY' else 'Example'},workFormats=formats,description=desc)
    with patch.object(flow,'public',return_value=raw):assert flow.refresh(v)[0]==outcome
print('PASS: ambiguous and remote text override tags, Minsk hybrid retained, mandatory abroad onsite rejected')
