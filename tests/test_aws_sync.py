"""Outbox worker tests with a fake AWS client. No network or credentials used."""

import importlib, json, os, sys, tempfile, unittest
import io, threading
from contextlib import redirect_stdout
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch
from pathlib import Path


class Fake:
    def __init__(self):
        self.calls, self.fail = [], set()
        self.objects = {}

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
                    if op == "head_object":
                        return fake.objects.get(kw["Key"], {})
                    if op == "put_object":
                        fake.objects[kw["Key"]] = kw
                    return {}

                def upload_fileobj(f, bucket, key, ExtraArgs, **options):
                    fake.calls.append((service, "upload_fileobj", key))
                    fake.objects[key] = dict(Body=f.read(), Metadata=ExtraArgs["Metadata"])

                return upload_fileobj if op == "upload_fileobj" else call

        return Client()


class OutboxTest(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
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
        sys.modules.pop("eli_aws_sync", None)
        self.tmp.cleanup()

    def test_archive_includes_imported_audio(self):
        (self.project / "video.proxy.mp4").write_bytes(b"proxy")
        job = self.m.enqueue("Session")
        fake = Fake()
        self.assertIn("1 sent", self.m.run(fake))
        keys = [c[2] for c in fake.calls if c[1] == "upload_fileobj"]
        self.assertTrue(any(k.endswith("b.mp3") for k in keys))
        self.assertTrue(any(k.endswith("c.flac") for k in keys))
        self.assertFalse(any(k.endswith("skip.txt") for k in keys))
        self.assertTrue(any(k.endswith("masters/a.wav") for k in keys))
        self.assertTrue(any(k.endswith("previews/video.proxy.mp4") for k in keys))
        self.assertTrue(any(k.endswith("previews/b.mp3") for k in keys))
        manifest = next(v for k, v in fake.objects.items() if k.endswith("/manifest.json"))
        self.assertEqual(manifest["Metadata"]["op_id"], job)
        mapping = {row["path"]: row["object"] for row in json.loads(manifest["Body"])}
        self.assertEqual(mapping["a.wav"], "masters/a.wav")
        # Simulate a missing local receipt after a completed archive.
        record = json.loads((self.m.ROOT / "receipts" / (job + ".json")).read_bytes())
        self.assertEqual(record["op_id"], job)
        (self.project / "a.wav").write_bytes(b"changed")
        fake.calls.clear()
        self.m.dispatch(record, fake, "eli-bucket")
        self.assertEqual([c[1] for c in fake.calls], ["head_object"])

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

    def test_backoff_status_exhaustion_and_manual_retry(self):
        job = self.m.enqueue("Session")
        path = self.m.OUTBOX / (job + ".json")
        now = 100
        calls = []

        def down(service):
            calls.append(service)
            raise TimeoutError("offline")

        for attempt in range(1, self.m.MAX_ATTEMPTS + 1):
            self.assertEqual(self.m.process(down, clock=lambda: now, jitter=lambda: 0)[1], 1)
            if attempt == self.m.MAX_ATTEMPTS:
                break
            record = json.loads(path.read_bytes())
            self.assertEqual(record["attempts"], attempt)
            self.assertIn("offline", record["last_error"])
            now += min(3600, 30 * 2 ** (attempt - 1))
            self.assertEqual(record["next_attempt"], now)
            self.m.process(down, clock=lambda: now - 1)
            self.assertEqual(len(calls), attempt)
            out = io.StringIO()
            with redirect_stdout(out):
                self.m.main(["status"])
            self.assertEqual(json.loads(out.getvalue())["next_attempt"][job], now)
        self.assertEqual(self.m.status()["failed"], 1)
        with redirect_stdout(io.StringIO()):
            self.m.main(["retry", job])
        self.assertNotIn("attempts", json.loads(path.read_bytes()))
        self.assertIn("1 sent", self.m.run(Fake()))

    def test_cloud_classification(self):
        for exc in (ImportError(), type("NoCredentialsError", (Exception,), {})()):
            self.assertTrue(self.m.transient(exc))
        for code, status, retry in (("AccessDenied", 403, False), ("Throttling", 400, True),
                                    ("Unknown", 503, True), ("BadInput", 400, False)):
            with self.subTest(code=code):
                job = self.m.enqueue("Session")
                exc = Exception(code)
                exc.response = {"Error": {"Code": code}, "ResponseMetadata": {"HTTPStatusCode": status}}
                def fail(service):
                    raise exc
                self.m.process(fail, clock=lambda: 0, jitter=lambda: 0.5)
                folder = self.m.OUTBOX if retry else self.m.FAILED
                data = json.loads((folder / (job + ".json")).read_bytes())
                self.assertEqual(data.get("next_attempt"), 33.75 if retry else None)

    def test_stale_recovery_and_receipts(self):
        jobs = {}
        for service in self.m.SERVICES:
            job = self.m.enqueue("Session", service, source=self.base + "a/",
                                 settings={"FileInput": self.base + "in.mp4"})
            jobs[service] = job
            path = self.m.claim(self.m.OUTBOX / (job + ".json"), lambda: 100)
            if service == "mediaconvert":
                data = json.loads(path.read_bytes())
                path.write_text(json.dumps(dict(data, started=100)))
                os.utime(path, (100, 100))
        fake = Fake()
        self.m.process(fake, clock=lambda: 129)
        self.assertFalse(fake.calls)
        self.m.process(fake, clock=lambda: 135)
        self.assertEqual({c[0] for c in fake.calls}, {"s3", "mediaconvert"})
        self.assertEqual(next(c[2]["ClientRequestToken"] for c in fake.calls if c[0] == "mediaconvert"),
                         jobs["mediaconvert"])
        self.assertEqual(set(self.m.status()["stale"]),
                         {jobs[k] for k in ("batch", "events", "lambda", "dynamo")})
        with redirect_stdout(io.StringIO()):
            self.m.main(["requeue", jobs["batch"]])
        self.assertIn("1 sent", self.m.run(fake))
        # A crash between receipt publication and cleanup must not resend.
        path = self.m.WORKING / (jobs["s3"] + ".json")
        path.write_bytes((self.m.ROOT / "receipts" / path.name).read_bytes())
        os.utime(path, (100, 100))
        fake.calls.clear()
        self.m.run(fake)
        self.assertFalse(fake.calls)
        self.assertFalse(path.exists())

    def test_concurrent_claim_and_long_running_worker(self):
        job = self.m.enqueue("Session")
        path = self.m.OUTBOX / (job + ".json")
        barrier = threading.Barrier(2)

        def race():
            barrier.wait()
            return self.m.claim(path, lambda: 100)

        with ThreadPoolExecutor(2) as pool:
            winners = [f.result() for f in [pool.submit(race), pool.submit(race)]]
        self.assertEqual(winners.count(None), 1)
        with self.m.worker_lock() as acquired:
            self.assertTrue(acquired)
            self.assertIn("busy", self.m.run(Fake()))
        self.assertIn("1 sent", self.m.run(Fake()))


if __name__ == "__main__":
    unittest.main()
