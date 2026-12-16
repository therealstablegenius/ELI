"""The Video Console is reachable from every edition that shows its button."""

import http.client, os, tempfile, threading, unittest
from pathlib import Path

os.environ.setdefault("ELI_HOME", tempfile.mkdtemp(prefix="eli-test-home-"))
import main
from http.server import ThreadingHTTPServer

REPO = Path(__file__).resolve().parent.parent


class Quiet(main.Station):
    def log_message(self, *args):
        pass


class TestDesktopVideoConsole(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Quiet)
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def get(self, path, host=None):
        c = http.client.HTTPConnection("127.0.0.1", self.httpd.server_address[1], timeout=10)
        c.request("GET", path, headers={"Host": host or main.HOST})
        r = c.getresponse()
        out = r.status, r.getheader("Content-Type"), r.read()
        c.close()
        return out

    def test_video_page_served(self):
        status, kind, body = self.get("/video")
        self.assertEqual(status, 200)
        self.assertTrue(kind.startswith("text/html"))
        self.assertEqual(body, (REPO / "video.html").read_bytes())

    def test_video_page_requires_local_host(self):
        self.assertEqual(self.get("/video", host="evil.example:8753")[0], 404)

    def test_font_served_locally(self):
        status, kind, body = self.get("/assets/fonts/jetbrains-mono-latin-400-normal.woff2")
        self.assertEqual(status, 200)
        self.assertEqual(kind, "font/woff2")
        self.assertEqual(body[:4], b"wOF2")

    def test_studio_marked_local_on_any_port(self):
        status, _, body = self.get("/")
        self.assertEqual(status, 200)
        self.assertIn(b"<meta name=eli-local content=1>", body)

    def test_no_third_party_fonts(self):
        html = (REPO / "video.html").read_text()
        self.assertNotIn("fonts.googleapis.com", html)
        self.assertNotIn("fonts.gstatic.com", html)
        for ref in ("400", "500", "700", "800"):
            self.assertTrue((REPO / f"assets/fonts/jetbrains-mono-latin-{ref}-normal.woff2").is_file())


class TestTeamEdition(unittest.TestCase):
    def test_patch_targets_still_exist(self):
        import hosted

        html = (REPO / "ELI.html").read_text()
        for old, _ in hosted.TEAM_PATCHES + (("</script></html>", None),):
            self.assertIn(old, html, "ELI.html changed; update hosted.TEAM_PATCHES")

    def test_video_requires_sign_in(self):
        import hosted

        self.assertEqual(hosted.app.test_client().get("/video").status_code, 401)


if __name__ == "__main__":
    unittest.main()
