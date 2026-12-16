"""Phase 2a UI checks: touch targets and touch-action, rAF-only drawing, one trigger path, the status strip, layouts.
Self-contained: every request is answered by page.route, so nothing listens on port 8753.
Run: CHROME=/path/to/chromium python3 tests/ui_touch.py [screenshot dir]"""
import os, sys, json
from pathlib import Path
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent
SHOTS = sys.argv[1] if len(sys.argv) > 1 else None
HTML = (ROOT / "ELI.html").read_text()
LOCAL = "http://127.0.0.1:8753/"           # the desktop origin (local === true), served by the route below
CLOUD = "https://studio.eli.test/"         # a cloud-build page with the eli-cloud meta
CLOUD_HTML = HTML.replace("<meta charset=utf-8>", "<meta charset=utf-8><meta name=eli-cloud content=1>", 1)
PLAN = dict(ready=True, tracks=16, customer=False, active=False, plan=None, renews=None, cancel_at_period_end=False,
            trialing=False, duplicate=False, past_due=False, trial_days=7, beta={"enabled": True},
            plans=[{"id": "month", "amount": 499, "currency": "usd", "interval": "month"},
                   {"id": "year", "amount": 3900, "currency": "usd", "interval": "year"},
                   {"id": "lifetime", "amount": 7900, "currency": "usd", "interval": None}],
            terms_url="https://eliworkstation.com/terms", support_email="help@eliworkstation.com")
FORK = "python main.py sync --fork demo"


def serve(page, api, calls):
    """api: {path: body | callable(request) -> body}. Unknown desktop POSTs get 404 like an older server."""
    def handle(route):
        req = route.request
        url = req.url.split("#")[0]
        if url.split("?")[0] in (LOCAL, CLOUD, LOCAL + "ELI.html"):
            return route.fulfill(body=CLOUD_HTML if url.startswith(CLOUD) else HTML, content_type="text/html")
        path = url.split("/", 3)[3].split("?")[0]
        calls.append((req.method, path))
        if path in api:
            body = api[path](req) if callable(api[path]) else api[path]
            return route.fulfill(json=body)
        if path == "api/plan": return route.fulfill(json=PLAN)
        return route.fulfill(status=404, body="Not found")
    page.route("**/*", handle)


