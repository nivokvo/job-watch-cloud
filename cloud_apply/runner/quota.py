"""Read the signed-in Codex quota without running a model."""
import json,subprocess
def read_quota(env,command,folder):
    queries=[
        {"id":1,"method":"initialize","params":{"clientInfo":{"name":"job_watch","title":"Job Watch","version":"1.0"}}},
        {"method":"initialized","params":{}},
        {"id":2,"method":"account/rateLimits/read","params":{}}
    ]
    import threading
    with subprocess.Popen([command,"app-server","--listen","stdio://"],stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,env=env,cwd=folder,text=True) as proc:
        timer=threading.Timer(12,proc.kill)
        timer.start()
        try:
            def send(q):
                proc.stdin.write(json.dumps(q)+"\n")
                proc.stdin.flush()
            send(queries[0])
            for line in proc.stdout:
                obj=json.loads(line)
                if obj.get("id")==1:
                    send(queries[1])
                    send(queries[2])
                if obj.get("id")==2:
                    record=obj.get("result",{}).get("rateLimits",{})
                    return [(w.get("windowDurationMins"),w.get("usedPercent"),w.get("resetsAt")) for w in (record.get("primary"),record.get("secondary")) if w]
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                proc.kill()
            timer.cancel()

def remaining(env,command,folder,stats=None):
    try:
        windows=read_quota(env,command,folder) or []
    except (OSError,ValueError,TypeError,AttributeError,subprocess.SubprocessError):
        return None
    if stats is not None:
        stats["windows"]=[dict(minutes=m,used_pct=u,reset=t) for m,u,t in windows]
    used=[n for _,n,_ in windows if type(n) in (float,int) and 0<=n<=100]
    return 100-max(used) if used and len(used)==len(windows) else None
