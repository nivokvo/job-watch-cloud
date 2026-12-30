"""Private GitHub PR conversation wake signal. Never includes posting content.
No token => disabled. Queue publication and sender are independent of this.
"""
import datetime as dt
import hashlib
import json
import os
import re
import time
import threading
import contextlib
import urllib.error
import urllib.parse
import urllib.request

URL='https://api.github.com/repos/nivokvo/dot-events/issues/1/comments'
PREFIX='DOT_EVENT v1 '
EXPECTED_LOGIN='nivokvo'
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
        with self.opener.open(req,timeout=4) as res:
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
                if isinstance(row,dict) and isinstance(row.get('user'),dict) and row['user'].get('login')==EXPECTED_LOGIN:
                    seen.update(tokens(row.get('body')))
            if 'rel="next"' not in link:return seen
        # No blind retry if history exceeds bounded scan.
        raise ValueError('event history exceeds limit')

    def send(self,body):
        if not tokens(body):raise ValueError('invalid event body')
        status,result,_=self.request('POST',body=body)
        return (status==201 and isinstance(result,dict) and result.get('body')==body
                and type(result.get('id')) is int and isinstance(result.get('user'),dict)
                and result['user'].get('login')==EXPECTED_LOGIN)


def _get(db,key,default):
    row=db.execute('select value from meta where k=?',(key,)).fetchone()
    return json.loads(row[0]) if row else default


def _put(db,key,value):
    with db:db.execute('insert or replace into meta values (?,?)',(key,json.dumps(value)))


def notify(db,candidates,*,now=None,github=None):
    """Call only after successful shortlist publish. Retry safely after unknown POST."""
    return notify_ids(db,{identity(x) for x in candidates[:MAX_BATCH]},now=now,github=github)

def notify_ids(db,ids,*,now=None,github=None):
    now=time.time() if now is None else now
    if not isinstance(ids,set) or len(ids)>MAX_BATCH or not all(isinstance(x,str) and re.fullmatch(r'[0-9a-f]{64}',x) for x in ids):raise ValueError('invalid event identities')
    if github is None:
        token=os.environ.get('DOT_EVENT_GITHUB_TOKEN')
        if not token:return {'status':'disabled','new':0}
        github=Github(token)
    seen={k:t for k,t in _get(db,'dot_event_seen',{}).items() if isinstance(k,str) and re.fullmatch(r'[0-9a-f]{64}',k) and type(t) in (float,int) and 0<=now-t<TTL}
    fresh=ids-set(seen)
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


class SignalWorker:
    """One independent daemon, one bounded latest snapshot, one owned SQLite connection.

    A stalled GitHub cannot delay checkpoint or the application sender. A lost
    volatile signal is recoverable on the next publication, whose remote comment
    reconciliation is authoritative. Never enqueue candidate text.
    """
    def __init__(self,db_factory,report,github=None):
        self.db_factory=db_factory;self.report=report;self.github=github
        self.lock=threading.Lock();self.event=threading.Event()
        self.pending=None;self.closed=False
        self.thread=threading.Thread(target=self._run,name='dot-event',daemon=True)
        self.thread.start()

    def offer(self,candidates):
        ids={identity(x) for x in candidates[:MAX_BATCH]}
        with self.lock:
            if self.closed:return
            self.pending=ids
            self.event.set()

    def _run(self):
        try:
            # SQLite connection created/closed on this thread only.
            with contextlib.closing(self.db_factory()) as db:
                while True:
                    self.event.wait()
                    with self.lock:
                        if self.closed:return
                        ids,self.pending=self.pending,None
                        self.event.clear()
                    if ids is None:continue
                    try:self.report(notify_ids(db,ids,github=self.github))
                    except Exception:
                        db.rollback();self.report({'status':'unavailable'})
        except Exception:self.report({'status':'unavailable'})

    def close(self):
        # Do not join stalled HTTP on the sender or shutdown path.
        with self.lock:
            self.closed=True;self.pending=None;self.event.set()
