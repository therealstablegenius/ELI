"""Save/recall through the local HTTP handler, crash injection and recovery.

Runs main.Station on an ephemeral port against a temporary ELI_HOME. No
network, AWS, Ollama or FFmpeg is used.
"""

import copy, http.client, json, os, shutil, sys, tempfile, threading, time, unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from eli_fixture import project

os.environ.setdefault("ELI_HOME", tempfile.mkdtemp(prefix="eli-test-home-"))
os.environ.pop("ELI_TENANT", None)
import main
import eli_saas_core as ledger
from core import disk_store as store
from http.server import ThreadingHTTPServer

NAME = "Beat"


def strip_meta(d):
    d = copy.deepcopy(d)
    for key in ("versions", "index", "revision", "warnings", "verified"):
        d.pop(key, None)
    return d


def temps(root):
    return [p for p in Path(root).rglob("*") if p.name.startswith(store.TEMP_PREFIX)]


class Quiet(main.Station):
    def log_message(self, *args):
        pass


class Server:
    def __init__(self):
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Quiet)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def post(self, action, body):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        data = json.dumps(body).encode()
        c.request(
            "POST",
            "/" + action,
            data,
            {
                "Host": main.HOST,
                "Origin": "http://" + main.HOST,
                "Content-Type": "application/json",
            },
        )
        r = c.getresponse()
        out = r.status, r.read()
        c.close()
        return out

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


class Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = Server()

    @classmethod
    def tearDownClass(cls):
        cls.server.close()

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "home"
        self.root.mkdir()
        p = patch.object(main, "ROOT", self.root)
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(self.tmp.cleanup)
        self.folder = self.root / NAME

    def save(self, state, expected, auto=False, ok=True):
        status, body = self.server.post(
            "save", dict(name=NAME, state=state, expected=expected, auto=auto)
        )
        if ok:
            self.assertEqual(status, 200, body)
            return json.loads(body)["revision"]
        return status, body.decode()

    def recall(self, action="load", ok=True):
        status, body = self.server.post(action, dict(name=NAME))
        if ok:
            self.assertEqual(status, 200, body)
            return json.loads(body)
        return status, body.decode()


class TestRoundTrip(Base):
    def test_full_project_round_trip(self):
        a, b = project(0), project(1)
        self.assertEqual(self.save(a, 0), 1)
        got = self.recall()
        self.assertEqual(got["revision"], 1)
        self.assertEqual(strip_meta(got), a)
        self.assertNotIn("warnings", got)

        self.assertEqual(self.save(b, 1), 2)
        self.assertEqual(strip_meta(self.recall()), b)

        # Previous/Next are ledger revisions, so the head always matches project.json.
        prev = self.recall("previous")
        self.assertEqual(strip_meta(prev), a)
        self.assertEqual(prev["revision"], 3)
        self.assertEqual(strip_meta(self.recall()), a)
        nxt = self.recall("forward")
        self.assertEqual(strip_meta(nxt), b)
        self.assertEqual(nxt["revision"], 4)
        self.assertEqual(self.recall("forward")["revision"], 4)  # at the end: no-op

        # A second client still on revision 2 cannot truncate history.
        status, msg = self.save(a, 2, ok=False)
        self.assertEqual(status, 400)
        self.assertIn("Stale revision", msg)
        self.assertEqual(ledger.verify_chain(self.folder), 4)

        # Autosave is separate from the ledger.
        c = project(2)
        self.assertEqual(self.save(c, 4, auto=True), 4)
        self.assertEqual(strip_meta(self.recall("recover")), c)
        self.assertEqual(strip_meta(self.recall()), b)
        self.assertEqual(temps(self.root), [])

    def test_invalid_save_writes_nothing(self):
        a = project()
        self.save(a, 0)
        before = sorted(p.relative_to(self.root) for p in self.root.rglob("*"))
        manifest = (self.folder / "project.json").read_bytes()
        for bad, word in [
            (dict(a, bpm=500), "bpm"),
            (dict(a, swing=80), "swing"),
            (dict(a, cuts=[0.5, 0.2]), "chop"),
            (dict(a, samples=["not base64!"]), "base64"),
            (dict(a, samples=[]), "sample"),
            ("nope", "state"),
        ]:
            with self.subTest(word):
                status, msg = self.save(bad, 1, ok=False)
                self.assertEqual(status, 400)
                self.assertIn(word, msg.lower())
        after = sorted(
            p.relative_to(self.root)
            for p in self.root.rglob("*")
            if not p.name.startswith("ledger.sqlite")
        )
        self.assertEqual(
            [p for p in before if not str(p).startswith("ledger.sqlite")], after
        )
        self.assertEqual((self.folder / "project.json").read_bytes(), manifest)
        self.assertEqual(ledger.revision(self.folder), 1)

    def test_missing_project_and_autosave_messages(self):
        self.assertIn("No saved project", self.recall(ok=False)[1])
        self.assertIn("No autosave", self.recall("recover", ok=False)[1])


