"""Loopback-only tests for the desktop AI boundary."""

import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import unittest
from unittest.mock import Mock, patch

from ai import ollama_bridge as bridge


class FakeOllama(BaseHTTPRequestHandler):
    def do_POST(self):
        self.rfile.read(int(self.headers["Content-Length"]))
        self.server.entered.set()
        self.server.release.wait(5)
        self.send_response(200)
        self.end_headers()
        try:
            self.wfile.write(self.server.body)
        except OSError:
            pass

    def log_message(self, *args):
        pass


class TestOllama(unittest.TestCase):
    def serve(self, handler):
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        thread = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server

    def setUp(self):
        self.fake = self.serve(FakeOllama)
        self.fake.entered = threading.Event()
        self.fake.release = threading.Event()
        self.fake.release.set()
        self.fake.body = b"invalid"
        env = patch.dict(os.environ, ELI_OLLAMA_HOST=f"http://127.0.0.1:{self.fake.server_port}",
                         ELI_OLLAMA_ALLOW_REMOTE="0")
        env.start()
        self.addCleanup(env.stop)

    def test_strict_reply(self):
        for raw in ('{"threshold":5,"gap":600}', '{"threshold":85,"gap":40}'):
            self.fake.body = json.dumps({"response": raw}).encode()
            self.assertEqual(bridge.suggest(), dict(json.loads(raw), fallback=False))
        for raw in ("[]", "bad", '{"threshold":5}', '{"threshold":5,"gap":80,"extra":1}',
                    '{"threshold":5,"gap":80,"gap":90}', '{"threshold":5,"gap":601}',
                    '{"threshold":86,"gap":80}', '{"threshold":false,"gap":80}',
                    '{"threshold":"8","gap":80}', '{"threshold":8.0,"gap":80}',
                    '{"threshold":NaN,"gap":80}', '{"threshold":8,"gap":Infinity}'):
            with self.subTest(raw=raw):
                self.fake.body = json.dumps({"response": raw}).encode()
                self.assertEqual(bridge.suggest(), bridge.DEFAULTS)
        self.fake.body = b" " * bridge.MAX_BYTES + self.fake.body
        self.assertEqual(bridge.suggest(), bridge.DEFAULTS)

    def test_bad_origin_down_timeout_and_garbage(self):
        self.assertTrue(bridge.configured())
        with patch.object(http.client.HTTPConnection, "connect") as connect:
            for origin in ("http://example.com", "http://user@localhost", "file:///tmp/x",
                           "http://127.0.0.1/path", "http://127.0.0.1:65536"):
                with patch.dict(os.environ, ELI_OLLAMA_HOST=origin):
                    self.assertFalse(bridge.configured())
                    self.assertEqual(bridge.suggest(), bridge.DEFAULTS)
            connect.assert_not_called()
        self.assertEqual(bridge.suggest(), bridge.DEFAULTS)
        self.fake.release.clear()
        with patch.object(bridge, "READ_TIMEOUT", 0.05):
            self.assertEqual(bridge.suggest(), bridge.DEFAULTS)
        self.fake.release.set()
        self.fake.shutdown()
        self.fake.server_close()
        self.assertEqual(bridge.suggest(), bridge.DEFAULTS)

    def test_slow_model_does_not_block_station(self):
        with TemporaryDirectory() as tmp, patch.dict(os.environ, ELI_HOME=tmp):
            import main

            station = self.serve(main.Station)
            host = f"127.0.0.1:{station.server_port}"

            def post(action, **kwargs):
                conn = http.client.HTTPConnection(host, timeout=2)
                try:
                    conn.request("POST", "/" + action, json.dumps(dict(name="Beat", **kwargs)),
                                 {"Origin": "http://" + host, "Content-Type": "application/json"})
                    return json.loads(conn.getresponse().read())
                finally:
                    conn.close()

            with patch.object(main, "HOST", host), patch.object(main, "ROOT", Path(tmp)):
                self.fake.release.clear()
                answers = []
                slow = threading.Thread(target=lambda: answers.append(post("suggest")))
                slow.start()
                try:
                    self.assertTrue(self.fake.entered.wait(1))
                    self.assertEqual(post("accept", proposal=bridge.DEFAULTS),
                                     {"threshold": 15, "gap": 80})
                    self.assertTrue(slow.is_alive())
                finally:
                    self.fake.release.set()
                    slow.join(2)
                self.assertEqual(answers, [bridge.DEFAULTS])

    def test_adapter_substitution_preserves_gate(self):
        adapter = Mock()
        adapter.suggest.return_value = {"threshold": 22, "gap": 240}
        self.assertEqual(bridge.adapter_suggestion(adapter),
                         dict(threshold=22, gap=240, fallback=False))
        adapter.suggest.return_value["extra"] = True
        self.assertEqual(bridge.adapter_suggestion(adapter), bridge.DEFAULTS)
        adapter.suggest.side_effect = ValueError("not available")
        self.assertEqual(bridge.adapter_suggestion(adapter), bridge.DEFAULTS)
