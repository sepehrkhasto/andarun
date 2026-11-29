import sys, json, re, time, statistics, subprocess
from playwright.sync_api import sync_playwright, expect
LABEL = sys.argv[1]; BASE = "http://localhost:8765"; ROOMPW = "mellow-river-quantum-stone-42"
INVITE = re.search(r"[A-Z0-9]{4}(-[A-Z0-9]{4}){3}", open("/tmp/invite.txt").read()).group(0)
LOGIN_U = "form:not(:has([name=invite_code])) [name=username]"; LOGIN_P = "form:not(:has([name=invite_code])) [name=password]"
LOGIN_B = "form:not(:has([name=invite_code])) button[type=submit]"
SU = "form:has([name=invite_code]) "
med = lambda xs: round(statistics.median(xs), 1)
out = {}

def nav_metrics(page):
    return page.evaluate("""() => {
        const n = performance.getEntriesByType('navigation')[0];
        const fcp = performance.getEntriesByName('first-contentful-paint')[0];
        const res = performance.getEntriesByType('resource');
        return { ttfb: Math.round(n.responseStart), dcl: Math.round(n.domContentLoadedEventEnd), load: Math.round(n.loadEventEnd),
                 fcp: fcp ? Math.round(fcp.startTime) : null, requests: res.length + 1,
                 bytes: Math.round(n.encodedBodySize + res.reduce((s, r) => s + r.encodedBodySize, 0)),
                 dom: document.getElementsByTagName('*').length }; }""")