class TestCrashSafety(Base):
    def baseline(self):
        a = project(0)
        self.save(a, 0)
        return a, project(1)

    def check_consistent(self, a, b):
        """After any failure the project loads, as a or b, and the ledger verifies."""
        rev = ledger.revision(self.folder)
        self.assertEqual(ledger.verify_chain(self.folder), rev)
        got = self.recall()
        self.assertEqual(strip_meta(got), b if rev == 2 else a)
        self.assertEqual(got["revision"], rev)
        manifest = json.loads((self.folder / "project.json").read_bytes())
        self.assertEqual(manifest["versions"][manifest["index"]], store.head(self.folder))
        self.assertEqual(temps(self.root), [])
        # And the user can keep working from there.
        self.assertEqual(self.save(project(3), rev), rev + 1)

    def count(self, target):
        real = getattr(os, target)
        calls = []

        def spy(*a, **k):
            calls.append(a)
            return real(*a, **k)

        with patch("os." + target, side_effect=spy):
            self.save(project(1), 1)
        return len(calls)

    def failing_at(self, target, n):
        real = getattr(os, target)
        calls = []

        def boom(*a, **k):
            calls.append(a)
            if len(calls) == n:
                raise OSError("injected failure at " + target + " #" + str(n))
            return real(*a, **k)

        return patch("os." + target, side_effect=boom)

    def test_failure_at_every_replace_and_fsync(self):
        for target in ("replace", "fsync"):
            self.setUp()
            self.baseline()
            total = self.count(target)
            self.assertGreaterEqual(total, 3)
            for n in range(1, total + 1):
                with self.subTest(target=target, n=n):
                    self.setUp()
                    a, b = self.baseline()
                    with self.failing_at(target, n):
                        status, msg = self.save(b, 1, ok=False)
                    self.assertEqual(status, 400, msg)
                    self.assertIn("injected", msg)
                    self.check_consistent(a, b)

    def test_crash_after_commit_before_manifest_rolls_forward(self):
        a, b = self.baseline()
        with patch.object(store, "publish", side_effect=OSError("power cut")):
            status, _ = self.save(b, 1, ok=False)
        self.assertEqual(status, 400)
        self.assertEqual(ledger.revision(self.folder), 2)
        got = self.recall()
        self.assertEqual(strip_meta(got), b)
        self.assertIn("last committed revision", got["warnings"][0])
        self.check_consistent(a, b)

    def test_manifest_ahead_of_ledger_points_back(self):
        # Older callers (hosted.py) publish inside the writer; if the ledger
        # insert then fails, project.json names an uncommitted version.
        a, b = self.baseline()
        store.save(self.folder, b)
        got = self.recall()
        self.assertEqual(strip_meta(got), a)
        self.assertIn("warnings", got)
        self.check_consistent(a, b)

    def test_hard_crash_leaves_temp_that_recall_removes(self):
        a, b = self.baseline()
        with patch.object(store, "_discard"), self.failing_at("replace", 2):
            self.save(b, 1, ok=False)
        left = temps(self.root)
        self.assertTrue(left)
        # Fresh temp files may belong to a write in progress: kept.
        self.recall()
        self.assertTrue(temps(self.root))
        old = time.time() - 2 * store.STALE_SECONDS
        for p in temps(self.root):
            os.utime(p, (old, old))
        self.check_consistent(a, b)

    def test_damaged_manifest_is_rebuilt_from_ledger(self):
        a, b = self.baseline()
        self.save(b, 1)
        (self.folder / "project.json").write_bytes(b'{"versions": [tru')
        got = self.recall()
        self.assertEqual(strip_meta(got), b)
        self.assertIn("rebuilt", got["warnings"][0])
        self.assertEqual(got["index"], 1)
        self.assertTrue(list(self.folder.glob("project.json.damaged-*")))
        self.assertEqual(strip_meta(self.recall("previous")), a)
        (self.folder / "project.json").unlink()
        self.assertEqual(strip_meta(self.recall()), a)

    def test_project_without_ledger_still_loads(self):
        a = project()
        store.save(self.folder, a)  # e.g. a folder copied from another ELI_HOME
        self.assertEqual(strip_meta(self.recall()), a)

    def test_legacy_value_loads_with_warning(self):
        a = project()
        a["mixer"]["strips"][0]["name"] = "x" * 30  # rejected on write today
        with patch.object(store, "validate", store.verify):
            store.save(self.folder, a)
        got = self.recall()
        self.assertEqual(strip_meta(got), a)
        self.assertTrue(got["warnings"])
        status, msg = self.save(a, 0, ok=False)
        self.assertIn("name", msg)


