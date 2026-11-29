import sys, json, re, time, statistics, subprocess
from playwright.sync_api import sync_playwright, expect
LABEL=sys.argv[1]; BASE="http://localhost:8765"; ROOMPW="mellow-river-quantum-stone-42"
L="form:not(:has([name=invite_code])) "
INVITE=re.search(r"[A-Z0-9]{4}(-[A-Z0-9]{4}){3}", open("/tmp/invite.txt").read()).group(0)
med=lambda xs: round(statistics.median(xs),1)
out={}
def orm(code):
    r=subprocess.run(["bash","-c",f"""cd /home/claude/work/andarun && source /home/claude/venv/bin/activate && set -a && . /tmp/e2e.env; set +a; export DEBUG=False ALLOWED_HOSTS=localhost
python manage.py shell -c "{code}" """],capture_output=True,text=True); return (r.stdout+r.stderr).strip()
def login(pg):
    pg.goto(BASE+"/accounts/login/"); pg.fill(L+"[name=username]","owner"); pg.fill(L+"[name=password]","Owner-pass-12345"); pg.click(L+"button[type=submit]")
with sync_playwright() as p:
    br=p.chromium.launch()
    seed=br.new_context(locale="fa-IR").new_page(); login(seed)
    expect(seed.locator("#setup")).to_be_visible()
    seed.fill("#key-password",ROOMPW); seed.fill("#key-password2",ROOMPW); seed.check("#key-form input[type=checkbox]"); seed.click("#key-form button[type=submit]")
    expect(seed.locator("#unlock")).to_be_visible(timeout=15000)
    t=time.time()
    sealed=seed.evaluate("""async (pw)=>{const box=await import('/static/js/crypto.js');const r=await (await fetch('/api/room-key/')).json();
      const key=await box.deriveKey(pw,r.salt,r.iterations);const out=[];
      for(let i=0;i<10000;i++) out.push(await box.encryptMessage(key,r.key_id,'owner','پیام شماره '+(i+1)+' '+'سلام دنیا '.repeat(i%7)));return out}""",ROOMPW)
    out["encrypt_10000_messages_ms"]=round((time.time()-t)*1000); seed.context.close()
    json.dump(sealed,open("/tmp/perf/sealed10k.json","w"))
    done=0
    def grow(n):
        global done
        json.dump(sealed[done:n],open("/tmp/perf/chunk.json","w"))
        print(orm("import json;from accounts.models import User;from chat.models import Message;u=User.objects.get(username='owner');Message.objects.bulk_create([Message(sender=u,iv=s['iv'],ciphertext=s['ciphertext']) for s in json.load(open('/tmp/perf/chunk.json'))]);print(Message.objects.count())"))
        done=n
    for N in (100,1000,10000):
        grow(N); r={}
        ctx=br.new_context(locale="fa-IR",viewport={"width":390,"height":844},is_mobile=True,has_touch=True,device_scale_factor=2); a=ctx.new_page()
        errs=[]; a.on("pageerror",lambda e: errs.append(str(e)))
        login(a); expect(a.locator("#unlock")).to_be_visible(timeout=15000)
        a.fill("#unlock-password",ROOMPW); t=time.time(); a.click("#unlock button[type=submit]")
        expect(a.locator(".msg").first).to_be_visible(timeout=30000); r["unlock_to_first_message_ms"]=round((time.time()-t)*1000)
        a.wait_for_timeout(600)
        r["dom_nodes_at_open"]=a.evaluate("document.getElementsByTagName('*').length"); cdp0=ctx.new_cdp_session(a); cdp0.send("Performance.enable"); heap=lambda: round(next(m["value"] for m in cdp0.send("Performance.getMetrics")["metrics"] if m["name"]=="JSHeapUsedSize")/1048576,1); r["heap_mb_at_open"]=heap()
        r["api_tail50_ms"]=a.evaluate("""async()=>{const xs=[];for(let i=0;i<10;i++){const t=performance.now();await (await fetch('/api/messages/?tail=50')).arrayBuffer();xs.push(performance.now()-t);await new Promise(r=>setTimeout(r,700))}xs.sort((a,b)=>a-b);return +xs[5].toFixed(1)}""")
        clicks=[]
        for i in range(min(20,(N-50+49)//50)):
            n0=a.locator(".msg").count(); t=time.time(); a.locator(".older button").click()
            a.wait_for_function("n=>document.querySelectorAll('.msg').length>n",arg=n0,timeout=20000,polling="raf"); clicks.append((time.time()-t)*1000)
        if clicks: r["older_page_click_ms"]={"first":round(clicks[0]),"last":round(clicks[-1]),"median":med(clicks),"pages":len(clicks)}
        r["messages_in_dom_after"]=a.locator(".msg").count(); r["dom_nodes_after"]=a.evaluate("document.getElementsByTagName('*').length")
        r["heap_mb_after"]=heap()
        r["scroll_frames"]=a.evaluate("""()=>new Promise(res=>{const l=document.getElementById('messages');l.scrollTop=l.scrollHeight;let last=performance.now(),fr=[],n=0;
          function step(t){fr.push(t-last);last=t;l.scrollTop-=600;if(++n<90)requestAnimationFrame(step);else{fr.sort((a,b)=>a-b);res({frames:fr.length,median:+fr[45].toFixed(1),p95:+fr[Math.floor(fr.length*.95)].toFixed(1),over_33ms:fr.filter(x=>x>33.4).length})}}requestAnimationFrame(step)})""")
        r["errors"]=errs or "none"; out[f"N={N}"]=r; ctx.close()
    # ---- idle receive latency (nobody active for >30s)
    ctx=br.new_context(locale="fa-IR",viewport={"width":390,"height":844}); a=ctx.new_page(); login(a); expect(a.locator("#unlock")).to_be_visible(timeout=15000)
    a.fill("#unlock-password",ROOMPW); a.click("#unlock button[type=submit]"); expect(a.locator(".msg").first).to_be_visible(timeout=30000)
    b=br.new_context(locale="fa-IR").new_page(); b.goto(BASE+"/accounts/signup/")
    SU="form:has([name=invite_code]) "
    b.fill(SU+"[name=invite_code]",INVITE); b.fill(SU+"[name=username]","reza"); b.fill(SU+"[name=password1]","Reza-long-pass-987"); b.fill(SU+"[name=password2]","Reza-long-pass-987"); b.check(SU+"input[type=checkbox]"); b.click(SU+"button[type=submit]")
    expect(b.locator("#unlock")).to_be_visible(timeout=15000); b.fill("#unlock-password",ROOMPW); b.click("#unlock button[type=submit]"); expect(b.locator("#room")).to_be_visible(timeout=20000)
    a.evaluate("""()=>{window.__seen={};new MutationObserver(ms=>{for(const m of ms)for(const n of m.addedNodes){const k=(n.textContent||'').match(/I\\d+/);if(k&&!window.__seen[k[0]])window.__seen[k[0]]=Date.now()}}).observe(document.getElementById('messages'),{childList:true,subtree:true})}""")
    idle=[]
    for i in range(4):
        a.wait_for_timeout(34000+i*700)       # longer than the 30 s busy window, and shifting phase
        b.fill("#compose-text",f"I{i} ok"); t0=b.evaluate("Date.now()"); b.click("#compose-send")
        a.wait_for_function(f"()=>window.__seen['I{i}']",timeout=15000,polling=50); idle.append(a.evaluate(f"window.__seen['I{i}']")-t0)
    out["receive_after_idle_ms"]={"median":med(idle),"max":max(idle),"all":idle}
    # ---- reconnection: A offline for 6s, B sends meanwhile, A also sends offline
    n_before=a.locator(".msg").count()
    ctx.set_offline(True)
    a.fill("#compose-text","OFF1 فرستاده‌شده آفلاین"); a.click("#compose-send"); a.wait_for_timeout(300)
    out["offline_pending_shown"]=a.locator(".msg.pending").count()
    b.fill("#compose-text","OFF2 از B وقتی A آفلاین بود"); b.click("#compose-send")
    a.wait_for_timeout(6000); ctx.set_offline(False); t0=time.time()
    a.wait_for_function("()=>document.body.innerText.includes('OFF2') && !document.querySelector('.msg.pending')",timeout=40000,polling=100)
    out["offline_recovery_ms"]=round((time.time()-t0)*1000)
    a.wait_for_timeout(1500)
    out["offline_copies"]={"OFF1_in_A":a.locator(".msg:has-text('OFF1')").count(),"OFF2_in_A":a.locator(".msg:has-text('OFF2')").count(),"OFF1_in_B":b.locator(".msg:has-text('OFF1')").count(),"broken_in_A":a.locator(".msg.broken").count()}
    ctx.close()
    # ---- slow network: 400 ms RTT, 400 kbit/s
    ctx=br.new_context(locale="fa-IR",viewport={"width":390,"height":844}); a=ctx.new_page(); login(a); expect(a.locator("#unlock")).to_be_visible(timeout=15000)
    cdp=ctx.new_cdp_session(a); cdp.send("Network.enable"); cdp.send("Network.emulateNetworkConditions",{"offline":False,"latency":400,"downloadThroughput":50000,"uploadThroughput":50000})
    a.fill("#unlock-password",ROOMPW); t=time.time(); a.click("#unlock button[type=submit]"); expect(a.locator(".msg").first).to_be_visible(timeout=60000)
    slow={"unlock_to_first_message_ms":round((time.time()-t)*1000)}
    n0=a.locator(".msg.mine").count(); a.fill("#compose-text","slow net"); t=time.time(); a.click("#compose-send")
    a.wait_for_selector(".msg.pending",timeout=5000); slow["bubble_visible_ms"]=round((time.time()-t)*1000)
    a.wait_for_function("n=>document.querySelectorAll('.msg.mine').length>n && !document.querySelector('.msg.pending')",arg=n0,timeout=30000,polling=100); slow["confirmed_ms"]=round((time.time()-t)*1000)
    out["slow_network_400ms_rtt_50KBps"]=slow
    br.close()
json.dump(out,open(f"/tmp/perf/{LABEL}2.json","w"),ensure_ascii=False,indent=1); print(json.dumps(out,ensure_ascii=False,indent=1))
