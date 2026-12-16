"""Static assets served read-only by main.Station, including the plugin rack files."""

import http.client, os, tempfile, threading, unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("ELI_HOME", tempfile.mkdtemp(prefix="eli-test-home-"))
import main
from http.server import ThreadingHTTPServer


class Quiet(main.Station):
    def log_message(self, *args):
        pass


class TestAssets(unittest.TestCase):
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
        base = Path(tmp.name)
        self.files = {
            "assets/plugins.js": b"export{}",
            "assets/plugins/catalog.json": b'{"a":1}',
            "assets/plugins/free.json": b"[]",
            "assets/plugins/studio.json": b"[]",
            "assets/plugins/preview/kick-01.bin": b"\x00\x01",
            "assets/plugins/secret.json": b"no",
            "assets/plugins/preview/Bad.bin": b"no",
        }
        for name, data in self.files.items():
            (base / name).parent.mkdir(parents=True, exist_ok=True)
            (base / name).write_bytes(data)
        p = patch.object(main, "__file__", str(base / "main.py"))
        p.start()
        self.addCleanup(p.stop)

    def get(self, path):
        c = http.client.HTTPConnection("127.0.0.1", self.httpd.server_address[1], timeout=10)
        c.request("GET", path, headers={"Host": main.HOST})
        r = c.getresponse()
        out = r.status, r.getheader("Content-Type"), r.read()
        c.close()
        return out

    def test_plugin_files(self):
        kinds = {".js": "text/javascript", ".json": "application/json", ".bin": "application/octet-stream"}
        for name in ("assets/plugins.js", "assets/plugins/catalog.json", "assets/plugins/free.json",
                     "assets/plugins/studio.json", "assets/plugins/preview/kick-01.bin"):
            status, kind, body = self.get("/" + name)
            self.assertEqual((status, kind, body), (200, kinds[Path(name).suffix], self.files[name]), name)

    def test_rejected(self):
        for path in ("/assets/plugins/secret.json", "/assets/plugins/preview/Bad.bin",
                     "/assets/plugins/../main.py", "/assets/plugins/preview/x.bin",
                     "/assets/plugins/preview/a/b.bin", "/assets/plugins/catalog.json?x=1"):
            self.assertEqual(self.get(path)[0], 404, path)


if __name__ == "__main__":
    unittest.main()
