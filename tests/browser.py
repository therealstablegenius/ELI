from playwright.sync_api import sync_playwright
import os, sys

with sync_playwright() as p:
    b = p.chromium.launch(
        executable_path=os.getenv("CHROME", "/tmp/chromium"),
        args=[
            "--no-sandbox",
            "--use-fake-device-for-media-stream",
            "--use-fake-ui-for-media-stream",
        ],
    )
    t = b.new_page(viewport={"width": 1024, "height": 600})
    t.on("pageerror", lambda e: print("ERROR", e.stack))
    t.on("console", lambda m: print(m.text[:150]))
    t.goto(
        sys.argv[1] if len(sys.argv) > 1 else "file://" + os.path.abspath("ELI.html")
    )
    t.click("#p0", timeout=2000)
    t.wait_for_timeout(200)
    t.click("#play")
    t.wait_for_timeout(650)
    print(t.evaluate("[!!engine,running,currentStep,document.body.scrollHeight]"))
    t.evaluate("stop()")
    for i in range(8):
        t.evaluate(f"switchTo({i})")
    t.evaluate("switchTo(2);lazy()")
    t.wait_for_timeout(150)
    t.evaluate("lazy()")
    print("cuts", t.evaluate("cuts"))
    t.evaluate(
        "equal(8);mapCuts();changeBank(1);switchTo(3);writeSound();switchTo(0);toggleStep(5)"
    )
    t.evaluate("save()")
    t.wait_for_timeout(300)
    print(t.inner_text("#msg"))
    t.evaluate("openProject(snapshot())")
    print(t.evaluate("pads[0].name"))
    t.evaluate("mix()")
    t.evaluate("switchTo(1);record()")
    t.wait_for_timeout(800)
    t.evaluate("record()")
    t.wait_for_timeout(600)
    print(t.inner_text("#msg"))
    t.evaluate("switchTo(8);vocal()")
    t.wait_for_timeout(800)
    t.evaluate("vrec.stop()")
    t.wait_for_timeout(650)
    print("vocal count", t.evaluate("vocals.length"))
    t.evaluate("save()")
    t.evaluate('disk("load")')
    print("recall", t.inner_text("#msg"), t.evaluate("vocals.length"))
    print(
        "peak",
        t.evaluate(
            "async()=>{let b=await renderAudio();return b.getChannelData(0).reduce((a,b)=>Math.max(a,Math.abs(b)),0)}"
        ),
    )
    t.evaluate("switchTo(9);footage()")
    t.locator("#picker").set_input_files(
        os.path.join(os.environ["TEST_DIR"], "ELI-test.mp4")
    )
    t.wait_for_timeout(850)
    print(t.inner_text("#msg"))
    t.evaluate("snapVideo();edl();clips.push({...clips[0]});exportMovie()")
    print(t.inner_text("#msg"))
    t.evaluate("save()")
    t.evaluate('disk("queue")')
    print(t.inner_text("#msg"))
    t.evaluate('disk("previous")')
    print("previous clips", t.evaluate("clips.length"))
    t.evaluate('disk("forward")')
    print("forward clips", t.evaluate("clips.length"))
    t.evaluate("switchTo(5);receive({data:[144,39,95],timeStamp:10});midiExport()")
    print("MIDI note 39 → pad", t.evaluate("selected+1"))
    assert t.evaluate(
        "selected===3 && clips.length===2 && vocals.length===1 && !!engine"
    )
    t.evaluate("switchTo(10);cam()")
    t.wait_for_timeout(600)
    t.evaluate("cutLocal()")
    assert t.evaluate(
        "cutLog.length===1 && document.querySelector('#pg').srcObject!==null"
    )
    t.evaluate("endFeed();switchTo(0)")
    for w, h in [(1024, 600), (800, 480), (390, 844)]:
        t.set_viewport_size({"width": w, "height": h})
        print(
            "viewport",
            w,
            t.evaluate("[document.body.scrollWidth,document.body.scrollHeight]"),
        )
        t.screenshot(path=os.path.join(os.environ["TEST_DIR"], str(w) + ".png"))
