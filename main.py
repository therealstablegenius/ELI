from eli_saas_core import workspace_root
import eli_saas_core as ledger
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from core import disk_store as store
from core import commands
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

    def send_proxy(self, encoded, key):
        """Serve a preview proxy with single-range support for <video> seeking."""
        from urllib.parse import unquote

        name = unquote(encoded)
        if not re.fullmatch("[A-Za-z0-9 _-]{1,60}", name) or not name.strip():
            return self.send_error(404)
        folder = ROOT / name
        try:
            if not folder.is_dir() or not video.file(folder, key).is_file():
                return self.send_error(404)
            path = video.proxy(folder, key)
            store.prune_proxies(ROOT, keep=path)
        except ValueError as e:
            return self.reply(str(e).encode(), 400, "text/plain")
        size = path.stat().st_size
        start, end, status = 0, size - 1, 200
        spec = self.headers.get("Range")
        if spec:
            m = re.fullmatch(r"bytes=(\d*)-(\d*)", spec.strip())
            if m and (m[1] or m[2]):
                if m[1]:
                    start = int(m[1])
                    end = min(int(m[2]), size - 1) if m[2] else size - 1
                else:
                    start = max(0, size - int(m[2]))
                    if not int(m[2]):
                        start = size
                if start >= size or start > end:
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{size}")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                status = 206
            # Multiple or malformed ranges: ignore the header and send it all.
        self.send_response(status)
        self.send_header("Content-Type", "video/mp4")
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(end - start + 1))
        if status == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.end_headers()
        with path.open("rb") as f:
            f.seek(start)
            left = end - start + 1
            while left > 0:
                chunk = f.read(min(left, 2**20))
                if not chunk:
                    break
                self.wfile.write(chunk)
                left -= len(chunk)

    def do_GET(self):
        m = re.fullmatch(
            r"/proxy/([^/?#]{1,200})/([a-f0-9]{64}\.(?:mp4|mov|mkv|webm|wav|m4v))",
            self.path,
        )
        if m:
            if self.headers.get("Host") != HOST:
                return self.send_error(404)
            return self.send_proxy(m[1], m[2])
        if re.fullmatch(r"/assets/(panel[0-3]\.webp|fflate\.js|plugins\.js|plugins/(catalog|free|studio)\.json|plugins/preview/[a-z0-9-]+\.bin|fonts/[a-z0-9-]+\.woff2)",self.path):
            file=Path(__file__).parent/self.path[1:]
            if not file.is_file():
                return self.send_error(404)
            kind={".webp":"image/webp",".json":"application/json",".bin":"application/octet-stream",".woff2":"font/woff2"}.get(file.suffix,"text/javascript")
            return self.reply(file.read_bytes(),200,kind)
        if self.path == "/capabilities" and self.headers.get("Host") == HOST:
            from core.adapters import default_registry
            return self.reply(store.encode(default_registry().capabilities()))
        if self.path == "/jobs" and self.headers.get("Host") == HOST:
            return self.reply(store.encode(RUNTIME.job_status() if RUNTIME else {"jobs": []}))
        if self.path == "/video" and self.headers.get("Host") == HOST:
            return self.reply(
                Path(__file__).with_name("video.html").read_bytes(),
                200,
                "text/html; charset=utf-8",
            )
        if self.path != "/" or self.headers.get("Host") != HOST:
            return self.send_error(404)
        # Mark the page as served by the desktop server, whatever port it runs on.
        page = Path(__file__).with_name("ELI.html").read_bytes()
        page = page.replace(b"<meta charset=utf-8>", b"<meta charset=utf-8><meta name=eli-local content=1>", 1)
        self.reply(page, 200, "text/html; charset=utf-8")

    def do_POST(self):
        if (
            self.headers.get("Origin") != "http://" + HOST
            or self.headers.get("Host") != HOST
        ):
            return self.send_error(403)
        action = self.path[1:]
        name = ""
        try:
            try:
                n = int(self.headers["Content-Length"])
            except (TypeError, ValueError):
                raise commands.CommandError("Missing Content-Length") from None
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
                if not 0 < n <= 8 * 1024**3:
                    raise commands.CommandError("Limit is 8 GiB per media file")
                commands.require_space(ROOT, n)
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
                path = video.proxy(folder, payload["key"])
                store.prune_proxies(ROOT, keep=path)
                return self.reply(path.read_bytes(), 200, "video/mp4")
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
                    cmd = commands.envelope(action, payload)
                    action = cmd.type
                    result, detail = commands.execute(ROOT, cmd)
            audit(ROOT, name, action, True, detail)
            self.reply(store.encode(result))
        except Exception as e:
            if action != "sync_status":
                audit(ROOT, str(name), action, False, str(e))
            self.fail(e, name)

    def fail(self, e, name):
        """400 with the message as text (what the page shows) plus a short code
        and context in headers, or as JSON when the client asks for it."""
        revision = None
        try:
            if commands.PROJECT.fullmatch(str(name)) and (ROOT / name).is_dir():
                revision = ledger.revision(ROOT / name)
        except Exception:
            pass
        info = dict(error=str(e), code=commands.code(e), project=name or None, revision=revision)
        if "application/json" in (self.headers.get("Accept") or ""):
            data, kind = store.encode(info), "application/json"
        else:
            data, kind = str(e).encode(), "text/plain"
        self.send_response(400)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("X-ELI-Error", info["code"])
        if revision is not None:
            self.send_header("X-ELI-Revision", str(revision))
        self.end_headers()
        self.wfile.write(data)


if __name__ == "__main__":
    from core.startup import run

    raise SystemExit(
        run(sys.argv[1:], default_mode="local", main_module=sys.modules[__name__])
    )
