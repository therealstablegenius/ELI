"""Studio billing UI in the cloud build, with /api/* mocked. Also checks lazy assets and that the local build is unchanged.
Run: CHROME=/path/to/chromium python3 tests/billing_ui.py [screenshot dir]"""
import os, sys, json, tempfile, shutil, threading, functools, time
from http.server import ThreadingHTTPServer, SimpleHTTPRequestHandler
from pathlib import Path
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent
SHOTS = sys.argv[1] if len(sys.argv) > 1 else None
PLANS = [{"id": "month", "amount": 499, "currency": "usd", "interval": "month"},
         {"id": "year", "amount": 3900, "currency": "usd", "interval": "year"},
         {"id": "lifetime", "amount": 7900, "currency": "usd", "interval": None}]
FREE = dict(ready=True, tracks=16, customer=False, active=False, plan=None, renews=None, cancel_at_period_end=False,
            trialing=False, duplicate=False, past_due=False, trial_days=7, plans=PLANS,
            terms_url="https://eliworkstation.com/terms", support_email="help@eliworkstation.com")
RENEWS = 1798761600  # 2027-01-01
STUDIO = {**FREE, "tracks": 64, "customer": True, "active": True, "plan": "year", "renews": RENEWS, "trial_days": 0}
KEY = "ELI-GEZDGNBVGY3TQOJQ-0123456789ABCDEF0123456"

tmp = tempfile.mkdtemp()
shutil.copytree(ROOT / "assets", tmp + "/assets")
html = (ROOT / "ELI.html").read_text()
assert '<meta charset=utf-8>' in html and 'src="assets/fflate.js"' not in html
(Path(tmp) / "index.html").write_text(html.replace("<meta charset=utf-8>", "<meta charset=utf-8><meta name=eli-cloud content=1>", 1))
(Path(tmp) / "ELI.html").write_text(html)
class Quiet(SimpleHTTPRequestHandler):
    def log_message(self, *a): pass
server = ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Quiet, directory=tmp))
threading.Thread(target=server.serve_forever, daemon=True).start()
BASE = f"http://127.0.0.1:{server.server_port}/"


def mock(page, plan, calls, extra=None):
    """plan: dict, a callable returning a dict, or 'abort'. extra: {path: (status, body)} overrides."""
    state = {"plan": plan}
    def handle(route):
        req = route.request
        path = req.url.split("/api/")[1].split("?")[0]
        calls.append((req.method, path, req.post_data))
        if extra and path in extra:
            st, body = extra[path](req) if callable(extra[path]) else extra[path]
            return route.fulfill(status=st, json=body)
        if path == "plan":
            p = state["plan"]
            if p == "abort": return route.abort()
            return route.fulfill(json=p() if callable(p) else p)
        # Sign out works even with checkout off (beta sessions).
        if path == "signout": return route.fulfill(json={})
        if not (state["plan"] != "abort" and (state["plan"] if isinstance(state["plan"], dict) else {}).get("ready", True)):
            return route.fulfill(status=503, json={"error": "Billing disabled"})
        if path == "checkout":
            return route.fulfill(json={"url": "https://checkout.stripe.com/c/pay/test"})
        if path == "key": return route.fulfill(json={"key": KEY})
        if path == "portal": return route.fulfill(json={"url": "https://billing.stripe.com/p/session/test"})
        if path == "restore": return route.fulfill(status=403, json={"error": "That restore key was not recognised"})
        return route.fulfill(status=404, json={"error": "Not found"})
    page.route("**/api/**", handle)
    page.route("https://checkout.stripe.com/**", lambda r: r.fulfill(body="<title>stripe</title>", content_type="text/html"))
    page.route("https://billing.stripe.com/**", lambda r: r.fulfill(body="<title>portal</title>", content_type="text/html"))
    return state


def note(t): return t.inner_text("#studioNote")


