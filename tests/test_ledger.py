import io, json, os, sqlite3, subprocess, sys, tempfile, threading, unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, redirect_stderr, redirect_stdout
from unittest.mock import Mock, patch
from pathlib import Path
import eli_saas_core as ledger
from core.disk_store import encode


class StoreError(Exception):
    def __init__(self, code):
        self.response = {"Error": {"Code": code}}


class Store:
    def __init__(self):
        self.objects = {}
        self.fail = True
        self.lock = threading.Lock()
        self.cas = []
        self.barrier = None
        self.interrupt = None

    def get_object(self, Bucket, Key):
        with self.lock:
            if Key not in self.objects:
                raise StoreError("NoSuchKey")
            data = self.objects[Key]
            return {"Body": io.BytesIO(data), "ETag": ledger.digest(data)}

    def head_object(self, Bucket, Key):
        return (
            {"Metadata": {"sha256": ledger.digest(self.objects[Key])}}
            if Key in self.objects
            else {}
        )

    def upload_fileobj(self, f, bucket, key, ExtraArgs):
        if self.fail:
            raise OSError("interrupted")
        self.objects[key] = f.read()

    def put_object(self, Bucket, Key, Body, **conditions):
        if not Key.endswith("/head.json"):
            self.objects[Key] = Body
            return
        if self.barrier:
            self.barrier.wait(5)
        with self.lock:
            self.cas.append(conditions)
            if self.interrupt == "before":
                raise TimeoutError("before head")
            if self.interrupt == "unsupported":
                raise TypeError("Conditional write unsupported")
            expected = ({"IfMatch": ledger.digest(self.objects[Key])}
                        if Key in self.objects else {"IfNoneMatch": "*"})
            if conditions != expected:
                raise StoreError("PreconditionFailed")
            self.objects[Key] = Body
            if self.interrupt == "after":
                raise TimeoutError("after head")


class TestLedger(unittest.TestCase):
    @patch.dict(os.environ, {"ELI_TENANT": "studio1"})
    def test_retry(self):
        with tempfile.TemporaryDirectory() as path:
            folder = Path(path) / "beat"

            def put(group, b):
                ref = group + "/" + ledger.digest(b) + ".json"
                (folder / group).mkdir(parents=True, exist_ok=True)
                (folder / ref).write_bytes(b)
                return ref

            def write():
                return put(
                    "versions",
                    encode(
                        dict(
                            lanes=put("patterns", b"[]"),
                            cuts=put("chop_maps", b"[]"),
                            samples=[],
                        )
                    ),
                )

            ledger.transition(folder, 0, "save", write)
            with self.assertRaises(ValueError):
                ledger.transition(folder, 0, "save", write)
            store = Store()
            with self.assertRaises(OSError):
                ledger.drain(folder, store, "bucket", clock=lambda: 100, jitter=lambda: 0)
            store.fail = False
            with closing(ledger.db_for(folder)) as db:
                self.assertEqual(db.execute(
                    "SELECT attempts,next_attempt,status,error FROM pending"
                ).fetchone(), (1, 130, "pending", "interrupted"))
            self.assertEqual(ledger.drain(folder, store, "bucket", clock=lambda: 129), 0)
            self.assertFalse(store.objects)
            self.assertEqual(ledger.drain(folder, store, "bucket", clock=lambda: 130), 1)
            self.assertIn("/revisions/1/", list(store.objects)[-2])
            self.assertTrue(list(store.objects)[-1].endswith("/head.json"))
            self.assertEqual(ledger.drain(folder, store, "bucket"), 0)
            self.assertTrue(
                all(k.startswith("tenants/studio1/projects/") for k in store.objects)
            )
            with closing(ledger.db_for(folder)) as db, db:
                db.execute("UPDATE history SET previous='changed'")
            with self.assertRaises(ValueError):
                ledger.verify_chain(folder)
            with self.assertRaises(ValueError):
                ledger.drain(folder, store, "bucket")

    @patch.dict(os.environ, {"ELI_TENANT": "studio1"})
    def test_legacy_table_and_permanent_error(self):
        with tempfile.TemporaryDirectory() as path:
            folder = Path(path) / "beat"
            with closing(sqlite3.connect(folder.parent / "ledger.sqlite")) as db:
                db.execute("""CREATE TABLE pending(id TEXT PRIMARY KEY, tenant TEXT,
                    project TEXT, folder TEXT, revision INTEGER, ref TEXT, status TEXT,
                    attempts INTEGER DEFAULT 0, error TEXT)""")
            ledger.transition(folder, 0, "save", lambda: "invalid")
            with self.assertRaises(ValueError):
                ledger.drain(folder, Store(), "bucket")
            with closing(ledger.db_for(folder)) as db:
                self.assertEqual(db.execute(
                    "SELECT status,attempts,next_attempt FROM pending"
                ).fetchone(), ("failed", 1, 0))
            ledger.retry_revision(folder, 1)
            with closing(ledger.db_for(folder)) as db:
                self.assertEqual(db.execute(
                    "SELECT status,attempts,next_attempt FROM pending"
                ).fetchone(), ("pending", 0, 0))

    @patch.dict(os.environ, {"ELI_TENANT": "studio1"})
    def test_network_never_holds_writer_transaction(self):
        with tempfile.TemporaryDirectory() as path:
            folder = Path(path) / "beat"
            data = encode(dict(samples=[], lanes="patterns/" + ledger.digest(b"[]") + ".json",
                               cuts="chop_maps/" + ledger.digest(b"[]") + ".json"))
            ref = "versions/" + ledger.digest(data) + ".json"
            for rel, body in [(ref, data), (json.loads(data)["lanes"], b"[]"),
                              (json.loads(data)["cuts"], b"[]")]:
                (folder / rel).parent.mkdir(parents=True, exist_ok=True)
                (folder / rel).write_bytes(body)
            ledger.transition(folder, 0, "save", lambda: ref)
            store = Store()
            store.fail = False

            def publish(**kwargs):
                if not kwargs["Key"].endswith("/head.json"):
                    return
                with closing(sqlite3.connect(folder.parent / "ledger.sqlite", timeout=0)) as db:
                    db.execute("BEGIN IMMEDIATE")
                    db.rollback()
                ledger.transition(folder, 1, "save", lambda: ref)

            store.put_object = publish
            self.assertEqual(ledger.drain(folder, store, "bucket"), 1)
            self.assertEqual(ledger.verify_chain(folder), 2)


