"""Run python tests/cloud_ui.py [screenshot-dir]. All requests are intercepted."""
import hashlib
import json
import os
import sys
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import sync_playwright, expect

root = Path(__file__).resolve().parents[1]
html = (root / "ELI.html").read_text()
projects, errors, requests = {}, [], []
state = dict(active=True, customer=True, retry=False)


def meta(pid, rev=None):
    history = projects[pid]
    rev = rev or len(history)
    title, data = history[rev - 1]
    return dict(id=pid, title=title, revision=rev, size=len(data),
                updated="2026-12-15T20:10:00Z", schema_version=1)


def respond(route):
    req = route.request
    path = urlsplit(req.url).path
    requests.append(path)
    if path in ["/", "/local"]:
        body = html if path == "/local" else html.replace(
            "<meta charset=utf-8>", "<meta charset=utf-8><meta name=eli-cloud content=1>", 1)
        return route.fulfill(body=body, content_type="text/html")
    if path.startswith("/assets/") and (root / "assets" / Path(path).name).is_file():
        return route.fulfill(path=root / "assets" / Path(path).name)
    if path == "/api/plan":
        if state.get("beta"):
            return route.fulfill(json=dict(ready=False, active=state["active"], customer=False,
                tracks=64 if state["active"] else 16, plan="beta", beta={"enabled":True},
                expires=1893456000 if state["active"] else 1, plans=[]))
        return route.fulfill(json=dict(ready=True, active=state["active"], customer=state["customer"],
            tracks=64 if state["active"] else 16, plan="year" if state["active"] else None,
            plans=[dict(id="year", amount=3900, currency="usd", interval="year")]))
    if path == "/api/projects":
        used = sum(len(b) for h in projects.values() for _, b in h)
        return route.fulfill(json=dict(projects=[meta(p) for p in projects], maxSize=50*2**20,
                                      quota=dict(used=used, limit=2**31)))
    if not path.startswith("/api/projects/"):
        return route.fulfill(status=404, body="")
    pid = path.split("/")[3]
    if req.method == "PUT":
        data = req.post_data_buffer
        assert state["active"] and req.headers["x-sha256"] == hashlib.sha256(data).hexdigest()
        assert req.headers["x-schema-version"] == "1" and json.loads(data)["samples"]
        if state["retry"]:
            state.update(retry=False, op=req.headers["x-op-id"])
            return route.abort()
        if "op" in state:
            assert state.pop("op") == req.headers["x-op-id"]
        history = projects.setdefault(pid, [])
        if req.headers["if-match"] != f'"{len(history)}"':
            return route.fulfill(status=409, json=dict(error="conflict", head=meta(pid)))
        history.append((req.headers["x-project-title"], data))
        return route.fulfill(json=meta(pid))
    if req.method == "DELETE":
        assert req.headers["if-match"] == f'"{len(projects[pid])}"'
        del projects[pid]
        return route.fulfill(json={"deleted": True})
    if path.endswith("/revisions"):
        return route.fulfill(json={"revisions":[meta(pid,i+1) for i in range(len(projects[pid]))]})
    query = urlsplit(req.url).query
    rev = int(query[4:]) if query else len(projects[pid])
    title, data = projects[pid][rev-1]
    return route.fulfill(body=data, headers={"X-SHA256":hashlib.sha256(data).hexdigest(),
        "X-Revision":str(rev), "X-Project-Title":title})


