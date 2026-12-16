from eli_saas_core import workspace_root
import eli_saas_core as ledger
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from core import disk_store as store
from core.axiom0_kernel import proposal, audit
from ai.ollama_bridge import suggest
from pathlib import Path
import eli_video_timeline as video
import json, os, re, threading, webbrowser, sys

ROOT = workspace_root()
ROOT.mkdir(parents=True, exist_ok=True)
lock = threading.Lock()
HOST = "127.0.0.1:8753"
RUNTIME = None


class Station(BaseHTTPRequestHandler):
    def reply(self, data, status=200, kind="application/json"):
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if re.fullmatch(r"/assets/(panel[0-3]\.webp|fflate\.js)",self.path):
            file=Path(__file__).parent/self.path[1:]
            return self.reply(file.read_bytes(),200,"image/webp" if file.suffix==".webp" else "text/javascript")
        if self.path == "/capabilities" and self.headers.get("Host") == HOST:
            from core.adapters import default_registry
            return self.reply(store.encode(default_registry().capabilities()))
        if self.path == "/jobs" and self.headers.get("Host") == HOST:
            return self.reply(store.encode(RUNTIME.job_status() if RUNTIME else {"jobs": []}))
        if self.path != "/" or self.headers.get("Host") != HOST:
            return self.send_error(404)
        self.reply(
            Path(__file__).with_name("ELI.html").read_bytes(),
            200,
            "text/html; charset=utf-8",
        )

    def do_POST(self):
        if (
            self.headers.get("Origin") != "http://" + HOST
            or self.headers.get("Host") != HOST
        ):
            return self.send_error(403)
        action = self.path[1:]
        name = ""
        try:
            n = int(self.headers["Content-Length"])
            if action.startswith("upload/"):
                from urllib.parse import unquote

                _, name, ext = action.split("/")
                name = unquote(name)
                if not re.fullmatch("[A-Za-z0-9 _-]{1,60}", name) or ext not in (
                    "wav",
                    "mp4",
                    "m4v",
                    "mov",
                    "webm",
                    "mkv",
                ):
                    raise ValueError("Unsupported file")
                key = video.upload(ROOT / name, self.rfile, n, ext)
                duration = video.probe(video.file(ROOT / name, key))
                audit(ROOT, name, "media", True, key)
                return self.reply(store.encode(dict(key=key, duration=duration)))
            if self.headers.get("Content-Type") != "application/json":
                return self.send_error(403)
            if not 0 < n <= 200 * 1024**2:
                raise ValueError("Limit is 200 MiB per request")
            payload = json.loads(self.rfile.read(n))
            name = payload["name"]
            if not re.fullmatch("[A-Za-z0-9 _-]{1,60}", name) or not name.strip():
                raise ValueError("Invalid folder name")
            folder = ROOT / name
            if action == "capabilities":
                from core.adapters import default_registry

                return self.reply(store.encode(default_registry().capabilities()))
            if action == "jobs":
                return self.reply(
                    store.encode(
                        RUNTIME.job_status(payload.get("id"))
                        if RUNTIME
                        else {"jobs": []}
                    )
                )
            if action=="hardware":
                from core.hardware import snapshot
                return self.reply(store.encode(snapshot(ROOT)))
            if action == "blueback":
                from blueback_link import status

                return self.reply(store.encode(status()))
            if action == "sync_status":
                return self.reply(store.encode(ledger.sync_status(folder)))
            if action == "proxy":
                return self.reply(
                    video.proxy(folder, payload["key"]).read_bytes(), 200, "video/mp4"
                )
            if action == "queue":
                runtime = globals().get("RUNTIME")
                if runtime:
                    op = runtime.adapters.aws.enqueue(name)
                else:
                    from eli_aws_sync import enqueue
                    op = enqueue(name)
                result = detail = {"id": op}
            elif action == "movie":
                result = detail = {
                    "path": str(
                        video.render(folder, payload["clips"], payload["music"])
                    )
                }
            elif action == "suggest":
                # This dedicated request thread never holds the local save lock.
                from ai.ollama_bridge import adapter_suggestion

                runtime = globals().get("RUNTIME")
                result = detail = adapter_suggestion(runtime.adapters.ollama) if runtime else suggest()
            elif action == "accept":
                values = payload["proposal"]
                if isinstance(values, dict) and type(values.get("fallback")) is bool:
                    values.pop("fallback")  # older clients echo the response
                result = detail = proposal(values)
            else:
                with lock:
                    if action == "save":
                        auto = bool(payload.get("auto"))
                        if auto:
                            if ledger.revision(folder) != payload.get("expected"):
                                raise ValueError("Recall latest revision first")
                            detail = store.save(folder, payload["state"], True)
                            rev = ledger.revision(folder)
                        else:
                            rev, detail = ledger.transition(
                                folder,
                                payload.get("expected"),
                                "save",
                                lambda: store.save(folder, payload["state"]),
                            )
                        if auto:
                            action = "autosave"
                        result = {"path": str(folder), "revision": rev}
                    elif action in ["load", "previous", "forward", "recover"]:
                        result = store.load(folder, action)
                        result["revision"] = ledger.revision(folder)
                        detail = result.get("index")
                    else:
                        raise ValueError("Unknown action")
            audit(ROOT, name, action, True, detail)
            self.reply(store.encode(result))
        except Exception as e:
            if action != "sync_status":
                audit(ROOT, str(name), action, False, str(e))
            self.reply(str(e).encode(), 400, "text/plain")


if __name__ == "__main__":
    from core.startup import run

    raise SystemExit(
        run(sys.argv[1:], default_mode="local", main_module=sys.modules[__name__])
    )