class TestRevisionProtocol(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        env = patch.dict(os.environ, ELI_TENANT="studio", ELI_HOME=tmp.name, ELI_AWS="0")
        env.start()
        self.addCleanup(env.stop)
        self.folder = ledger.workspace_root() / "Beat"
        self.other = Path(tmp.name) / "device2" / "Beat"
        self.store = Store()
        self.store.fail = False
        self.base = ledger.prefix(*ledger.scope(self.folder))
        self.head = self.base + "head.json"

    def save(self, folder, revision):
        def put(group, body):
            ref = group + "/" + ledger.digest(body) + ".json"
            (folder / group).mkdir(parents=True, exist_ok=True)
            (folder / ref).write_bytes(body)
            return ref

        data = encode(dict(samples=[], lanes=put("patterns", b"[]"),
                           cuts=put("chop_maps", b"[]"), title=str(folder.parent)))
        ref = put("versions", data)
        return ledger.transition(folder, revision, "save", lambda: ref)[1]

    def sync(self, folder=None, now=100, **kwargs):
        return ledger.drain(folder or self.folder, self.store, "bucket",
                            clock=lambda: now, jitter=lambda: 0, **kwargs)

    def test_fast_forward_and_noop(self):
        first = self.save(self.folder, 0)
        last = self.save(self.folder, 1)
        self.assertEqual(self.sync(), 2)
        self.assertEqual(self.store.cas[0], {"IfNoneMatch": "*"})
        self.assertIn("IfMatch", self.store.cas[1])
        self.assertEqual(json.loads(self.store.objects[self.head])["hash"], last)
        record = self.store.objects[self.base + "records/" + last + ".json"]
        self.assertEqual(ledger.digest(record), last)
        self.assertEqual(json.loads(record)["previous"], first)
        self.assertEqual(json.loads(record)["base_revision"], 1)
        self.assertEqual(json.loads(record)["schema_version"], 1)
        self.assertEqual(self.sync(), 0)
        self.assertEqual(len(self.store.cas), 2)

    def test_hosted_folders_are_not_desktop_cloud_projects(self):
        self.save(self.other, 0)
        with patch.dict(os.environ, ELI_TEAM_HOME=str(self.other.parent.parent)):
            self.assertEqual(ledger.verify_chain(self.other), 1)
            with self.assertRaisesRegex(ValueError, "Hosted team"):
                self.sync(self.other)
        self.assertFalse(self.store.objects)

    def test_crash_between_inserts_and_after_commit(self):
        self.save(self.folder, 0)
        script = """
from pathlib import Path
import os, sys, eli_saas_core as ledger
from contextlib import closing
folder = Path(sys.argv[1])
original = ledger.db_for
with closing(original(folder)) as db:
    ref = db.execute("SELECT ref FROM pending WHERE revision=1").fetchone()[0]
def trace(sql):
    if sql.startswith("INSERT INTO pending") and sys.argv[2] == "before":
        os._exit(21)
def instrumented(folder):
    db = original(folder)
    db.set_trace_callback(trace)
    return db
ledger.db_for = instrumented
ledger.transition(folder, 1, "save", lambda: ref)
os._exit(22)
"""
        for when, code, count in (("before", 21, 1), ("after", 22, 2)):
            result = subprocess.run([sys.executable, "-c", script, str(self.folder), when],
                                    cwd=Path(__file__).resolve().parents[1], timeout=10)
            self.assertEqual(result.returncode, code)
            self.assertEqual(ledger.verify_chain(self.folder), count)
            pending = ledger.status(self.folder)["pending"]
            self.assertEqual(len({row["op_id"] for row in pending}), count)
        self.assertEqual(self.sync(), 2)
        committed = self.store.objects.copy()
        self.assertEqual(self.sync(), 0)
        self.assertEqual(committed, self.store.objects)

    def test_bounded_jitter(self):
        for attempt, low, high in [(1, 30, 37.5), (2, 60, 75), (8, 3600, 3600)]:
            self.assertEqual(ledger.retry_time(attempt, lambda: 0, lambda: 0), low)
            self.assertEqual(ledger.retry_time(attempt, lambda: 0, lambda: 1), high)

    def test_sync_observability(self):
        out = io.StringIO()
        with redirect_stderr(out), patch.dict(os.environ, ELI_LOG="quiet"):
            self.save(self.folder, 0)
            self.sync()
        self.assertEqual(out.getvalue(), "")
        with redirect_stderr(out), patch.dict(os.environ, ELI_LOG="info"):
            op = self.save(self.folder, 1)
            self.store.interrupt = "before"
            with self.assertRaises(TimeoutError):
                self.sync()
            self.store.interrupt = None
            self.sync(now=130)
        lines = [json.loads(line) for line in out.getvalue().splitlines()]
        self.assertEqual([line["event"] for line in lines],
                         ["ledger_commit", "sync_failure", "sync_success"])
        self.assertEqual([line["outbox_depth"] for line in lines], [1, 1, 0])
        for line in lines:
            self.assertEqual(line["op_id"], op)
            self.assertEqual(line["revision"], 2)
            self.assertEqual(line["project"], ledger.scope(self.folder)[1])
        self.assertGreaterEqual(lines[1]["duration_ms"], 0)
        self.assertEqual(lines[1]["error_type"], "TimeoutError")
        self.assertNotIn("before head", out.getvalue())

    def test_managed_multipart_restart_and_post_upload_check(self):
        self.folder.mkdir(parents=True)
        asset = self.folder / "master.wav"
        data = b"a" * (ledger.MULTIPART_BYTES + 123)
        asset.write_bytes(data)
        key = self.base + "samples/master.wav"
        checksum = ledger.digest(data)
        fake = Mock()
        fake.head_object.return_value = {}
        transfer = Mock()
        starts = []

        def upload(stream, bucket, target, ExtraArgs, Config):
            starts.append(stream.tell())
            self.assertEqual(Config, transfer.TransferConfig.return_value)
            self.assertEqual(ExtraArgs["ChecksumAlgorithm"], "SHA256")
            self.assertEqual(ExtraArgs["Metadata"]["sha256"], checksum)
            self.assertEqual(target, key)
            if len(starts) == 1:
                stream.read(ledger.MULTIPART_BYTES)
                raise ConnectionError("interrupted multipart")
            fake.head_object.return_value = {"Metadata": {"sha256": (
                "wrong" if len(starts) == 2 else ledger.digest(stream.read())
            )}, "ContentLength": len(data)}

        fake.upload_fileobj.side_effect = upload
        with patch.dict(sys.modules, {"boto3.s3.transfer": transfer}):
            with self.assertRaises(ConnectionError):
                ledger.upload_asset(fake, "bucket", key, asset, checksum)
            with self.assertRaisesRegex(OSError, "metadata"):
                ledger.upload_asset(fake, "bucket", key, asset, checksum)
            for _ in range(2):
                self.assertEqual(ledger.upload_asset(fake, "bucket", key, asset, checksum), checksum)
            self.assertEqual(starts, [0, 0, 0])
            transfer.TransferConfig.assert_called_with(
                multipart_threshold=ledger.MULTIPART_BYTES, multipart_chunksize=ledger.MULTIPART_BYTES,
                max_concurrency=2, use_threads=True)
        asset.write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "checksum"):
            ledger.upload_asset(fake, "bucket", key, asset, checksum)

    def test_runtime_submission_is_explicit(self):
        self.save(self.folder, 0)
        runtime = Mock(profile="local", workspace_root=self.folder.parent)
        runtime.submit.return_value = "job"
        with self.assertRaises(ValueError):
            ledger.submit_sync(runtime, "Beat")
        runtime.submit.assert_not_called()
        with patch.dict(os.environ, ELI_AWS="1", ELI_BUCKET="bucket"):
            self.assertEqual(ledger.submit_sync(runtime, "Beat"), "job")
            runtime.submit.assert_called_once_with(
                "revision_sync", ledger.drain, self.folder, None, "bucket", fork=False)

    def test_remote_ahead_and_explicit_fork(self):
        self.save(self.other, 0)
        self.save(self.other, 1)
        self.sync(self.other)
        remote = self.store.objects.copy()
        self.save(self.folder, 0)
        tip = self.save(self.folder, 1)
        with self.assertRaises(ledger.Conflict):
            self.sync()
        self.assertEqual(self.store.objects, remote)
        state = ledger.status(self.folder)
        self.assertEqual(state["head"]["hash"], tip)
        self.assertEqual(len(state["pending"]), 1)
        conflict = state["conflicts"][0]
        self.assertEqual((conflict["revision"], conflict["base_revision"],
                          conflict["remote_revision"]), (1, 0, 2))
        with self.assertRaises(ledger.Conflict):
            self.sync()
        self.assertEqual(self.sync(fork=True), 2)
        self.assertEqual(self.sync(fork=True), 0)
        self.assertEqual(ledger.status(self.folder), state)
        forkhead = self.base + "forks/" + tip + "/head.json"
        self.assertEqual(json.loads(self.store.objects[forkhead])["hash"], tip)
        self.assertEqual(self.store.objects[self.head], remote[self.head])
        for argv in (["Beat"], ["Beat", "status"]):
            out = io.StringIO()
            with redirect_stdout(out), patch.object(ledger, "aws_client") as client:
                self.assertEqual(ledger.main(argv), 0)
            client.assert_not_called()
            self.assertIn('"remote_revision": 2', out.getvalue())
        different = self.folder.parent / "Other"
        self.save(different, 0)
        self.assertEqual(self.sync(different), 1)

    def test_readonly_sync_status_http(self):
        import http.client
        import main
        from http.server import ThreadingHTTPServer

        with ThreadingHTTPServer(("127.0.0.1", 0), main.Station) as server:
            host = f"127.0.0.1:{server.server_port}"

            def poll():
                conn = http.client.HTTPConnection(host, timeout=2)
                try:
                    conn.request("POST", "/sync_status", json.dumps({"name": self.folder.name}),
                                 {"Origin": "http://" + host, "Content-Type": "application/json"})
                    response = conn.getresponse()
                    self.assertEqual(response.status, 200)
                    return json.loads(response.read())
                finally:
                    conn.close()

            worker = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
            worker.start()
            try:
                with patch.object(main, "HOST", host), patch.object(main, "ROOT", self.folder.parent), \
                        patch.object(main, "audit") as audit, patch.object(ledger, "aws_client") as aws:
                    self.assertEqual(poll()["state"], "empty")
                    self.assertFalse((self.folder.parent / "ledger.sqlite").exists())
                    op = self.save(self.folder, 0)
                    self.assertEqual(poll()["state"], "pending")
                    cloud = self.save(self.other, 0)
                    self.sync(self.other)
                    with self.assertRaises(ledger.Conflict):
                        self.sync()
                    tip = self.save(self.folder, 1)
                    before = ledger.status(self.folder)
                    view = poll()
                    self.assertEqual(view["state"], "conflict_fork_required")
                    self.assertEqual(view["local_tip"], {"revision": 2, "hash": tip})
                    self.assertEqual(view["remote_head"], {"revision": 1, "hash": cloud})
                    self.assertEqual(view["conflict"], {"revision": 1, "base_revision": 0, "op_id": op})
                    self.assertEqual(view["pending_count"], 1)
                    self.assertEqual(view["choices"], ["keep_local", "export_fork"])
                    self.assertEqual(view["commands"]["fork"],
                                     "ELI_AWS=1 python3 eli_saas_core.py Beat sync --fork")
                    self.assertEqual(ledger.status(self.folder), before)
                    self.assertEqual(ledger.sync_status(self.other)["state"], "synced")
                    audit.assert_not_called()
                    aws.assert_not_called()
            finally:
                server.shutdown()
                worker.join(2)

    def test_divergent_base_with_same_revision_number(self):
        self.save(self.folder, 0)
        self.sync()
        self.save(self.folder, 1)
        head = json.loads(self.store.objects[self.head])
        head["hash"] = "f" * 64
        self.store.objects[self.head] = encode(head)
        old = self.store.objects.copy()
        with self.assertRaises(ledger.Conflict):
            self.sync()
        self.assertEqual(self.store.objects, old)
        self.assertEqual(ledger.status(self.folder)["conflicts"][0]["remote_hash"], "f" * 64)

    def test_interrupted_snapshot_and_lost_ack(self):
        self.save(self.folder, 0)
        self.store.interrupt = "before"
        with self.assertRaises(TimeoutError):
            self.sync()
        self.assertNotIn(self.head, self.store.objects)
        self.assertTrue(any("/revisions/1/" in k for k in self.store.objects))
        self.assertEqual(self.sync(now=129), 0)
        self.store.interrupt = "after"
        with self.assertRaises(TimeoutError):
            self.sync(now=130)
        self.assertIn(self.head, self.store.objects)
        self.assertEqual(self.sync(now=190), 0)
        self.assertEqual(ledger.status(self.folder)["pending"], [])
        self.assertEqual(len(self.store.cas), 2)

    def test_two_devices_racing_to_create_head(self):
        ids = [self.save(folder, 0) for folder in (self.folder, self.other)]
        self.store.barrier = threading.Barrier(2)

        def race(folder):
            try:
                return self.sync(folder)
            except ledger.Conflict:
                return 0

        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(race, [self.folder, self.other]))
        self.assertEqual(sum(results), 1)
        self.assertEqual(json.loads(self.store.objects[self.head])["hash"], ids[results.index(1)])
        loser = [self.folder, self.other][results.index(0)]
        self.assertEqual(len(ledger.status(loser)["conflicts"]), 1)

    def test_unsupported_conditional_write_fails_closed(self):
        self.save(self.folder, 0)
        self.store.interrupt = "unsupported"
        with self.assertRaises(TypeError):
            self.sync()
        self.assertNotIn(self.head, self.store.objects)
        self.assertEqual(len(self.store.cas), 1)
        self.assertEqual(ledger.status(self.folder)["pending"][0]["status"], "failed")

    def test_migrate_real_old_record_without_rehashing(self):
        self.folder.mkdir(parents=True)
        key = ledger.scope(self.folder)
        record = encode(dict(tenant_id=key[0], project_id=key[1], revision=1,
                             previous="GENESIS", action="save", ref="legacy", time_ns=1))
        op = ledger.digest(record)
        with closing(sqlite3.connect(self.folder.parent / "ledger.sqlite")) as db, db:
            db.executescript("""
                CREATE TABLE history(tenant TEXT,project TEXT,rev INTEGER,previous TEXT,
                    hash TEXT UNIQUE,record BLOB,PRIMARY KEY(tenant,project,rev));
                CREATE TABLE pending(id TEXT PRIMARY KEY,tenant TEXT,project TEXT,folder TEXT,
                    revision INTEGER,ref TEXT,status TEXT,attempts INTEGER DEFAULT 0,error TEXT);
            """)
            db.execute("INSERT INTO history VALUES(?,?,1,'GENESIS',?,?)", (*key, op, record))
            db.execute("INSERT INTO pending VALUES(?,?,?,'Beat',1,'legacy','pending',0,NULL)",
                       (op, *key))
        self.assertEqual(ledger.verify_chain(self.folder), 1)
        self.assertEqual(ledger.status(self.folder)["pending"][0]["base_revision"], 0)
        self.save(self.folder, 1)
        self.assertEqual(ledger.verify_chain(self.folder), 2)
        with closing(ledger.db_for(self.folder)) as db, db:
            self.assertEqual(db.execute("SELECT previous FROM history WHERE rev=2").fetchone()[0], op)
            data = json.loads(db.execute("SELECT record FROM history WHERE rev=2").fetchone()[0])
            data["schema_version"] = 99
            db.execute("UPDATE history SET record=?,hash=? WHERE rev=2",
                       (encode(data), ledger.digest(encode(data))))
        with self.assertRaises(ValueError):
            self.sync()
        self.assertEqual(self.store.objects, {})


if __name__ == "__main__":
    unittest.main()
