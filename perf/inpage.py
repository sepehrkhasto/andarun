from playwright.sync_api import sync_playwright, expect
BASE="http://localhost:8765"; PW="mellow-river-quantum-stone-42"; L="form:not(:has([name=invite_code])) "
with sync_playwright() as p:
    br=p.chromium.launch(); a=br.new_context(locale="fa-IR",viewport={"width":390,"height":844}).new_page()
    a.goto(BASE+"/accounts/login/"); a.fill(L+"[name=username]","owner"); a.fill(L+"[name=password]","Owner-pass-12345"); a.click(L+"button[type=submit]")
    expect(a.locator("#setup")).to_be_visible(); a.fill("#key-password",PW); a.fill("#key-password2",PW); a.check("#key-form input[type=checkbox]"); a.click("#key-form button[type=submit]")
    expect(a.locator("#unlock")).to_be_visible(timeout=15000); a.fill("#unlock-password",PW); a.click("#unlock button[type=submit]"); expect(a.locator(".empty")).to_be_visible(timeout=15000)
    xs=[]
    for i in range(12):
        a.fill("#compose-text",f"m{i}")
        xs.append(a.evaluate("""()=>new Promise(res=>{const n=document.querySelectorAll('.msg.mine').length;const t=performance.now();document.getElementById('compose-send').click();
          (function f(){if(document.querySelectorAll('.msg.mine').length>n)res(performance.now()-t);else requestAnimationFrame(f)})()})"""))
        a.wait_for_timeout(500)
    xs.sort(); print("in-page click -> bubble in DOM (ms): median %.1f, max %.1f"%(xs[6],xs[-1]))
    br.close()
