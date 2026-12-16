"""Outbox worker tests with a fake AWS client. No network or credentials used."""

import importlib, json, os, sys, tempfile, unittest
from pathlib import Path


class Fake:
    def __init__(self):
        self.calls, self.fail = [], set()

    def __call__(self, service):
        fake = self

        class Client:
            def __getattr__(self, op):
                def call(**kw):
                    fake.calls.append((service, op, kw))
                    if service in fake.fail:
                        raise RuntimeError(service + " down")
                    if op == "submit_job":
                        return {"jobId": "b1"}
                    if op == "create_job":
                        return {"Job": {"Id": "m1"}}
                    if op == "put_events":
                        return {"FailedEntryCount": 0}
                    if op == "upload_fileobj":
                        kw["Fileobj"] = None
                    return {}

                def upload_fileobj(f, bucket, key):
                    fake.calls.append((service, "upload_fileobj", key))

                return upload_fileobj if op == "upload_fileobj" else call

        return Client()


class OutboxTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ.update(ELI_HOME=self.tmp.name, ELI_TENANT="acme", ELI_AWS="1", ELI_BUCKET="eli-bucket")
        for k in ("ELI_QUEUE", "ELI_JOB", "ELI_ROLE"):
            os.environ[k] = "x"
        sys.modules.pop("eli_aws_sync", None)
        self.m = importlib.import_module("eli_aws_sync")
        self.project = self.m.ROOT / "Session"
        self.project.mkdir(parents=True)
        (self.project / "project.json").write_text("{}")
        for name in ("a.wav", "b.mp3", "c.flac", "skip.txt"):
            (self.project / name).write_bytes(b"x")
        t, p = self.m.scope(self.project)
        self.base = "s3://eli-bucket/" + self.m.prefix(t, p)

    def tearDown(self):
        self.tmp.cleanup()

    def test_archive_includes_imported_audio(self):
        self.m.enqueue("Session")
        fake = Fake()
        self.assertIn("1 sent", self.m.run(fake))
        keys = [c[2] for c in fake.calls if c[1] == "upload_fileobj"]
        self.assertTrue(any(k.endswith("b.mp3") for k in keys))
        self.assertTrue(any(k.endswith("c.flac") for k in keys))
        self.assertFalse(any(k.endswith("skip.txt") for k in keys))

    def test_batch_source_written_atomically_and_scoped(self):
        job = self.m.enqueue("Session", "batch", source=self.base + "archives/x/")
        data = json.loads((self.m.OUTBOX / (job + ".json")).read_text())
        self.assertEqual(data["source"], self.base + "archives/x/")
        with self.assertRaises(ValueError):
            self.m.enqueue("Session", "batch", source="s3://eli-bucket/tenants/other/")
        with self.assertRaises(ValueError):
            self.m.enqueue("Session", "batch")

    def test_mediaconvert_locations_must_stay_in_project(self):
        good = {"Inputs": [{"FileInput": self.base + "in.mp4"}],
                "OutputGroups": [{"OutputGroupSettings": {"FileGroupSettings": {"Destination": self.base + "out/"}}}]}
        self.m.enqueue("Session", "mediaconvert", settings=good)
        bad = {"Inputs": [{"FileInput": "s3://someone-else/in.mp4"}]}
        with self.assertRaises(ValueError):
            self.m.enqueue("Session", "mediaconvert", settings=bad)
        with self.assertRaises(ValueError):
            self.m.enqueue("Session", "mediaconvert", settings={"Inputs": []})
        # A tampered queue file is rejected by the worker too.
        job = self.m.enqueue("Session", "mediaconvert", settings=good)
        path = self.m.OUTBOX / (job + ".json")
        rec = json.loads(path.read_text()); rec["settings"] = bad
        path.write_text(json.dumps(rec))
        fake = Fake()
        self.assertIn("1 failed", self.m.run(fake))
        self.assertEqual([c for c in fake.calls if c[1] == "create_job"].__len__(), 1)

    def test_one_failure_does_not_stop_the_run(self):
        self.m.enqueue("Session", "batch", source=self.base + "a/")
        self.m.enqueue("Session")
        fake = Fake(); fake.fail.add("batch")
        summary, failed = self.m.process(fake)
        self.assertEqual(failed, 1)
        self.assertIn("1 sent", summary)
        failed_files = list(self.m.FAILED.glob("*.json"))
        self.assertEqual(len(failed_files), 1)
        self.assertIn("batch down", json.loads(failed_files[0].read_text())["error"])
        self.assertEqual(list(self.m.OUTBOX.glob("*.json")), [])
        self.assertEqual(len(list((self.m.ROOT / "receipts").glob("*.json"))), 1)

    def test_claimed_jobs_are_not_dispatched_twice(self):
        job = self.m.enqueue("Session")
        path = self.m.OUTBOX / (job + ".json")
        self.assertIsNotNone(self.m.claim(path))
        self.assertIsNone(self.m.claim(path))  # second worker loses the race
        fake = Fake()
        summary = self.m.run(fake)
        self.assertEqual(fake.calls, [])
        self.assertIn("1 in outbox/working", summary)

    def test_local_only_without_flag(self):
        os.environ["ELI_AWS"] = "0"
        self.m.enqueue("Session")
        self.assertEqual(self.m.run(Fake()), "Local only • queue unchanged")
        self.assertEqual(len(list(self.m.OUTBOX.glob("*.json"))), 1)


if __name__ == "__main__":
    unittest.main()