with sync_playwright() as pw:
    browser = pw.chromium.launch(executable_path=os.getenv("CHROME"), args=["--no-sandbox"])
    page = browser.new_page(viewport={"width":1100,"height":720}, timezone_id="UTC")
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("dialog", lambda d: d.accept())
    page.route("**/*", respond)
    page.set_default_timeout(7000)

    def shot(name):
        if len(sys.argv)>1:
            out = Path(sys.argv[1])
            out.mkdir(exist_ok=True,parents=True)
            page.screenshot(path=out/(name+".png"))

    def launch(path=""):
        page.goto("https://eli.test/"+path)
        page.evaluate("studioReady")
        page.evaluate("switchTo(7)")

    def click(label):
        target = page if label=="Cloud" else page.locator(".eliCloud")
        target.get_by_role("button",name=label,exact=True).first.click()

    def status(text):
        expect(page.locator(".eliCloud output")).to_contain_text(text, timeout=12000)

    launch("local")
    assert not page.get_by_role("button",name="Cloud",exact=True).count()
    launch()
    assert "/assets/cloud.js" not in requests
    # Use a 16-track beat so the same project can be opened after expiry.
    page.evaluate("limit=16")
    page.click("#play")
    click("Cloud")
    click("Save to cloud")
    status("Saved to cloud · Revision 1")
    assert page.evaluate("running")
    assert page.evaluate("async()=>!!(await libraryIO('beat:Session')).samples.length")
    page.evaluate("stop()")
    pid = next(iter(projects))
    print("Starter portable bytes:",meta(pid)["size"])
    expect(page.locator(".cloudProject")).to_have_count(1)
    shot("cloud-studio")
    click("Close")
    page.evaluate("recallBrowser()")
    assert page.evaluate("cloudBase.revision") == 1
    click("Cloud")
    projects[pid].append(projects[pid][-1])
    click("Save to cloud")
    status("Cloud changed to revision 2")
    expect(page.locator('[data-badge="cloud"]')).to_contain_text("Conflict")
    shot("cloud-conflict")
    click("Overwrite cloud")
    status("Saved to cloud · Revision 3")
    projects[pid].append(projects[pid][-1])
    click("Save to cloud")
    status("Cloud changed to revision 4")
    click("Load cloud version")
    status("Cloud version opened")
    assert page.evaluate("cloudBase.revision") == 4
    projects[pid].append(projects[pid][-1])
    click("Save to cloud")
    status("Cloud changed to revision 5")
    click("Keep both (save mine as a copy)")
    status("Saved to cloud · Revision 1")
    assert len(projects)==2 and len(projects[pid])==5
    state["retry"] = True
    click("Save to cloud")
    status("Retrying")
    status("Saved to cloud · Revision 2")
    assert "op" not in state
    page.evaluate("Object.defineProperty(navigator,'onLine',{value:false,configurable:true})")
    click("Save to cloud")
    status("Retrying")
    click("Close")
    expect(page.locator('[data-badge="cloud"]')).to_contain_text("Retrying")
    click("Cloud")
    click("Cancel")
    status("cancelled")
    page.evaluate("delete navigator.onLine")
    click("Revisions")
    click("Restore as copy")
    status("Opened as a local copy")
    assert page.evaluate("cloudBase===null")
    state.update(active=False)
    launch()
    click("Cloud")
    expect(page.locator(".cloudProject")).to_have_count(2)
    assert not page.get_by_text("Save to cloud",exact=True).count()
    shot("cloud-lapsed")
    click("Open")
    status("Opened Session")
    with page.expect_download() as download:
        click("Download")
    assert download.value.suggested_filename.endswith(".pulse")
    click("Delete")
    expect(page.locator(".cloudProject")).to_have_count(1)
    state.update(customer=False)
    page.set_viewport_size({"width":390,"height":800})
    launch()
    click("Cloud")
    expect(page.locator(".eliCloud")).to_be_visible()
    assert not page.get_by_text("Save to cloud",exact=True).count()
    shot("cloud-free")
    click("Upgrade")
    expect(page.locator("#plans")).to_be_visible()
    # A beta claim is a project tenant, not a Stripe customer. Use a fresh store.
    projects.clear()
    state.update(beta=True,active=True)
    launch()
    click("Cloud")
    click("Save to cloud")
    status("Saved to cloud · Revision 1")
    expect(page.locator('[data-badge="cloud"]')).to_contain_text("Uploaded revision 1")
    state.update(active=False)
    launch()
    click("Cloud")
    expect(page.locator(".cloudProject")).to_have_count(1)
    assert not page.get_by_text("Save to cloud",exact=True).count()
    with page.expect_download() as download:
        click("Download")
    assert download.value.suggested_filename.endswith(".pulse")
    assert not errors, errors
    browser.close()
    print("Cloud: local isolation, playback, save, conflicts, retry, cancel, badges, revisions, beta, lapsed and free passed")