class TestAtomic(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    def test_atomic_failure_keeps_old_file_and_no_temp(self):
        target = self.dir / "a.json"
        store.atomic(target, b"old")
        for name in ("fsync", "replace"):
            with self.subTest(name), patch("os." + name, side_effect=OSError(name)):
                with self.assertRaises(OSError):
                    store.atomic(target, b"new")
            self.assertEqual(target.read_bytes(), b"old")
            self.assertEqual(temps(self.dir), [])

    def test_windows_retries_locked_target(self):
        target = self.dir / "a.json"
        real, calls = os.replace, []

        def locked(src, dst):
            calls.append(1)
            if len(calls) < 3:
                raise PermissionError("in use")
            return real(src, dst)

        with patch.object(store, "WINDOWS", True), patch("os.replace", side_effect=locked), patch.object(store.time, "sleep"):
            store.atomic(target, b"x")
        self.assertEqual(target.read_bytes(), b"x")
        with patch("os.replace", side_effect=PermissionError("in use")):
            self.assertRaises(PermissionError, store.atomic, target, b"y")
        self.assertEqual(temps(self.dir), [])

    def test_truncated_asset_is_rewritten(self):
        a = project()
        folder = self.dir / "P"
        with patch.object(store, "history", return_value=[]):
            store.save(folder, a)
            wav = next((folder / "samples").iterdir())
            wav.write_bytes(wav.read_bytes()[:100])
            store.save(folder, a)
            self.assertEqual(strip_meta(store.load(folder, "load")), a)

    def test_cleanup_only_removes_old_eli_temps(self):
        (self.dir / "samples").mkdir()
        old = time.time() - 2 * store.STALE_SECONDS
        stale = self.dir / "samples" / (store.TEMP_PREFIX + "x")
        fresh = self.dir / (store.TEMP_PREFIX + "y")
        other = self.dir / "tmpabc"
        for p in (stale, fresh, other):
            p.write_bytes(b"")
        os.utime(stale, (old, old))
        os.utime(other, (old, old))
        self.assertEqual(store.cleanup(self.dir), 1)
        self.assertFalse(stale.exists())
        self.assertTrue(fresh.exists() and other.exists())


if __name__ == "__main__":
    unittest.main()
