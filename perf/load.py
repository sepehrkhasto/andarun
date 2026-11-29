import threading, time, json, re, os, base64, statistics, subprocess, requests
BASE="http://localhost:8765"; USERS=8; SECS=45
def orm(code):
    r=subprocess.run(["bash","-c",f"""cd /home/claude/work/andarun && source /home/claude/venv/bin/activate && set -a && . /tmp/e2e.env; set +a; export DEBUG=False ALLOWED_HOSTS=localhost
python manage.py shell -c "{code}" """],capture_output=True,text=True); return r.stdout.strip().splitlines()[-1]
key_id=int(orm("""import os,base64;from accounts.models import User;from chat.models import RoomKey
b=lambda n: base64.b64encode(os.urandom(n)).decode()
k=RoomKey.objects.create(salt=b(16),iterations=600000,check_iv=b(12),check_ciphertext=b(48))
[User.objects.create_user('load%d'%i,'Load-pass-%d-xyz'%i) for i in range(8)];print(k.id)"""))
def cookies(resp, jar):
    for h in resp.raw.headers.getlist("Set-Cookie"):
        n,v=h.split(";")[0].split("=",1); jar[n]=v
def login(i):
    jar={}; s=requests.Session()
    r=s.get(BASE+"/accounts/login/"); cookies(r,jar)
    tok=re.search(r'name="csrfmiddlewaretoken" value="([^"]+)"',r.text).group(1)
    r=s.post(BASE+"/accounts/login/",data={"username":f"load{i}","password":f"Load-pass-{i}-xyz","csrfmiddlewaretoken":tok},headers={"Cookie":"; ".join(f"{k}={v}" for k,v in jar.items()),"Referer":BASE+"/accounts/login/"},allow_redirects=False)
    cookies(r,jar); assert r.status_code==302,(r.status_code,r.text[:200])
    r=s.get(BASE+"/",headers={"Cookie":"; ".join(f"{k}={v}" for k,v in jar.items())}); 
    csrf=re.search(r'name="csrf-token" content="([^"]+)"',r.text).group(1)
    return s,jar,csrf
lat={"poll":[],"send":[]}; errs={}; lock=threading.Lock(); stop=time.time()+SECS
def rec(kind,ms,code):
    with lock:
        lat[kind].append(ms)
        if code>=400: errs[(kind,code)]=errs.get((kind,code),0)+1
def worker(i):
    s,jar,csrf=login(i); ck=lambda: {"Cookie":"; ".join(f"{k}={v}" for k,v in jar.items())}
    last=0; nxt=time.time()+i*0.5
    while time.time()<stop:
        t=time.perf_counter(); r=s.get(f"{BASE}/api/messages/?after={last}",headers=ck()); rec("poll",(time.perf_counter()-t)*1000,r.status_code)
        if r.status_code==200:
            d=r.json()
            if d["messages"]: last=d["messages"][-1]["id"]
        if time.time()>=nxt:     # each user writes about every 4 s
            body={"key_id":key_id,"iv":base64.b64encode(os.urandom(12)).decode(),"ciphertext":base64.b64encode(os.urandom(256+16)).decode()}
            t=time.perf_counter(); r=s.post(BASE+"/api/messages/",json=body,headers={**ck(),"X-CSRFToken":csrf,"Referer":BASE+"/"}); rec("send",(time.perf_counter()-t)*1000,r.status_code); nxt=time.time()+4
        time.sleep(1.2)
logins=[]
def run(i):
    worker(i)
ths=[threading.Thread(target=run,args=(i,)) for i in range(USERS)]
pid=subprocess.run(["pgrep","-f","runserver 8765"],capture_output=True,text=True).stdout.split()[0]
def cpu_mem():
    st=open(f"/proc/{pid}/stat").read().split(); ticks=int(st[13])+int(st[14]); rss=int(open(f"/proc/{pid}/statm").read().split()[1])*4096/1048576; return ticks,rss
t0=time.time(); c0,m0=cpu_mem()
for t in ths: t.start()
for t in ths: t.join()
c1,m1=cpu_mem(); wall=time.time()-t0
q=lambda xs,p: round(sorted(xs)[int(len(xs)*p)],1)
res={"users":USERS,"seconds":round(wall),"requests":{k:len(v) for k,v in lat.items()},
 "poll_ms":{"median":round(statistics.median(lat["poll"]),1),"p95":q(lat["poll"],.95),"max":round(max(lat["poll"]),1)},
 "send_ms":{"median":round(statistics.median(lat["send"]),1),"p95":q(lat["send"],.95),"max":round(max(lat["send"]),1)},
 "errors":{f"{k[0]}:{k[1]}":v for k,v in errs.items()} or "none",
 "server_cpu_percent_of_one_core":round((c1-c0)/os.sysconf("SC_CLK_TCK")/wall*100,1),"server_rss_mb":[round(m0),round(m1)],
 "messages_stored":int(orm("from chat.models import Message;print(Message.objects.count())"))}
print(json.dumps(res,indent=1)); json.dump(res,open("/tmp/perf/load.json","w"),indent=1)
