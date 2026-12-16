import unittest, os, tempfile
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
                ledger.drain(folder, store, "bucket")
            store.fail = False
            self.assertEqual(ledger.drain(folder, store, "bucket"), 1)
            self.assertEqual(ledger.drain(folder, store, "bucket"), 0)
            self.assertTrue(
                all(k.startswith("tenants/studio1/projects/") for k in store.objects)
            )
            with ledger.db_for(folder) as db:
                db.execute("UPDATE history SET previous='changed'")
            with self.assertRaises(ValueError):
                ledger.verify_chain(folder)


if __name__ == "__main__":
    unittest.main()
