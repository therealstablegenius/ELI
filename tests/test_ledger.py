import unittest, os, tempfile
from contextlib import closing
from unittest.mock import patch
from pathlib import Path
import eli_saas_core as ledger
from core.disk_store import encode


class Store:
    def __init__(self):
        self.objects = {}
        self.fail = True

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

    def put_object(self, Bucket, Key, Body):
        self.objects[Key] = Body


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
            self.assertIn("/revisions/1/", list(store.objects)[-1])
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
            with closing(ledger.sqlite3.connect(folder.parent / "ledger.sqlite")) as db:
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
            for rel, body in [(ref, data), (ledger.json.loads(data)["lanes"], b"[]"),
                              (ledger.json.loads(data)["cuts"], b"[]")]:
                (folder / rel).parent.mkdir(parents=True, exist_ok=True)
                (folder / rel).write_bytes(body)
            ledger.transition(folder, 0, "save", lambda: ref)
            store = Store()
            store.fail = False

            def publish(**kwargs):
                with closing(ledger.sqlite3.connect(folder.parent / "ledger.sqlite", timeout=0)) as db:
                    db.execute("BEGIN IMMEDIATE")
                    db.rollback()
                ledger.transition(folder, 1, "save", lambda: ref)

            store.put_object = publish
            self.assertEqual(ledger.drain(folder, store, "bucket"), 1)
            self.assertEqual(ledger.verify_chain(folder), 2)


if __name__ == "__main__":
    unittest.main()
