"""Read encrypted Dot review inbox; merge only into the run's disposable config.
No remote private PUT, no model, no browser action, no submission in this module.
"""
import json
import os
import re
import time
from pathlib import Path

UUID=re.compile(r'[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\Z')
TERMINAL=frozenset(('sent','attempted','duplicate','manual','closed','outside','restricted'))
ENTRY_KEYS=frozenset(('name','company','desc','letter','resume','score','track','auto_pct','expires'))


def valid_entry(item,resumes,now):
    return (isinstance(item,dict) and set(item)==ENTRY_KEYS
        and all(isinstance(item[k],str) and item[k].strip() for k in ('name','company','desc','letter','resume'))
        and 100<=len(item['letter'].strip())<=2000 and item['resume'] in resumes
        and type(item['score']) is int and 6<=item['score']<=10
        and item['track'] in ('A','B') and type(item['auto_pct']) is int and 0<=item['auto_pct']<=100
        and (item['track']=='A' or item['auto_pct']>=80)
        and type(item['expires']) in (int,float) and now<item['expires']<=now+4*3600)


def restore(store,db,state,config,resumes,now=None):
    """Returns a per-run plan; ignores malformed/expired/conflicting reviews.
    Caller uses the restored cloud DB and current attempt-state snapshot.
    """
    now=time.time() if now is None else now
    merged=dict(config.get('reviewed_letters',{})); tracked={};accepted=0;skipped=0
    try: listing=store.list_reviews()
    except (OSError,ValueError,TypeError,KeyError,AttributeError):return merged,{},dict(error='inbox_unavailable',accepted=0,skipped=0)
    if not isinstance(listing,list) or len(listing)>12:
        return merged,{},dict(error='inbox_invalid',accepted=0,skipped=0)
    for inbox in listing:
        rid=inbox.get('id') if isinstance(inbox,dict) else None
        if not isinstance(rid,str) or not UUID.fullmatch(rid):
            skipped+=1;continue
        try:
            record=store.read_review(rid)
            entries=record.get('reviewed_letters')
            if record.get('not_sent') is not True or not isinstance(entries,dict) or not 1<=len(entries)<=12:
                raise ValueError('invalid review bundle')
            updates={};ids=set()
            for vid,item in entries.items():
                if not isinstance(vid,str) or not vid.isdecimal() or not valid_entry(item,resumes,now):
                    raise ValueError('invalid entry')
                row=db.execute('select stage,data,checked from jobs where id=?',(vid,)).fetchone()
                if not row:
                    raise ValueError('unknown posting')
                stage,raw,checked=row;ids.add(vid)
                if stage in TERMINAL:
                    continue
                if vid in state.get('attempts',{}) or stage not in ('review_needed','ready'):
                    raise ValueError('not reviewable')
                v=json.loads(raw)
                if not all(item[k]==v.get(k) for k in ('name','company','desc')) or not 0<=now-checked<86400:
                    raise ValueError('posting changed or stale')
                if vid in merged and merged[vid]!=item:
                    raise ValueError('existing manual review conflicts')
                if stage=='ready':
                    d=v.get('_proposal',{})
                    if d.get('generator')!='reviewed' or any(d.get(k)!=item[k] for k in ('letter','resume','score','track','auto_pct')):
                        raise ValueError('existing ready proposal conflicts')
                updates[vid]=item
        except Exception:
            # Never include bundle content or server error strings in logs.
            skipped+=1;continue
        merged.update(updates);tracked[rid]=ids;accepted+=len(updates)
    return merged,tracked,dict(accepted=accepted,skipped=skipped)


def write_run_config(config,merged,path=Path('private.json')):
    """Only called in main.restore's TemporaryDirectory; browser subprocess reads it.
    In-memory candidate.CONF and isolated disk copy stay consistent. Never PUT it.
    """
    updated=dict(config,reviewed_letters=merged)
    tmp=path.with_suffix('.review.tmp')
    fd=os.open(tmp,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
    try:
        with os.fdopen(fd,'w') as f:json.dump(updated,f,ensure_ascii=False)
        os.replace(tmp,path)
    finally:
        if tmp.exists():tmp.unlink()
    config.update(reviewed_letters=merged)


def ack_after_checkpoint(store,db,tracked):
    """Caller has successfully saved queue+state. Keep ready until terminal.
    Failed ACK leaves the idempotent inbox record for the next workflow.
    """
    count=0
    for rid,ids in list(tracked.items()):
        if ids and all((row:=db.execute('select stage from jobs where id=?',(vid,)).fetchone()) is not None and row[0] in TERMINAL for vid in ids):
            try:
                if store.ack_review(rid):
                    del tracked[rid];count+=1
            except (OSError,ValueError,TypeError):
                pass
    return count
