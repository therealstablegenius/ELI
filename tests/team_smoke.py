"""Run from the repository with PYTHONPATH=. and hosted dependencies."""

import tempfile, os, re
from playwright.sync_api import sync_playwright
from threading import Thread
from werkzeug.serving import make_server

with tempfile.TemporaryDirectory() as folder:
    os.environ.update(
        ELI_TEAM_HOME=folder,
        ELI_REGISTRATION="test-only",
        ELI_TEAM_ORIGIN="http://127.0.0.1:8754",
    )
    import hosted

    server = make_server("127.0.0.1", 8754, hosted.app, threaded=True)
    Thread(target=server.serve_forever, daemon=True).start()
    with sync_playwright() as p:
        b = p.chromium.launch(
            executable_path=os.getenv("CHROME", "chromium"), args=["--no-sandbox"]
        )
        t = b.new_page()
        t.set_default_timeout(3500)
        t.on("pageerror", lambda e: print("ERROR", e))
        t.goto(hosted.origin)
        for name, value in [
            ("login", "howard"),
            ("password", "test-credentials"),
            ("invite", "test-only"),
        ]:
            t.fill("[name=" + name + "]", value)
        t.click("button")
        t.fill("[name=beat]", "Beat1")
        t.click("text=Open studio")
        t.click("#p0")
        t.wait_for_timeout(200)
        t.evaluate(
            "window.meterNode=ctx.createAnalyser();meterNode.fftSize=4096;engine.connect(meterNode)"
        )
        for i in range(16):
            t.evaluate("stop()")
            t.wait_for_timeout(120)
            t.click("#p" + str(i))
            t.wait_for_timeout(46)
            assert t.evaluate(
                "()=>{let a=new Float32Array(meterNode.fftSize);meterNode.getFloatTimeDomainData(a);return a.some(x=>Math.abs(x)>.0001)}"
            ), i
        assert t.evaluate("selected===15 && !!engine")
        t.evaluate("save()")
        print(t.inner_text("#msg"))
        assert "revision 1" in t.inner_text("#msg")
        t.evaluate("cloudLoad()")
        url = t.url
        t.goto(hosted.origin)
        t.click("text=Create invite")
        code = t.inner_text("code")
        for who, invite, status in [("member", code, 200), ("other", "test-only", 403)]:
            c = hosted.app.test_client()
            headers = {"Origin": hosted.origin}
            assert (
                c.post(
                    "/login",
                    data=dict(login=who, invite=invite, password="test-credentials"),
                    headers=headers,
                ).status_code
                == 302
            )
            path = url.removeprefix(hosted.origin)
            res = c.get(path + "/load")
            assert res.status_code == status
            if status == 200:
                data = res.get_json()
                assert data["revision"] == 1
                assert (
                    c.post(
                        path + "/save",
                        json=dict(expected=0, state=data),
                        headers=headers,
                    ).status_code
                    == 409
                )
            c.post("/revoke", headers=headers)
            assert c.get(path + "/load").status_code == 401
        print("16 pads, shared recall, isolation, conflict and revocation passed")
    server.shutdown()
