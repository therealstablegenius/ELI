"""Command envelope, structured errors, disk-space guard, proxy cache and
save-while-streaming, through the real handler where it matters."""

import copy, http.client, json, os, subprocess, sys, tempfile, threading, time, unittest
from collections import namedtuple
from pathlib import Path
from types import MappingProxyType
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from eli_fixture import project, frames, without_samples
from test_persistence import Base
from core import commands, disk_store as store, axiom0_kernel as kernel
import main

Usage = namedtuple("Usage", "total used free")


class TestEnvelope(unittest.TestCase):
    def test_wire_to_envelope(self):
        state = project()
        cmd = commands.envelope("save", dict(name="Beat", state=state, expected=3))
        self.assertEqual((cmd.v, cmd.type, cmd.project, cmd.base_revision), (1, "save", "Beat", 3))
        self.assertIsInstance(cmd.payload, MappingProxyType)
        auto = commands.envelope("save", dict(name="Beat", state=state, expected=3, auto=True))
        self.assertEqual(auto.type, "autosave")
        self.assertEqual(commands.envelope("previous", dict(name="Beat")).base_revision, None)
        with self.assertRaises(Exception):
            cmd.type = "load"  # frozen

    def test_preconditions(self):
        s = project()
        for action, body, code in [
            ("save", dict(name="Beat", state=s), "stale"),
            ("save", dict(name="Beat", state=s, expected=-1), "stale"),
            ("save", dict(name="Beat", state=s, expected=True), "stale"),
            ("save", dict(name="Beat", state=s, expected="1"), "stale"),
            ("save", dict(name="Beat", expected=0), "invalid"),
            ("save", dict(name="../x", state=s, expected=0), "invalid"),
            ("load", dict(name=""), "invalid"),
            ("load", dict(name="a/b"), "invalid"),
            ("delete", dict(name="Beat"), "invalid"),
        ]:
            with self.subTest(action=action, body={k: v for k, v in body.items() if k != "state"}):
                with self.assertRaises(commands.CommandError) as e:
                    commands.envelope(action, body)
                self.assertEqual(e.exception.code, code)
        for bad in [
            dict(v=2, type="load", project="Beat", base_revision=None, payload={}),
            dict(v=1, type="load", project="Beat", base_revision=1, payload={}),
            dict(v=1, type="load", project="Beat", payload={}),
            dict(v=1, type="drop", project="Beat", base_revision=None, payload={}),
        ]:
            with self.subTest(bad), self.assertRaises(commands.CommandError):
                commands.parse(bad)

    def test_validators_are_pure(self):
        state = project()
        d, f = without_samples(state), frames(state)
        before = copy.deepcopy(d)
        kernel.validate(d, f)
        kernel.warnings(d, f)
        self.assertEqual(d, before)
        # Importable without the server or network modules.
        out = subprocess.run(
            [sys.executable, "-c", "import sys, core.axiom0_kernel as k; "
             "print(sorted(m for m in ('main','http.server','urllib.request','boto3') if m in sys.modules))"],
            capture_output=True, text=True, env=dict(os.environ, PYTHONPATH=str(Path(__file__).parent.parent)),
        )
        self.assertEqual(out.stdout.strip(), "[]", out.stderr)


