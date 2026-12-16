"""Snapshot -> command -> staged files -> ledger/outbox -> conditional fake S3 head."""

import hashlib
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import eli_saas_core as ledger
from core import commands, disk_store as disk

if __package__:
    from .test_conformance import vector
    from .test_ledger import Store
    from .test_schema_contract import MiniSchema, SCHEMA
else:
    from test_conformance import vector
    from test_ledger import Store
    from test_schema_contract import MiniSchema, SCHEMA


def sha(data):
    return hashlib.sha256(data).hexdigest()


class MemoryS3(Store):
    """Managed transfer boundary: split according to the requested SDK config."""

    def __init__(self):
        super().__init__()
        self.fail = False
        self.parts = []

    def upload_fileobj(self, f, bucket, key, ExtraArgs, Config=None):
        if Config is None:
            return super().upload_fileobj(f, bucket, key, ExtraArgs)
        chunks = []
        while chunk := f.read(Config.multipart_chunksize):
            chunks.append(chunk)
            self.parts.append(len(chunk))
        body = b"".join(chunks)
        if (
            len(body) < Config.multipart_threshold
            or ExtraArgs["ChecksumAlgorithm"] != "SHA256"
            or sha(body) != ExtraArgs["Metadata"]["sha256"]
        ):
            raise AssertionError("wrong transfer mode or digest")
        self.objects[key] = body


