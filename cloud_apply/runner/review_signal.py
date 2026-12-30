"""Private GitHub PR conversation wake signal. Never includes posting content.
No token => disabled. Queue publication and sender are independent of this.
"""
import datetime as dt
import hashlib
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request

URL='https://api.github.com/repos/nivokvo/dot-events/issues/1/comments'
PREFIX='DOT_EVENT v1 '
IDENTITY_FIELDS=('id','name','company','desc','pub','formats','hours','exp','country','sal','test','antifraud','audit','contract')
TTL=48*3600
MAX_SEEN=512
MAX_PAGES=3
MAX_BATCH=12


def identity(item):
    v=item.get('vacancy',{})
    if not isinstance(v,dict) or not str(v.get('id','')).isdecimal():
        raise ValueError('invalid candidate')
    # Exclude changing counters/check timestamps; material posting changes wake.
    raw=json.dumps({k:v.get(k) for k in IDENTITY_FIELDS},ensure_ascii=False,sort_keys=True,separators=(',',':')).encode()
    return hashlib.sha256(raw).hexdigest()


def tokens(body):
    if not isinstance(body,str) or not body.startswith(PREFIX):return set()
    items=body[len(PREFIX):].split(' ')
    if not 1<=len(items)<=MAX_BATCH or not all(re.fullmatch(r'[0-9a-f]{64}',x) for x in items):return set()
    return set(items)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):raise ValueError('redirect blocked')


class Github:
    def __init__(self,token):
        self.opener=urllib.request.build_opener(NoRedirect())
        self.headers={'Authorization':'Bearer '+token,'Accept':'application/vnd.github+json','X-GitHub-Api-Version':'2022-11-28','User-Agent':'JobHunter-event/1.0','Content-Type':'application/json'}

    def request(self,method,query='',body=None):
        # Fixed private repo and PR; no caller-supplied host/path or arbitrary text.
        req=urllib.request.Request(URL+query,method=method,headers=self.headers,data=json.dumps({'body':body}).encode() if body is not None else None)
        with self.opener.open(req,timeout=12) as res:
            raw=res.read(1024*1024+1)
            if len(raw)>1024*1024:raise ValueError('event response too large')
            return res.status,json.loads(raw),res.headers.get('Link','')

    def recent(self,now):
        since=dt.datetime.fromtimestamp(now-TTL,dt.timezone.utc).isoformat(timespec='seconds')
        seen=set()
        for page in range(1,MAX_PAGES+1):
            query='?'+urllib.parse.urlencode(dict(since=since,per_page=100,page=page))
            status,rows,link=self.request('GET',query)
            if status!=200 or not isinstance(rows,list):raise ValueError('event read failed')
            for row in rows:
                if isinstance(row,dict):seen.update(tokens(row.get('body')))
            if 'rel="next"' not in link:return seen
        # No blind retry if history exceeds bounded scan.
        raise ValueError('event history exceeds limit')

    def send(self,body):
        if not tokens(body):raise ValueError('invalid event body')
        status,result,_=self.request('POST',body=body)
        return status==201 and isinstance(result,dict) and result.get('body')==body and type(result.get('id')) is int


def _get(db,key,default):
    row=db.execute('select value from meta where k=?',(key,)).fetchone()
    return json.loads(row[0]) if row else default


def _put(db,key,value):
    with db:db.execute('insert or replace into meta values (?,?)',(key,json.dumps(value)))


def notify(db,candidates,*,now=None,github=None):
    """Call only after successful shortlist publish. Retry safely after unknown POST."""
    now=time.time() if now is None else now
    if github is None:
        token=os.environ.get('DOT_EVENT_GITHUB_TOKEN')
        if not token:return {'status':'disabled','new':0}
        github=Github(token)
    seen={k:t for k,t in _get(db,'dot_event_seen',{}).items() if isinstance(k,str) and re.fullmatch(r'[0-9a-f]{64}',k) and type(t) in (float,int) and 0<=now-t<TTL}
    fresh={identity(x) for x in candidates[:MAX_BATCH]}-set(seen)
    if not fresh:return {'status':'unchanged','new':0}
    retry=_get(db,'dot_event_retry',0)
    if type(retry) in (float,int) and now<retry:return {'status':'waiting','new':len(fresh)}
    try:
        # Reconcile GitHub first: prior POST may have succeeded before checkpoint
        # or returned an uncertain network result. Exact opaque identities dedupe.
        remote=github.recent(now); acknowledged=fresh & remote
        unseen=fresh-remote
        if unseen:
            body=PREFIX+' '.join(sorted(unseen))
            if not github.send(body):raise ValueError('comment not confirmed')
            acknowledged|=unseen
        seen.update({x:now for x in acknowledged})
        _put(db,'dot_event_seen',dict(sorted(seen.items(),key=lambda x:x[1],reverse=True)[:MAX_SEEN]))
        _put(db,'dot_event_retry',0)
        return {'status':'sent' if unseen else 'reconciled','new':len(unseen)}
    except (OSError,ValueError,TypeError,KeyError):
        # No exception body/URL/token/comment content in health or CI logs.
        _put(db,'dot_event_retry',now+120)
        return {'status':'unavailable','new':len(fresh)}