class TestHandler(Base):
    def raw_post(self, action, body, accept=None):
        c = http.client.HTTPConnection("127.0.0.1", self.server.port, timeout=30)
        h = {"Host": main.HOST, "Origin": "http://" + main.HOST, "Content-Type": "application/json"}
        if accept:
            h["Accept"] = accept
        c.request("POST", "/" + action, json.dumps(body).encode(), h)
        r = c.getresponse()
        out = r.status, dict(r.getheaders()), r.read()
        c.close()
        return out

    def test_structured_errors(self):
        self.save(project(), 0)
        status, h, body = self.raw_post("save", dict(name="Beat", state=project(), expected=0))
        self.assertEqual(status, 400)
        self.assertEqual(h["Content-Type"], "text/plain")  # what the page displays
        self.assertTrue(body.startswith(b"Stale revision"))
        self.assertEqual((h["X-ELI-Error"], h["X-ELI-Revision"]), ("stale", "1"))
        status, h, body = self.raw_post(
            "save", dict(name="Beat", state=dict(project(), bpm=1), expected=1), "application/json"
        )
        info = json.loads(body)
        self.assertEqual(
            (info["code"], info["project"], info["revision"]), ("invalid", "Beat", 1)
        )
        self.assertIn("bpm", info["error"])
        status, h, body = self.raw_post("load", dict(name="Empty"), "application/json")
        self.assertEqual(json.loads(body)["code"], "not_found")

    def test_verified_field(self):
        status, body = self.server.post("save", dict(name="Beat", state=project(), expected=0))
        reply = json.loads(body)
        import eli_saas_core as ledger
        from contextlib import closing

        with closing(ledger.db_for(self.folder)) as db:
            head = ledger.latest(db, ledger.scope(self.folder))[1]
        self.assertEqual(reply["verified"], {"ok": True, "head": head})
        self.assertEqual(self.recall()["verified"], {"ok": True, "head": head})
        self.assertNotIn("verified", json.loads(self.server.post("save", dict(
            name="Fresh", state=project(), expected=0, auto=True))[1]))
        with closing(ledger.db_for(self.folder)) as db, db:
            db.execute("UPDATE history SET previous='x'")
        commands._verified.clear()
        self.assertEqual(self.recall()["verified"]["ok"], False)
        with patch("eli_saas_core.verify_chain", side_effect=RuntimeError("unavailable")):
            commands._verified.clear()
            self.assertNotIn("verified", self.recall())

    def test_low_disk_refuses_save_and_upload_early(self):
        tiny = Usage(10**9, 10**9 - 10 * 1024**2, 10 * 1024**2)
        with patch("shutil.disk_usage", return_value=tiny):
            status, h, body = self.raw_post(
                "save", dict(name="Beat", state=project(), expected=0), "application/json"
            )
            self.assertEqual(json.loads(body)["code"], "disk_full")
            c = http.client.HTTPConnection("127.0.0.1", self.server.port, timeout=30)
            c.request("POST", "/upload/Beat/mp4", b"x" * 100,
                      {"Host": main.HOST, "Origin": "http://" + main.HOST})
            r = c.getresponse()
            self.assertEqual((r.status, r.getheader("X-ELI-Error")), (400, "disk_full"))
            c.close()
        self.assertFalse(self.folder.exists())
        with patch.dict(os.environ, {"ELI_MIN_FREE_MB": "0"}), patch("shutil.disk_usage", return_value=tiny):
            self.assertEqual(self.save(project(), 0), 1)

    def test_save_while_proxy_streams(self):
        key = "e" * 64 + ".mp4"
        media = self.folder / "media"
        media.mkdir(parents=True)
        (media / key).write_bytes(b"src")
        big = media / ("e" * 64 + ".proxy.mp4")
        big.write_bytes(os.urandom(32 * 1024**2))
        with patch.object(main.video, "proxy", return_value=big):
            c = http.client.HTTPConnection("127.0.0.1", self.server.port, timeout=30)
            c.request("GET", "/proxy/Beat/" + key, headers={"Host": main.HOST})
            r = c.getresponse()
            self.assertEqual(r.status, 200)
            first = r.read(1024)  # the server thread is now blocked writing
            t = time.monotonic()
            self.assertEqual(self.save(project(), 0), 1)
            self.assertEqual(len(self.recall()["samples"]), 3)
            self.assertLess(time.monotonic() - t, 10)
            rest = r.read()
            c.close()
        self.assertEqual(len(first) + len(rest), big.stat().st_size)


class TestProxyCache(unittest.TestCase):
    def test_lru_by_size(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            files = []
            for i, name in enumerate(["A", "B", "A", "C"]):
                media = root / name / "media"
                media.mkdir(parents=True, exist_ok=True)
                p = media / (str(i) * 64 + ".proxy.mp4")
                p.write_bytes(b"x" * 1000)
                os.utime(p, (1000 + i, 1000 + i))
                files.append(p)
            source = root / "A" / "media" / ("9" * 64 + ".mp4")
            source.write_bytes(b"y" * 5000)
            os.utime(source, (1, 1))
            removed = store.prune_proxies(root, keep=files[0], budget=2000)
            self.assertEqual(removed, 2000)
            self.assertTrue(files[0].exists() and files[3].exists())
            self.assertFalse(files[1].exists() or files[2].exists())
            self.assertTrue(source.exists())
            with patch.dict(os.environ, {"ELI_PROXY_CACHE_MB": "0"}):
                store.prune_proxies(root)
            self.assertFalse(files[0].exists())


if __name__ == "__main__":
    unittest.main()