class Pipeline(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        env = patch.dict(
            os.environ, ELI_TENANT="studio", ELI_TEAM_HOME=str(self.root / "teams")
        )
        env.start()
        self.addCleanup(env.stop)
        self.folder = self.root / "A" / "Beat"
        self.folder.parent.mkdir()
        self.remote = MemoryS3()
        self.base = ledger.prefix(*ledger.scope(self.folder))
        self.now = 100
        fixture = vector("project")
        self.state = fixture["state"]
        self.media = fixture["media"].encode()

    def save(self, base, folder=None, **updates):
        folder = folder or self.folder
        body = dict(name=folder.name, expected=base, state=dict(self.state, **updates))
        result, op = commands.execute(folder.parent, commands.envelope("save", body))
        self.assertEqual(result["revision"], base + 1)
        entry = ledger.status(folder)["pending"][-1]
        self.assertEqual((entry["base_revision"], entry["op_id"]), (base, op))
        return op

    def sync(self, folder=None, fork=False):
        return ledger.drain(
            folder or self.folder,
            self.remote,
            "bucket",
            fork=fork,
            clock=lambda: self.now,
            jitter=lambda: 0,
        )

    def check_objects(self, folder, base, revision):
        self.assertEqual(ledger.verify_chain(folder), revision)
        data = self.remote.objects
        head = json.loads(data[base + "head.json"])
        self.assertEqual(head["revision"], revision)
        self.assertEqual(head["hash"], ledger.status(folder)["head"]["hash"])
        op = head["hash"]
        expected = {base + "head.json"}
        for rev in range(revision, 0, -1):
            record_key = base + f"records/{op}.json"
            revision_key = base + f"revisions/{rev}/{op}.json"
            expected.update([record_key, revision_key])
            self.assertEqual(sha(data[record_key]), op)
            record = json.loads(data[record_key])
            self.assertEqual(
                (record["revision"], record["base_revision"]), (rev, rev - 1)
            )
            self.assertEqual(data[revision_key], data[base + record["ref"]])
            manifest = json.loads(data[revision_key])
            refs = [
                record["ref"],
                manifest["lanes"],
                manifest["cuts"],
                *manifest["samples"],
            ]
            refs.extend("media/" + c["key"] for c in manifest["clips"])
            for ref in refs:
                expected.add(base + ref)
                self.assertEqual(sha(data[base + ref]), Path(ref).stem)
                self.assertEqual(sha((folder / ref).read_bytes()), Path(ref).stem)
            op = record["previous"]
        self.assertEqual(op, "GENESIS")
        self.assertEqual(
            expected,
            {
                k
                for k in data
                if k.startswith(base) and not k.startswith(base + "forks/")
            },
        )

    def test_conflict_and_fork(self):
        contract = json.loads(SCHEMA.read_text())
        schema = MiniSchema(contract)
        self.assertTrue(schema.state(self.state))
        disk.atomic(self.folder / "media" / self.state["clips"][0]["key"], self.media)
        self.save(0)
        saved = json.loads((self.folder / "project.json").read_bytes())
        self.assertTrue(schema.ok(saved, contract["$defs"]["manifest"]))
        self.assertEqual(self.sync(), 1)
        # Copy a closed, checkpointed workspace. Device B stays offline at revision 1.
        other = self.root / "B" / "Beat"
        shutil.copytree(self.folder.parent, other.parent)
        winner = self.save(1, bpm=120)
        self.assertEqual(self.sync(), 1)
        original = self.remote.objects.copy()
        loser = self.save(1, other, bpm=140)
        with self.assertRaises(ledger.Conflict):
            self.sync(other)
        self.assertEqual(self.remote.objects, original)
        (conflict,) = ledger.status(other)["conflicts"]
        self.assertEqual(
            (conflict["op_id"], conflict["remote_revision"], conflict["remote_hash"]),
            (loser, 2, winner),
        )
        self.assertEqual(self.sync(other, fork=True), 2)
        self.assertEqual(self.sync(other, fork=True), 0)
        self.check_objects(self.folder, self.base, 2)
        self.check_objects(other, self.base + f"forks/{loser}/", 2)

    def test_reject_and_rollback(self):
        with self.assertRaisesRegex(ValueError, "bpm"):
            self.save(0, bpm=39)
        self.assertFalse(self.folder.exists())
        self.assertEqual(ledger.verify_chain(self.folder), 0)
        self.assertFalse(ledger.status(self.folder)["pending"])
        self.save(0, clips=[])
        manifest = self.folder / "project.json"
        old, status = manifest.read_bytes(), ledger.status(self.folder)
        prepare = disk.prepare

        def interrupted(*args):
            ref = prepare(*args)
            self.assertEqual(json.loads((self.folder / ref).read_bytes())["bpm"], 123)
            raise OSError("after staging")

        with (
            patch.object(disk, "prepare", interrupted),
            self.assertRaisesRegex(OSError, "after staging"),
        ):
            self.save(1, clips=[], bpm=123)
        self.assertEqual(manifest.read_bytes(), old)
        self.assertEqual(ledger.verify_chain(self.folder), 1)
        self.assertEqual(ledger.status(self.folder), status)
        self.assertEqual(disk.load(self.folder, "load")["bpm"], self.state["bpm"])

    def test_backoff_and_ack_loss(self):
        self.save(0, clips=[])
        self.remote.fail = True
        for attempt, delay in enumerate([30, 60, 120], 1):
            with self.assertRaises(OSError):
                self.sync()
            (job,) = ledger.status(self.folder)["pending"]
            self.assertEqual(
                (job["attempts"], job["next_attempt"]), (attempt, self.now + delay)
            )
            self.now += delay - 1
            self.assertEqual(self.sync(), 0)
            self.now += 1
        self.remote.fail = False
        self.assertEqual(self.sync(), 1)
        self.check_objects(self.folder, self.base, 1)
        self.save(1, clips=[], bpm=240)
        self.remote.interrupt = "after"
        with self.assertRaises(TimeoutError):
            self.sync()
        self.remote.interrupt = None
        self.now += 30
        self.assertEqual([self.sync(), self.sync()], [0, 0])
        self.assertEqual(len(self.remote.cas), 2)
        self.assertFalse(ledger.status(self.folder)["pending"])
        self.check_objects(self.folder, self.base, 2)

    def test_managed_large_media(self):
        data = bytes(range(256)) * (96 * 1024) + b"tail"
        key = sha(data) + ".mp4"
        disk.atomic(self.folder / "media" / key, data)
        self.save(0, clips=[dict(self.state["clips"][0], key=key)])
        transfer = SimpleNamespace(TransferConfig=SimpleNamespace)
        with patch.dict(sys.modules, {"boto3.s3.transfer": transfer}):
            self.assertEqual(self.sync(), 1)
        self.assertEqual(self.remote.parts, [8 * 1024**2] * 3 + [4])
        self.check_objects(self.folder, self.base, 1)