with sync_playwright() as pw:
    b = pw.chromium.launch(executable_path=os.environ["CHROME"], args=["--no-sandbox"])
    errors = []
    def new(viewport=(1024, 600), **kw):
        c = b.new_context(viewport={"width": viewport[0], "height": viewport[1]}, locale="en-US", timezone_id="UTC", has_touch=True, **kw)
        t = c.new_page(); t.on("pageerror", lambda e: errors.append(str(e)))
        return c, t
    def ready(t, url=BASE + "index.html"):
        t.goto(url); t.wait_for_function("cloudMode===true"); t.evaluate("studioReady")

    # 1. Unconfigured and failed fetch: no billing UI, 16 tracks, today's message.
    for plan in ({"tracks": 16, "ready": False}, "abort"):
        c, t = new(); calls = []; mock(t, plan, calls); ready(t)
        t.evaluate("switchTo(11);upgrade()")
        assert t.inner_text("#msg") == "Checkout is not enabled yet", t.inner_text("#msg")
        t.evaluate("chooseTrack(20)")
        assert t.evaluate("limit===16 && !allow64 && bank<16 && !document.querySelector('#plans') && !document.querySelector('#studioBtn')")
        assert [x[1] for x in calls] == ["plan"], calls
        c.close()
    print("PASS unconfigured / offline: no billing UI, 16 tracks")

    # 2. Free user: formatted prices, trial line, lazy assets on first paint.
    c, t = new(); calls = []; reqs = []
    t.on("request", lambda r: reqs.append(r.url))
    mock(t, FREE, calls); ready(t)
    assert not any("fflate" in u for u in reqs), reqs
    assert sum("panel" in u for u in reqs) == 1, reqs
    assert t.text_content("#studioBtn") == "Plans"
    t.evaluate("switchTo(11)"); t.click("text=Upgrade • 64")
    assert t.evaluate("document.querySelector('#plans').open")
    txt = t.inner_text("#plans")
    for s in ["Free • 16 tracks", "Studio • 64 tracks", "$4.99 per month", "$39 per year", "$3.25 per month", "save 34%",
              "$79 once", "7-day free trial", "Save your beat first", "Already paid? Enter your restore key",
              "Secure payment by Stripe. Cancel anytime in Billing.", "Need help? help@eliworkstation.com"]:
        assert s in txt, (s, txt)
    assert t.is_visible("text=7-day free trial")
    assert t.get_attribute("#plans .legal a >> nth=0", "href") == "https://eliworkstation.com/terms"
    t.check("input[value=lifetime]")
    assert not t.is_visible("text=7-day free trial") and t.inner_text("#plans .on >> nth=-1") == "Buy lifetime Studio"
    t.check("input[value=year]")
    assert t.get_by_label("Already paid? Enter your restore key").is_visible()
    if SHOTS: t.screenshot(path=SHOTS + "/plans_desktop_1024x600.png")
    # Escape closes and focus returns; Tab stays inside.
    for _ in range(14): t.keyboard.press("Tab")
    assert t.evaluate("document.querySelector('#plans').contains(document.activeElement)")
    t.keyboard.press("Shift+Tab")
    assert t.evaluate("document.querySelector('#plans').contains(document.activeElement)")
    t.keyboard.press("Space")  # must not start the transport
    assert not t.evaluate("running")
    t.keyboard.press("Escape")
    assert not t.evaluate("document.querySelector('#plans').open")
    # chooseTrack beyond 16 opens Plans, not a confirm().
    t.on("dialog", lambda d: errors.append("native dialog " + d.message))
    t.evaluate("chooseTrack(40)")
    assert t.evaluate("document.querySelector('#plans').open && limit===16 && bank<16")
    t.keyboard.press("Escape")
    # Lazy fflate: offline failure is reported, retry succeeds.
    t.route("**/assets/fflate.js", lambda r: r.abort())
    err = t.evaluate("loadFflate().then(()=>'ok',e=>e.message)")
    assert "ZIP support could not load" in err, err
    t.unroute("**/assets/fflate.js")
    assert t.evaluate("loadFflate().then(f=>typeof f.unzipSync)") == "function"
    t.evaluate("switchTo(7)"); assert t.locator("#panel button:text-is('Cloud')").count() == 1
    assert t.evaluate("eliHost.cloud() && !eliHost.entitled() && !eliHost.customer() && eliHost.plan().trial_days===7")
    t.evaluate("window.__ELI_ASSETS__={'assets/cloud.js':'assets/cloud.0123abcd.js'}")
    assert t.evaluate("eliAsset('cloud.js')") == "assets/cloud.0123abcd.js"
    t.evaluate("skin(3)"); t.wait_for_timeout(200)
    assert sum("panel" in u for u in reqs) == 2 and any("panel3.webp" in u for u in reqs)
    c.close()
    print("PASS free plans: prices, saving, trial, focus trap, Escape, chooseTrack, lazy fflate and skins")

    # Phone layout screenshot.
    c, t = new((390, 844), is_mobile=True); mock(t, FREE, []); ready(t)
    t.evaluate("openPlans()")
    box = t.evaluate("(()=>{let r=document.querySelector('#plans').getBoundingClientRect();return [r.left,r.right,innerWidth]})()")
    assert box[0] >= 0 and box[1] <= box[2], box
    assert t.evaluate("document.querySelector('#plans').scrollWidth<=document.querySelector('#plans').clientWidth")
    if SHOTS: t.screenshot(path=SHOTS + "/plans_phone_390.png")
    c.close()

    # Other currencies.
    c, t = new(); mock(t, {**FREE, "trial_days": 0, "terms_url": "javascript:alert(1)", "support_email": None, "plans": [{"id": "month", "amount": 999, "currency": "eur", "interval": "month"},
                                                              {"id": "year", "amount": 1200, "currency": "jpy", "interval": "year"}]}, []); ready(t)
    t.evaluate("openPlans()"); txt = t.inner_text("#plans")
    assert "€9.99 per month" in txt and "¥1,200 per year" in txt and "%" not in txt and "free trial" not in txt, txt
    assert t.inner_text("#plans .row .on") == "Continue to checkout"
    assert t.evaluate("!document.querySelector('#plans .legal a')") and "Need help" not in txt and "Secure payment by Stripe" in txt
    c.close()
    print("PASS currency formatting (EUR, JPY), no trial, no cross-currency saving")

    # 3. Checkout body per plan, redirect, and error statuses.
    for plan in ("month", "year", "lifetime"):
        c, t = new(); calls = []; mock(t, FREE, calls); ready(t)
        t.evaluate("openPlans()"); t.check(f"input[value={plan}]")
        with t.expect_navigation(url="https://checkout.stripe.com/**"):
            t.click("#plans fieldset ~ .row button")
        post = [x for x in calls if x[1] == "checkout"]
        assert post == [("POST", "checkout", json.dumps({"plan": plan}, separators=(",", ":")))], post
        c.close()
    c, t = new(); calls = []; mock(t, FREE, calls, {"checkout": (200, {"url": "https://evil.example/pay"})}); ready(t)
    t.evaluate("openPlans()"); t.click("#plans fieldset ~ .row button")
    t.wait_for_function("document.querySelector('#studioNote').textContent.includes('could not be started')")
    assert t.url.startswith(BASE); c.close()
    for status, body, expect in [(409, {"error": "Already subscribed", "portal": True}, "You already have a Studio subscription. Open Billing to manage it."),
                                 (409, {"error": "Already subscribed"}, "already has Studio"),
                                 (400, {"error": "Unknown plan"}, "not available right now"),
                                 (503, {"error": "Subscription verification unavailable"}, "temporarily unavailable"),
                                 (503, {"error": "Billing disabled"}, "Checkout is not enabled yet")]:
        c, t = new(); calls = []; mock(t, FREE, calls, {"checkout": (status, body)}); ready(t)
        t.evaluate("openPlans()"); t.click("#plans fieldset ~ .row button")
        t.wait_for_function("document.querySelector('#studioNote').textContent.length>0 && !document.querySelector('#studioNote').textContent.startsWith('Opening')")
        assert expect in note(t), (status, note(t))
        assert t.url.startswith(BASE)
        if status == 409: assert [x[1] for x in calls].count("plan") == 2
        assert t.evaluate("!!document.querySelector('#studioAction button')") == bool(body.get("portal"))
        c.close()
    print("PASS checkout POST {plan} for month/year/lifetime; 409, 400, 503 messages")

    # 4. Restore failure and success (no reload).
    c, t = new(); calls = []
    restored = {"ok": False}
    def restore(req):
        if json.loads(req.post_data)["key"] == KEY.lower(): restored["ok"] = True; return 200, STUDIO
        return 403, {"error": "That restore key was not recognised"}
    st = mock(t, FREE, calls, {"restore": restore}); ready(t)
    t.evaluate("window.loadedOnce=1;openPlans()")
    t.fill("#restoreKey", "ELI-WRONG"); t.click("#plans button:text-is('Restore')")
    t.wait_for_function("document.querySelector('#studioNote').textContent.includes('not recognised')")
    assert t.evaluate("limit===16 && !allow64")
    t.fill("#restoreKey", "  " + KEY.lower() + "  "); t.click("#plans button:text-is('Restore')")
    t.wait_for_function("allow64===true")
    assert restored["ok"] and t.evaluate("limit===64 && window.loadedOnce===1")
    assert "Studio restored" in note(t) and "Your ELI Studio plan" in t.inner_text("#plans")
    t.keyboard.press("Escape"); t.evaluate("chooseTrack(40)")
    assert t.evaluate("bank===40 && !document.querySelector('#plans').open")
    c.close()
    print("PASS restore: 403 message, trimmed key accepted, 64 tracks without reload")

    # 5. Entitled customer view with cancel notice and duplicate warning; key + copy; portal.
    c, t = new(); c.grant_permissions(["clipboard-read", "clipboard-write"], origin=BASE.rstrip("/")); calls = []
    mock(t, {**STUDIO, "cancel_at_period_end": True, "duplicate": True}, calls); ready(t)
    assert t.evaluate("allow64 && limit===64") and t.text_content("#studioBtn") == "Billing"
    t.click("#studioBtn"); txt = t.inner_text("#plans")
    for s in ["Studio • Yearly • 64 tracks", "Cancels on Jan 1, 2027", "More than one Studio subscription", "Show restore key", "Sign out"]:
        assert s in txt, (s, txt)
    assert "CHOOSE HOW TO PAY" not in txt and "Copy" not in txt
    assert "Your subscription will not renew after this purchase." in txt and "$79 once" in txt
    t.click("text=Show restore key"); t.wait_for_function(f"document.querySelector('#studioKey').textContent==={json.dumps(KEY)}")
    t.click("#plans .keybox button"); t.wait_for_function("document.querySelector('#plans .keybox button').textContent==='Copied'")
    assert t.evaluate("navigator.clipboard.readText()") == KEY
    if SHOTS: t.screenshot(path=SHOTS + "/customer_1024x600.png")
    with t.expect_navigation(url="https://billing.stripe.com/**"):
        t.click("#plans button:text-is('Billing')")
    assert ("POST", "portal", None) in calls
    c.close()
    c, t = new(); calls = []; mock(t, STUDIO, calls); ready(t)
    t.evaluate("openPlans()")
    with t.expect_navigation(url="https://checkout.stripe.com/**"):
        t.click("text=Switch to Lifetime")
    assert ("POST", "checkout", '{"plan":"lifetime"}') in calls
    c.close()
    c, t = new(); mock(t, {**STUDIO, "plans": PLANS[:2]}, []); ready(t)
    t.evaluate("openPlans()"); assert "Switch to Lifetime" not in t.inner_text("#plans")
    c.close()
    # Trial and past due.
    c, t = new(); mock(t, {**STUDIO, "plan": "month", "trialing": True}, []); ready(t)
    t.evaluate("openPlans()"); assert "Free trial until Jan 1, 2027" in t.inner_text("#plans")
    c.close()
    c, t = new(); mock(t, STUDIO, []); ready(t)
    t.evaluate("openPlans()"); txt = t.inner_text("#plans"); assert "Renews Jan 1, 2027" in txt and "Cancels" not in txt, txt
    c.close()
    c, t = new(); mock(t, {**STUDIO, "tracks": 64, "active": False, "past_due": True}, []); ready(t)
    t.evaluate("openPlans()"); txt = t.inner_text("#plans")
    assert "Your last payment did not go through. Open Billing to update your card." in txt and t.evaluate("limit===16 && !allow64")
    assert "CHOOSE HOW TO PAY" not in txt
    c.close()
    # Lifetime.
    c, t = new(); mock(t, {**STUDIO, "plan": "lifetime", "renews": None}, []); ready(t)
    t.evaluate("openPlans()"); txt = t.inner_text("#plans")
    assert "Lifetime access" in txt and "Renews" not in txt and "Switch to Lifetime" not in txt
    c.close()
    print("PASS customer: plan, end date, cancel notice, duplicate warning, key + copy, portal, trial, past due, lifetime")

    # 6. Welcome flow and hostile strings.
    c, t = new(); calls = []
    mock(t, STUDIO, calls, {"key": (200, {"key": "<img src=x onerror=window.pwned=1>"})})
    ready(t, BASE + "index.html?studio=welcome#top")
    t.wait_for_function("document.querySelector('#plans')?.open")
    t.wait_for_function("document.querySelector('#studioKey').textContent.startsWith('<img')")
    assert t.evaluate("location.search===''&&location.hash==='#top'&&!document.querySelector('#plans img')&&!window.pwned")
    c.close()
    c, t = new(); calls = []; mock(t, STUDIO, calls); ready(t, BASE + "index.html?studio=welcome")
    t.wait_for_function(f"document.querySelector('#studioKey')?.textContent==={json.dumps(KEY)}")
    txt = t.inner_text("#plans")
    assert "Welcome to ELI Studio" in txt and "Save this key. It unlocks Studio on another browser or after clearing cookies." in txt
    assert t.evaluate("location.search===''") and ("POST", "key", None) in calls
    if SHOTS: t.screenshot(path=SHOTS + "/welcome_1024x600.png")
    c.close()
    c, t = new((390, 844), is_mobile=True); mock(t, STUDIO, []); ready(t, BASE + "index.html?studio=welcome")
    t.wait_for_function(f"document.querySelector('#studioKey')?.textContent==={json.dumps(KEY)}")
    if SHOTS: t.screenshot(path=SHOTS + "/welcome_phone_390.png")
    c.close()
    print("PASS welcome: key shown with Copy, query stripped, server strings inert")

    # 7. Sign out.
    c, t = new(); calls = []; st = mock(t, STUDIO, calls); ready(t)
    t.evaluate("openPlans()"); st["plan"] = FREE
    t.click("text=Sign out"); t.wait_for_function("!allow64")
    assert ("POST", "signout", None) in calls and t.evaluate("limit===16 && !document.querySelector('#plans').open")
    assert t.text_content("#studioBtn") == "Plans" and "Signed out" in t.inner_text("#msg")
    c.close()
    print("PASS sign out")

    # 8. 64-track project while not entitled: existing protection, then Plans.
    c, t = new(); mock(t, FREE, []); ready(t)
    msg = t.evaluate("(async()=>{let d=snapshot();d.mixer.limit=64;try{await openProject(d);return 'opened'}catch(e){return e.message}})()")
    t.wait_for_timeout(50)
    assert msg.startswith("64-track project requires Studio") and t.evaluate("document.querySelector('#plans').open && limit===16"), msg
    c.close()
    print("PASS 64-track project blocked and Plans offered")

    # 8b. Beta access: works with or without Stripe; expired beta falls back to free.
    EXP = 1798761600
    BETA_ON = {**FREE, "ready": True, "beta": {"enabled": True}}
    BETA_ONLY = {"ready": False, "tracks": 16, "beta": {"enabled": True}}
    BETA_SESSION = dict(ready=False, customer=False, active=True, tracks=64, plan="beta", expires=EXP, beta={"enabled": True}, plans=[],
                        trial_days=0, renews=None, cancel_at_period_end=False, trialing=False, past_due=False, duplicate=False,
                        terms_url=None, support_email=None)
    CODE = "ELIB-ABCDEFGHJKMN-0123456789abcdef01234567"
    def beta_route(req):
        code = json.loads(req.post_data)["code"]
        if code == CODE: return 200, BETA_SESSION
        if code == "OFF": return 404, {"error": "Not found"}
        return 403, {"error": "That beta code is not valid"}
    c, t = new(); calls = []; mock(t, BETA_ONLY, calls, {"beta": beta_route}); ready(t)
    assert t.text_content("#studioBtn") == "Beta" and t.evaluate("!allow64 && limit===16")
    t.evaluate("switchTo(11);upgrade()")
    assert t.evaluate("document.querySelector('#plans').open")
    txt = t.inner_text("#plans")
    assert "ELI Studio beta" in txt and "Studio checkout is not enabled yet." in txt and "Have a beta code?" in txt, txt
    assert "CHOOSE HOW TO PAY" not in txt and "Secure payment by Stripe" not in txt and "restore key" not in txt
    if SHOTS: t.screenshot(path=SHOTS + "/beta_entry_1024x600.png")
    t.fill("#betaCode", "ELIB-WRONG"); t.click("#plans button:text-is('Use code')")
    t.wait_for_function("document.querySelector('#studioNote').textContent.includes('not recognised or has expired')")
    t.fill("#betaCode", "OFF"); t.click("#plans button:text-is('Use code')")
    t.wait_for_function("document.querySelector('#studioNote').textContent.includes('not open right now')")
    assert t.evaluate("!allow64 && limit===16")
    t.fill("#betaCode", "  " + CODE + " "); t.click("#plans button:text-is('Use code')")
    t.wait_for_function("allow64===true")
    assert t.evaluate("limit===64 && eliHost.entitled() && eliHost.customer()")
    txt = t.inner_text("#plans")
    assert "Beta • every Studio feature" in txt and "Beta access until Jan 1, 2027" in txt and "Have a beta code?" not in txt, txt
    assert "Billing" not in txt and "Show restore key" not in txt
    t.wait_for_function("document.querySelector('[data-badge=beta]')?.textContent==='Beta access until Jan 1, 2027'")
    if SHOTS: t.screenshot(path=SHOTS + "/beta_active_1024x600.png")
    t.keyboard.press("Escape"); t.evaluate("chooseTrack(40)"); assert t.evaluate("bank===40")
    assert ("POST", "beta", json.dumps({"code": CODE}, separators=(",", ":"))) in calls
    c.close()
    # Link flow with Stripe configured: ?beta= is posted, stripped, unlocks without reload.
    c, t = new(); calls = []; mock(t, BETA_ON, calls, {"beta": beta_route})
    ready(t, BASE + "index.html?beta=" + CODE + "&x=1#k")
    t.wait_for_function("allow64===true")
    assert t.evaluate("location.search==='?x=1' && location.hash==='#k' && limit===64")
    assert "Beta access until" in t.inner_text("#msg") and t.text_content("#studioBtn") == "Beta"
    t.evaluate("openPlans()"); assert "CHOOSE HOW TO PAY" not in t.inner_text("#plans")
    st_calls = [x[1] for x in calls]; assert st_calls.index("plan") < st_calls.index("beta")
    c.close()
    # Bad link code: Plans opens with the error, URL still stripped.
    c, t = new(); calls = []; mock(t, BETA_ON, calls, {"beta": beta_route}); ready(t, BASE + "index.html?beta=nope")
    t.wait_for_function("document.querySelector('#plans')?.open")
    assert "not recognised or has expired" in note(t) and t.evaluate("location.search===''")
    assert "Have a beta code?" in t.inner_text("#plans") and "CHOOSE HOW TO PAY" in t.inner_text("#plans"), t.inner_text("#plans")
    c.close()
    # Expired beta: free limits, projects readable (customer()), plans + new code offered.
    c, t = new(); mock(t, {**BETA_SESSION, "ready": True, "active": False, "tracks": 16, "plans": PLANS, "trial_days": 7}, []); ready(t)
    assert t.evaluate("!allow64 && limit===16 && !eliHost.entitled() && eliHost.customer()")
    t.wait_for_function("document.querySelector('[data-badge=beta]')?.textContent==='Beta ended'")
    t.evaluate("openPlans()"); txt = t.inner_text("#plans")
    assert "beta access ended on Jan 1, 2027" in txt and "CHOOSE HOW TO PAY" in txt and "Have a beta code?" in txt, txt
    assert "Download your projects first" in txt and t.evaluate("eliHost.cloud() && eliHost.plan().plan==='beta'")
    c.close()
    # A beta link while beta is active never re-claims (each claim starts a fresh space).
    c, t = new(); calls = []; mock(t, BETA_SESSION, calls); ready(t, BASE + "index.html?beta=" + CODE)
    t.wait_for_function("allow64===true"); t.wait_for_timeout(200)
    assert ("POST", "beta", {"code": CODE}) not in calls and not any(x[1] == "beta" for x in calls), calls
    assert t.evaluate("location.search===''") and "already active" in t.inner_text("#msg")
    c.close()
    # Sign out clears beta.
    c, t = new(); calls = []; st = mock(t, BETA_SESSION, calls); ready(t)
    t.evaluate("openPlans()"); st["plan"] = BETA_ONLY
    t.click("#plans button:text-is('Sign out')"); t.wait_for_function("!allow64")
    assert ("POST", "signout", None) in calls and t.text_content("#studioBtn") == "Beta"
    t.wait_for_function("!document.querySelector('[data-badge=beta]')")
    c.close()
    print("PASS beta: entry without Stripe, bad/off/good code, link strip, expired fallback, sign out")

    # 9. Local / desktop build: no billing, upgrade enables 64 locally, no /api calls.
    for url in (BASE + "ELI.html", "file://" + str(ROOT / "ELI.html")):
        c, t = new(); reqs = []; t.on("request", lambda r: reqs.append(r.url))
        t.goto(url); t.wait_for_timeout(300)
        t.evaluate("switchTo(11);upgrade();chooseTrack(50)")
        assert t.evaluate("!cloudMode && allow64 && limit===64 && bank===50 && !document.querySelector('#studioBtn,#plans')")
        assert not any("/api/" in u or "fflate" in u for u in reqs), reqs
        t.evaluate("switchTo(7)"); assert t.locator("#panel button:text-is('Cloud')").count() == 0
        assert t.evaluate("!eliHost.cloud() && eliHost.entitled() && eliAsset('cloud.js')==='assets/cloud.js'")
        c.close()
    print("PASS local build unchanged")
    assert not errors, errors
    b.close()
server.shutdown()
print("PASS billing UI")
