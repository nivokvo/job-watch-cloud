"""One authoritative submission gate shared by both runners. No vacancy data in transit."""
import hashlib
import hmac
import json
import re
import unicodedata
import urllib.request


def digests(secret, v):
    def norm(text):
        return re.sub(r'[\W_]+', '', unicodedata.normalize("NFKC", text or "").casefold())
    tags = ["id:" + str(v["id"])]
    if norm(v.get("company")) and norm(v.get("name")):
        tags.append("role:" + norm(v["company"]) + ":" + norm(v["name"]))
    return [hmac.new(secret.encode(), text.encode(), hashlib.sha256).hexdigest() for text in tags]


def request(base, access, side, op="status", v=None, **options):
    payload = dict(side=side, op=op, **options)
    if v is not None:
        payload["keys"] = digests(access, v)
    req = urllib.request.Request(base + "/pair", json.dumps(payload).encode(),
        headers={"User-Agent":"JobWatch-queue/1.0", "Authorization":access, "Content-Type":"application/json"})
    with urllib.request.urlopen(req,timeout=8) as response:
        return json.load(response)


def cloud(store, op="status", v=None, **options):
    return request(store.base, store.access, "cloud", op, v, **options)


def import_primary(store, flow, db):
    import time
    rows = json.loads(store.get("mac-work"))
    if 0 <= time.time()-rows["at"] < 86400:
        # Public fields must pass the entire pipeline again, including refresh.
        with db:
            return flow.ingest(db, rows["rows"], "pending")
    return 0


def export_pending(store, flow, db):
    import time
    rows = db.execute("""select data from jobs
        where stage in ('ready','gpt','prescore','full','details','gemini')
        order by stage='ready' desc, first desc limit 80""")
    pending = [{k:v[k] for k in flow.FIELDS if k in v}
               for v in (json.loads(row[0]) for row in rows)]
    store.put("cloud-work",json.dumps(dict(at=time.time(),rows=pending)).encode())