with sync_playwright() as pw:
    b = pw.chromium.launch(executable_path=os.environ["CHROME"], args=["--no-sandbox", "--autoplay-policy=no-user-gesture-required"])
    errors = []

    def new(viewport=(1366, 768), url=LOCAL, api=None, calls=None, init=None, **kw):
        c = b.new_context(viewport={"width": viewport[0], "height": viewport[1]}, locale="en-US", timezone_id="UTC", **kw)
        t = c.new_page(); t.on("pageerror", lambda e: errors.append(str(e)))
        if init: t.add_init_script(init)
        serve(t, api or {}, calls if calls is not None else [])
        t.goto(url); t.wait_for_function("document.querySelectorAll('#pads button').length===16")
        return c, t

    # 1. Drawing happens only in requestAnimationFrame: clock and hits record state, the frame paints it.
    hold = "window.__q=[];window.requestAnimationFrame=cb=>{__q.push(cb);return __q.length};window.__run=()=>{let q=__q;__q=[];q.forEach(f=>f(performance.now()))}"
    c, t = new(init=hold)
    t.evaluate("__run()")
    before = t.text_content("#meter")
    t.evaluate("start()"); t.wait_for_function("uiDraw.step!==null||__q.length>0", polling=100, timeout=5000)  # rAF is held, so poll on a timer
    t.wait_for_timeout(400)
    assert t.text_content("#meter") == before, "meter changed outside requestAnimationFrame"
    step = t.evaluate("uiDraw.step"); assert step, "clock did not record a step"
    t.evaluate("__run()"); assert t.text_content("#meter").endswith(f"{1 + (step[0] >> 4)} • {step[0] % 16 + 1}"), t.text_content("#meter")
    t.wait_for_function("/\\d+ • \\d+$/.test(document.querySelector('#meter').textContent)", polling=100)
    t.evaluate("stop()"); t.evaluate("__run()")
    t.evaluate("hit(2)")
    assert not t.evaluate("document.querySelector('#p2').classList.contains('hit')"), "pad flash painted outside rAF"
    t.evaluate("__run()"); assert t.evaluate("document.querySelector('#p2').classList.contains('hit')")
    t.wait_for_timeout(150); t.evaluate("__run()")
    assert not t.evaluate("document.querySelector('#p2').classList.contains('hit')"), "flash did not clear on a later frame"
    c.close()
    print("PASS rAF-only drawing: meter, playhead and pad flash paint in animation frames")

    # 2. One trigger path: pointer, touch (two fingers), keyboard, focused-pad Enter and MIDI all reach hit() exactly once.
    count = "(()=>{window.__hits=[];let h=hit;window.hit=(i,v,m)=>{__hits.push([i,!!m]);return h(i,v,m)}})()"
    c, t = new(has_touch=True)
    t.evaluate(count)
    t.click("#p0"); assert t.evaluate("__hits") == [[0, False]], t.evaluate("__hits")
    t.click("#p1", button="right"); assert t.evaluate("__hits.length") == 1, "right click triggered a pad"
    t.evaluate("__hits=[]"); t.keyboard.press(t.evaluate("keys[3]")); assert t.evaluate("__hits") == [[3, False]]
    t.evaluate("__hits=[]"); t.focus("#p5"); t.keyboard.press("Enter"); assert t.evaluate("__hits") == [[5, False]], t.evaluate("__hits")
    t.evaluate("__hits=[]; receive({data:[144,notes[6],100],timeStamp:0})"); assert t.evaluate("__hits") == [[6, True]]
    t.evaluate("__hits=[]")
    cdp = c.new_cdp_session(t)
    pts = []
    for i in (0, 9):
        bb = t.locator(f"#p{i}").bounding_box(); pts.append({"x": bb["x"] + bb["width"] / 2, "y": bb["y"] + bb["height"] / 2, "id": i})
    cdp.send("Input.dispatchTouchEvent", {"type": "touchStart", "touchPoints": pts})
    cdp.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})
    t.wait_for_timeout(100)
    assert sorted(h[0] for h in t.evaluate("__hits")) == [0, 9], ("multi-touch", t.evaluate("__hits"))
    ta = t.evaluate("[getComputedStyle(document.querySelector('#pads')).touchAction, getComputedStyle(document.querySelector('#p0')).touchAction, getComputedStyle(document.querySelector('header button')).touchAction]")
    assert ta == ["none", "none", "manipulation"], ta
    # Plugins tab (index 13, from peer/plugin-rack): its own container; a missing plugins.js is reported, not thrown.
    t.evaluate("switchTo(13)"); t.wait_for_timeout(300)
    assert t.evaluate("document.querySelectorAll('nav button').length===14 && $('panel').hidden && !$('plugrack').hidden")
    t.evaluate("switchTo(0)"); assert t.evaluate("!$('panel').hidden && $('plugrack').hidden")
    c.close()
    print("PASS one trigger path: mouse, two-finger touch, key, Enter on a focused pad and MIDI each fire hit() once")

    # 3. Coarse pointer: 44 px targets (matrix 36 px); fine pointer keeps today's sizes.
    for vp in ((390, 844), (1024, 600)):
        c, t = new(vp, has_touch=True, is_mobile=True)
        assert t.evaluate("matchMedia('(pointer:coarse)').matches")
        for tab in (0, 3, 7, 11, 13):
            t.evaluate(f"switchTo({tab})")
            small = t.evaluate("""[...document.querySelectorAll('header button,nav button,.rail button,#banks button,#banks select,article button,article select,#pads button')]
              .filter(e=>e.offsetParent&&!e.closest('#matrix,#plans')).map(e=>[e.textContent.trim().slice(0,20),e.getBoundingClientRect().height]).filter(x=>x[1]<43.5)""")
            assert not small, (vp, tab, small)
        c.close()
    c, t = new((1366, 768))
    assert t.evaluate("getComputedStyle(document.querySelector('header button')).minHeight") == "42px"
    c.close()
    print("PASS touch targets: 44 px under a coarse pointer at 390x844 and 1024x600; desktop unchanged")

    # 4. Status strip (desktop): save state, Axiom0 only when the server verifies, Ollama fallback, AWS outbox, no auto-fork.
    sync = {"state": "pending", "pending_count": 3, "local_tip": {"revision": 4}, "remote_head": None, "conflict": None,
            "choices": [], "commands": {"status": "python main.py sync --status", "fork": FORK}}
    caps = {"adapters": {"aws": {"available": False}}}
    calls = []
    api = {"save": lambda r: {"revision": 4, "verified": {"ok": True, "head": "ab12"}}, "suggest": {"bpm": 92, "fallback": True},
           "sync_status": lambda r: sync, "capabilities": lambda r: caps}
    c, t = new(api=api, calls=calls)
    badge = lambda k: t.evaluate(f"document.querySelector('[data-badge={k}]')?.textContent ?? null")
    t.wait_for_function("document.querySelector('[data-badge=save]')")
    assert badge("save") == "Local-first" and badge("axiom") is None and badge("ollama") is None and badge("cloud") is None
    t.evaluate("api('save',{name:'demo'})"); t.wait_for_function("document.querySelector('[data-badge=axiom]')")
    assert badge("axiom") == "Axiom0 • verified" and badge("save").startswith("Disk • saved")
    t.wait_for_function("document.querySelector('[data-badge=aws]')?.textContent==='Local • 3 saved'")
    t.evaluate("dirty=true"); t.wait_for_function("document.querySelector('[data-badge=save]').textContent==='Disk • unsaved'", timeout=3000)
    t.evaluate("api('suggest',{})"); t.wait_for_function("document.querySelector('[data-badge=ollama]')?.textContent==='Ollama • local defaults'")
    api["save"] = lambda r: {"revision": 5}  # an older server without verify: badge stays as last reported, never invented
    caps["adapters"]["aws"]["available"] = True
    t.evaluate("awsAvailable=undefined; pollSync()"); t.wait_for_function("document.querySelector('[data-badge=aws]')?.textContent==='AWS • 3 queued'")
    sync.update(state="failed"); t.evaluate("pollSync()"); t.wait_for_function("document.querySelector('[data-badge=aws]')?.textContent==='AWS • review needed'")
    sync.update(state="conflict_fork_required", conflict={"revision": 6, "base_revision": 4})
    t.evaluate("pollSync()"); t.wait_for_function("document.querySelector('[data-badge=aws]')?.getAttribute('role')==='button'")
    n = len(calls); t.click("[data-badge=aws]")
    t.wait_for_function("document.querySelector('#msg').textContent.includes('Sync conflict')")
    assert FORK in t.text_content("#msg") and "local work is kept" in t.text_content("#msg")
    assert not any("fork" in p for _, p in calls[n:]), calls[n:]
    sync.update(state="synced", pending_count=0); t.evaluate("pollSync()"); t.wait_for_function("document.querySelector('[data-badge=aws]')?.textContent==='AWS • synced'")
    order = t.evaluate("[...document.querySelectorAll('#badges span')].map(e=>e.dataset.badge)")
    assert order == ["save", "axiom", "ollama", "aws"], order
    api["sync_status"] = lambda r: (_ for _ in ()).throw(Exception())
    c.close()
    calls = []
    c, t = new(api={"suggest": {"bpm": 92, "fallback": False}}, calls=calls)  # older desktop server: no sync_status
    t.wait_for_timeout(300)
    t.evaluate("api('suggest',{})"); t.wait_for_function("document.querySelector('[data-badge=ollama]')?.textContent==='Ollama • ready'")
    t.evaluate("pollSync()"); t.wait_for_timeout(300)
    assert badge("aws") is None and badge("axiom") is None
    t.evaluate("eliHost.cloudStatus('should not show')"); t.wait_for_timeout(50); assert badge("cloud") is None
    c.close()
    print("PASS status strip: save states, Axiom0 only on verify, Ollama fallback flag, AWS outbox states, conflict explained, never forks")

    # 5. Cloud build: browser saves, no desktop sync polling, Cloud badge from eliHost.cloudStatus.
    calls = []
    c, t = new(url=CLOUD, calls=calls)
    t.wait_for_function("cloudMode===true"); t.evaluate("studioReady")
    t.wait_for_function("document.querySelector('[data-badge=save]')")
    assert badge("save") == "Local-first"
    t.evaluate("eliHost.cloudStatus('saved','')"); t.wait_for_function("document.querySelector('[data-badge=cloud]')?.textContent==='Cloud • saved'")
    t.evaluate("eliHost.cloudStatus('offline','warn')"); t.wait_for_function("document.querySelector('[data-badge=cloud]')?.className==='warn'")
    t.evaluate("eliHost.cloudStatus('<img src=x onerror=alert(1)>','bad')")
    assert t.evaluate("document.querySelector('[data-badge=cloud] img')") is None
    t.evaluate("eliHost.cloudStatus(null)"); t.wait_for_function("!document.querySelector('[data-badge=cloud]')")
    t.evaluate("pollSync()"); t.wait_for_timeout(200)
    assert not any(p in ("sync_status", "capabilities") for _, p in calls), calls
    c.close()
    print("PASS cloud build: Cloud badge via eliHost.cloudStatus (text only), no desktop sync calls")

    # 6. Layouts: no horizontal overflow, header/nav/pads/panel/footer visible; Plans Restore reachable at 1024x600.
    for vp in ((390, 844), (1024, 600), (1366, 768), (1920, 1080)):
        for tab in (0, 7):
            touch = vp[0] < 1100
            c, t = new(vp, has_touch=touch, is_mobile=vp[0] < 500)
            t.evaluate(f"switchTo({tab})"); t.evaluate("hit(0)"); t.wait_for_timeout(50)
            over = t.evaluate("document.documentElement.scrollWidth - innerWidth")
            assert over <= 0, (vp, tab, "horizontal overflow", over)
            for sel in ("header", "nav", "#pads", "article", "footer"):
                assert t.locator(sel).first.is_visible(), (vp, sel)
            clipped = t.evaluate("""[...document.querySelectorAll('header button,nav button')].filter(e=>e.offsetParent&&e.scrollWidth>e.clientWidth+1).map(e=>e.textContent)""")
            assert not clipped, (vp, tab, "clipped labels", clipped)
            if SHOTS: t.screenshot(path=f"{SHOTS}/layout_{vp[0]}x{vp[1]}_tab{tab}.png", full_page=True)
            c.close()
    c, t = new((1024, 600), url=CLOUD)
    t.wait_for_function("cloudMode===true"); t.evaluate("studioReady"); t.evaluate("openPlans()")
    t.wait_for_function("document.querySelector('#plans')?.open")
    inside = t.evaluate("""(()=>{let d=document.querySelector('#plans'),r=[...d.querySelectorAll('button')].find(b=>b.textContent==='Restore').getBoundingClientRect(),
      box=d.getBoundingClientRect();return d.scrollTop===0&&r.bottom<=box.bottom&&r.bottom<=innerHeight})()""")
    assert inside, "Restore needs scrolling at 1024x600"
    if SHOTS: t.screenshot(path=f"{SHOTS}/plans_compact_1024x600.png")
    c.close()
    print("PASS layouts at 390x844, 1024x600, 1366x768, 1920x1080; Plans Restore visible at 1024x600 without scrolling")
    assert not errors, errors
    b.close()
print("PASS ui touch")