with sync_playwright() as p:
    br = p.chromium.launch()
    # ---- seed: owner sets the key, 400 sealed messages go in through the ORM
    seed = br.new_context(locale="fa-IR").new_page()
    seed.goto(BASE + "/accounts/login/"); seed.fill(LOGIN_U, "owner"); seed.fill(LOGIN_P, "Owner-pass-12345"); seed.click(LOGIN_B)
    expect(seed.locator("#setup")).to_be_visible()
    seed.fill("#key-password", ROOMPW); seed.fill("#key-password2", ROOMPW); seed.check("#key-form input[type=checkbox]"); seed.click("#key-form button[type=submit]")
    expect(seed.locator("#unlock")).to_be_visible(timeout=15000)
    sealed = seed.evaluate("""async (pw) => {
        const box = await import('/static/js/crypto.js');
        const r = await (await fetch('/api/room-key/')).json();
        const t0 = performance.now();
        const key = await box.deriveKey(pw, r.salt, r.iterations);
        const derive = performance.now() - t0;
        const out = [];
        for (let i = 0; i < 400; i++) out.push(await box.encryptMessage(key, r.key_id, 'owner', 'پیام شماره ' + (i + 1) + ' ' + 'سلام دنیا '.repeat(i % 7)));
        return { out, derive }; }""", ROOMPW)
    out["pbkdf2_600k_ms"] = round(sealed["derive"])
    json.dump(sealed["out"], open("/tmp/perf/sealed.json", "w"))
    r = subprocess.run(["bash", "-c", """cd /home/claude/work/andarun && source /home/claude/venv/bin/activate && set -a && . /tmp/e2e.env; set +a; export DEBUG=False ALLOWED_HOSTS=localhost
python manage.py shell -c "
import json
from accounts.models import User
from chat.models import Message
u=User.objects.get(username='owner')
Message.objects.bulk_create([Message(sender=u, iv=s['iv'], ciphertext=s['ciphertext']) for s in json.load(open('/tmp/perf/sealed.json'))])
print(Message.objects.count())" """], capture_output=True, text=True)
    print("seeded:", r.stdout.strip(), r.stderr[-200:])
    seed.context.close()

    # ---- cold page loads (fresh context = empty cache)
    ctx = br.new_context(locale="fa-IR", viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True, device_scale_factor=2)
    a = ctx.new_page()
    errs = []; a.on("console", lambda m: errs.append(m.text) if m.type in ("error", "warning") else None); a.on("pageerror", lambda e: errs.append(str(e)))
    a.goto(BASE + "/accounts/login/", wait_until="load"); a.wait_for_timeout(300)
    out["login_cold"] = nav_metrics(a)
    a.goto(BASE + "/accounts/login/", wait_until="load"); a.wait_for_timeout(300)
    out["login_warm"] = nav_metrics(a)
    a.fill(LOGIN_U, "owner"); a.fill(LOGIN_P, "Owner-pass-12345")
    t = time.time(); a.click(LOGIN_B); expect(a.locator("#unlock")).to_be_visible(timeout=15000)
    out["login_submit_to_unlock_screen_ms"] = round((time.time() - t) * 1000)
    a.wait_for_timeout(300); out["room_page_warm"] = nav_metrics(a)

    # ---- unlock -> first messages (includes PBKDF2), then memory
    t = time.time(); a.fill("#unlock-password", ROOMPW); a.click("#unlock button[type=submit]")
    expect(a.locator(".msg").first).to_be_visible(timeout=30000)
    out["unlock_click_to_first_message_ms"] = round((time.time() - t) * 1000)
    a.wait_for_timeout(500)
    out["messages_in_dom"] = a.locator(".msg").count()
    out["dom_nodes_room"] = a.evaluate("document.getElementsByTagName('*').length")
    out["js_heap_mb"] = a.evaluate("Math.round(performance.memory.usedJSHeapSize/1048576*10)/10")

    # ---- API timings from the page (what the browser really sees)
    out["api"] = a.evaluate("""async () => {
        const time = async (url, n = 20) => { const xs = []; for (let i = 0; i < n; i++) { const t = performance.now(); const r = await fetch(url); await r.arrayBuffer(); xs.push(performance.now() - t); await new Promise(r => setTimeout(r, 600)); } xs.sort((a, b) => a - b); return { median: +xs[Math.floor(n / 2)].toFixed(1), p95: +xs[Math.floor(n * .95)].toFixed(1) }; };
        const last = (await (await fetch('/api/messages/?tail=1')).json()).messages[0].id;
        const body = await (await fetch('/api/messages/?tail=50')).text();
        return { poll_empty: await time('/api/messages/?after=' + last, 12), tail50: await time('/api/messages/?tail=50', 12), tail50_bytes: body.length }; }""")

    # ---- send latency: click -> bubble appears (own)
    send = []
    for i in range(6):
        n0 = a.locator(".msg.mine").count()
        a.fill("#compose-text", f"قدم {i}")
        t = time.time(); a.click("#compose-send")
        a.wait_for_function("n => document.querySelectorAll('.msg.mine').length > n", arg=n0, timeout=10000, polling="raf")
        send.append((time.time() - t) * 1000); a.wait_for_timeout(400)
    out["send_click_to_own_bubble_ms"] = {"median": med(send), "all": [round(x) for x in send]}

    # ---- receive latency: user B sends, A sees (real polling)
    b = br.new_context(locale="fa-IR", viewport={"width": 390, "height": 844}).new_page()
    b.goto(BASE + "/accounts/signup/")
    b.fill(SU + "[name=invite_code]", INVITE); b.fill(SU + "[name=username]", "reza")
    b.fill(SU + "[name=password1]", "Reza-long-pass-987"); b.fill(SU + "[name=password2]", "Reza-long-pass-987")
    b.check(SU + "input[type=checkbox]"); b.click(SU + "button[type=submit]")
    expect(b.locator("#unlock")).to_be_visible(timeout=15000)
    b.fill("#unlock-password", ROOMPW); b.click("#unlock button[type=submit]")
    expect(b.locator("#room")).to_be_visible(timeout=20000); b.wait_for_timeout(1500)
    a.evaluate("""() => { window.__seen = {}; new MutationObserver(ms => { for (const m of ms) for (const n of m.addedNodes) { const t = n.textContent || ''; const k = t.match(/R\\d+/); if (k && !window.__seen[k[0]]) window.__seen[k[0]] = Date.now(); } }).observe(document.getElementById('messages'), {childList: true, subtree: true}); }""")
    recv = []
    for i in range(8):
        tag = f"R{i}"
        b.fill("#compose-text", f"{tag} سلام")
        t0 = b.evaluate("Date.now()"); b.click("#compose-send")
        a.wait_for_function(f"() => window.__seen['{tag}']", timeout=15000, polling=50)
        recv.append(a.evaluate(f"window.__seen['{tag}']") - t0)
        a.wait_for_timeout(4000 if i % 2 else 1700)      # vary phase against the poll timer
    out["receive_b_send_to_a_sees_ms"] = {"median": med(recv), "max": max(recv), "min": min(recv), "all": recv}
    out["console_errors"] = errs or "none"
    br.close()
json.dump(out, open(f"/tmp/perf/{LABEL}.json", "w"), ensure_ascii=False, indent=1)
print(json.dumps(out, ensure_ascii=False, indent=1))
