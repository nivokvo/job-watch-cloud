"""Private state. Never include a service response, credentials or job details in CI logs."""
import json, os, urllib.request, time, re
from cryptography.hazmat.primitives.ciphers.aead import AESGCM


class Store:
    def __init__(self, config):
        self.base = config["url"]
        self.access = "Bearer " + config["token"]
        self.cipher = AESGCM(bytes.fromhex(config["key"]))


    def request(self, name, data=None, method=None, extra_headers=None):
        for i in range(3):
            try:
                req = urllib.request.Request(self.base + "/" + name, data=data, method=method,
                    headers={"User-Agent":"JobWatch-queue/1.0", "Authorization": self.access, "Content-Type":"application/octet-stream"} | (extra_headers or {}))
                with urllib.request.urlopen(req,timeout=75 if name=="score" else 45) as result:
                    return result.read()
            except OSError:
                if i==2 or name=="score":
                    raise
                time.sleep(2**i)

    def put(self, name, data):
        nonce = os.urandom(12)
        payload = nonce + self.cipher.encrypt(nonce, data, name.encode())
        if not json.loads(self.request(name, payload, "PUT")).get("ok"):
            raise RuntimeError("Storage unavailable")

    def get(self, name):
        raw = self.request(name)
        return self.cipher.decrypt(raw[:12], raw[12:], name.encode())

    def control(self, **props):
        return json.loads(self.request("control", json.dumps(props).encode() if props else None))

    @staticmethod
    def review_path(rid):
        if not isinstance(rid,str) or not re.fullmatch(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}",rid):
            raise ValueError("invalid review id")
        return "review-inbox/"+rid

    def list_reviews(self):
        return json.loads(self.request("review-inbox",method="GET"))["items"]

    def read_review(self,rid):
        # Separate scoped route uses TLS+authenticated storage, not the broad
        # private-state cipher. The review contains public posting and letter only.
        return json.loads(self.request(self.review_path(rid),method="GET"))

    def ack_review(self,rid):
        return json.loads(self.request(self.review_path(rid),method="DELETE")).get("ok") is True

    def publish_shortlist(self,items,generated=None):
        if not isinstance(items,dict) or not isinstance(items.get("candidates"),list) or len(items["candidates"])>12:
            raise ValueError("Invalid shortlist")
        generated=int(time.time()*1000) if generated is None else generated
        path="dot-shortlist"
        raw=json.dumps(items,ensure_ascii=False).encode()
        result=json.loads(self.request(path,raw,"PUT",{"X-Shortlist-Generated":str(generated),"X-Review-Expires":str(generated+4*3600*1000)}))
        if result.get("ok") is not True:raise ValueError("Shortlist write failed")
