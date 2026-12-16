"""Launch local ELI and an explicit, loopback-only Blueback demo console."""

import os, subprocess, sys, time, tempfile
from pathlib import Path

here = Path(__file__).resolve().parent
bb = here.parent / "Blueback"
if not (bb / "src/server.mjs").is_file():
    raise SystemExit("Install the optional Blueback companion first.")
with tempfile.TemporaryDirectory() as tmp:
    env = dict(
        os.environ, BLUEBACK_DEMO="1", HOST="127.0.0.1", PORT="8787", DATA_DIR=tmp
    )
    for key in [
        "SHOW_CONFIG",
        "DEVICES_CONFIG",
        "TLS_CERT",
        "TLS_KEY",
        "ELI_BLUEBACK_TOKEN",
    ]:
        env.pop(key, None)
    proc = subprocess.Popen(["node", "src/server.mjs"], cwd=bb, env=env)
    try:
        time.sleep(0.6)
        if proc.poll() is not None:
            raise SystemExit("Blueback failed to start. Check Node and port 8787.")
        subprocess.run(
            [sys.executable, str(here / "main.py"), *sys.argv[1:]], check=True
        )
    finally:
        proc.terminate()
        proc.wait(timeout=5)
