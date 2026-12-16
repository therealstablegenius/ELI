"""GET /proxy/<project>/<key> with HTTP Range, served by main.Station.

The proxy encoder is replaced by a fixture file so FFmpeg is not needed.
"""

import http.client, os, sys, tempfile, threading, unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("ELI_HOME", tempfile.mkdtemp(prefix="eli-test-home-"))
import main
from http.server import ThreadingHTTPServer

KEY = "c" * 64 + ".mp4"
BODY = bytes(range(256)) * 40  # 10240 bytes


class Quiet(main.Station):
    def log_message(self, *args):
        pass


class TestProxyRange(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Quiet)
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        media = self.root / "My Beat" / "media"
        media.mkdir(parents=True)
        (media / KEY).write_bytes(b"source")
        self.proxy = media / (KEY[:-4] + ".proxy.mp4")
        self.proxy.write_bytes(BODY)
        for p in (
            patch.object(main, "ROOT", self.root),
            patch.object(main.video, "proxy", side_effect=lambda f, k: self.proxy),
        ):
            p.start()
            self.addCleanup(p.stop)

    def get(self, path, headers=None, host=None):
        c = http.client.HTTPConnection("127.0.0.1", self.httpd.server_address[1], timeout=10)
        c.request("GET", path, headers={"Host": host or main.HOST, **(headers or {})})
        r = c.getresponse()
        out = r.status, dict(r.getheaders()), r.read()
        c.close()
        return out

    def test_full(self):
        status, h, body = self.get("/proxy/My%20Beat/" + KEY)
        self.assertEqual(status, 200)
        self.assertEqual(body, BODY)
        self.assertEqual(h["Content-Length"], str(len(BODY)))
        self.assertEqual(h["Accept-Ranges"], "bytes")
        self.assertEqual(h["Content-Type"], "video/mp4")

    def test_ranges(self):
        n = len(BODY)
        for spec, start, end in [
            ("bytes=0-9", 0, 9),
            ("bytes=100-", 100, n - 1),
            ("bytes=-16", n - 16, n - 1),
            ("bytes=10000-99999", 10000, n - 1),
            ("bytes=-99999", 0, n - 1),
        ]:
            with self.subTest(spec):
                status, h, body = self.get("/proxy/My%20Beat/" + KEY, {"Range": spec})
                self.assertEqual(status, 206)
                self.assertEqual(body, BODY[start : end + 1])
                self.assertEqual(h["Content-Range"], f"bytes {start}-{end}/{n}")
                self.assertEqual(h["Content-Length"], str(end - start + 1))

    def test_unsatisfiable(self):
        for spec in ("bytes=10240-", "bytes=20000-20001", "bytes=-0", "bytes=9-3"):
            with self.subTest(spec):
                status, h, body = self.get("/proxy/My%20Beat/" + KEY, {"Range": spec})
                self.assertEqual(status, 416)
                self.assertEqual(h["Content-Range"], f"bytes */{len(BODY)}")
                self.assertEqual(body, b"")

    def test_unparsed_range_sends_everything(self):
        for spec in ("bytes=0-1,4-5", "items=0-1", "bytes=-"):
            with self.subTest(spec):
                status, _, body = self.get("/proxy/My%20Beat/" + KEY, {"Range": spec})
                self.assertEqual(status, 200)
                self.assertEqual(body, BODY)

    def test_rejects_traversal_and_bad_requests(self):
        for path in [
            "/proxy/..%2F..%2Fetc/" + KEY,
            "/proxy/../" + KEY,
            "/proxy/%2E%2E/" + KEY,
            "/proxy/My%20Beat/../" + KEY,
            "/proxy/My%20Beat/" + "c" * 63 + ".mp4",
            "/proxy/My%20Beat/" + "c" * 64 + ".exe",
            "/proxy/My%20Beat/%2E%2E%2Fsecret.mp4",
            "/proxy/Other/" + KEY,
            "/proxy/My%20Beat/" + "d" * 64 + ".mp4",
            "/proxy/%20%20/" + KEY,
        ]:
            with self.subTest(path):
                self.assertEqual(self.get(path)[0], 404)
        self.assertEqual(self.get("/proxy/My%20Beat/" + KEY, host="evil.example")[0], 404)

    def test_post_proxy_still_works(self):
        c = http.client.HTTPConnection("127.0.0.1", self.httpd.server_address[1], timeout=10)
        c.request(
            "POST",
            "/proxy",
            '{"name":"My Beat","key":"%s"}' % KEY,
            {"Host": main.HOST, "Origin": "http://" + main.HOST, "Content-Type": "application/json"},
        )
        r = c.getresponse()
        self.assertEqual((r.status, r.read()), (200, BODY))
        c.close()


if __name__ == "__main__":
    unittest.main()
