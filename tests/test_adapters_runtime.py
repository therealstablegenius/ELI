"""Tests for Tier 0 isolation, adapter registry, background worker pool, and event hooks."""

from __future__ import annotations

import base64
import io
import os
from pathlib import Path
import struct
import tempfile
import threading
import time
import unittest
from unittest import mock
import wave

from core.adapters import (
    AdapterRegistry,
    AdapterSpec,
    AdapterUnavailableError,
    AwsSyncAdapter,
    FakeAwsSyncAdapter,
    FakeGithubImportAdapter,
    FakeOllamaAdapter,
    GithubImportAdapter,
    OllamaAdapter,
    TIER0_FEATURES,
    default_registry,
    guard_adapter,
)
from core import disk_store as store
from core.startup import create_eli_runtime
import eli_saas_core as ledger


def _sample_wav_b64() -> str:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(44100)
        w.writeframes(struct.pack("<16h", *([1000] * 16)))
    return base64.b64encode(buf.getvalue()).decode("ascii")


def _minimal_valid_state() -> dict:
    pad = {
        "id": 0,
        "start": 0.0,
        "end": 1.0,
        "gain": 100,
        "pan": 0,
        "cut": 20000,
        "attack": 0,
        "fade": 0,
        "tune": 0,
        "group": 0,
    }
    bank = [dict(pad) for _ in range(16)]
    lanes = [[[[0] * 128 for _ in range(16)] for _ in range(8)]]
    return {
        "version": 1,
        "bpm": 120,
        "swing": 50,
        "bars": 1,
        "pattern": 0,
        "bank": 0,
        "ppqn": 480,
        "sensitivity": 30,
        "gap": 120,
        "song": [0],
        "banks": [bank],
        "lanes": lanes,
        "cuts": [],
        "raw": [],
        "samples": [_sample_wav_b64()],
        "clips": [],
        "vocals": [],
    }


class TestAdaptersAndTier0(unittest.TestCase):
    def test_capabilities_shape(self):
        caps = default_registry().capabilities()
        self.assertIn("tier0", caps)
        self.assertTrue(caps["tier0"]["available"])
        self.assertEqual(caps["tier0"]["features"], list(TIER0_FEATURES))
        self.assertIn("adapters", caps)
        expected = {"github", "ollama", "aws", "blueback", "video_render"}
        self.assertEqual(set(caps["adapters"].keys()), expected)
        for name, info in caps["adapters"].items():
            self.assertEqual(info["name"], name)
            self.assertEqual(info["tier"], 1)
            self.assertIsInstance(info["enabled_by"], str)
            self.assertIsInstance(info["module"], str)
            self.assertIsInstance(info["available"], bool)
            if not info["available"]:
                self.assertIsInstance(info["reason"], str)
                self.assertTrue(info["reason"])

    def test_each_adapter_unavailable_path(self):
        # github: default eli_sources.json has empty roots
        reg = default_registry()
        gh = reg.status("github")
        self.assertFalse(gh["available"])
        self.assertIn("roots", gh["reason"])

        # ollama: invalid configuration reported via configured() (no Pydantic required)
        fake_ollama_mod = mock.MagicMock()
        fake_ollama_mod.configured.return_value = False
        with mock.patch("importlib.import_module", return_value=fake_ollama_mod):
            ol = reg.status("ollama")
            self.assertFalse(ol["available"])
            self.assertEqual(ol["reason"], "invalid Ollama configuration")
            with self.assertRaises(AdapterUnavailableError) as ctx:
                guard_adapter("ollama", lambda: None, registry=reg)
            self.assertEqual(str(ctx.exception), "not available: invalid Ollama configuration")

        fake_ollama_mod.configured.return_value = True
        with mock.patch("importlib.import_module", return_value=fake_ollama_mod):
            ol_ok = reg.status("ollama")
            self.assertTrue(ol_ok["available"])
            self.assertIsNone(ol_ok["reason"])

        # aws: ELI_AWS not set
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("ELI_AWS", None)
            aws = reg.status("aws")
            self.assertFalse(aws["available"])
            self.assertIn("ELI_AWS", aws["reason"])
            with self.assertRaises(AdapterUnavailableError) as ctx:
                guard_adapter("aws", lambda: None, registry=reg)
            self.assertTrue(str(ctx.exception).startswith("not available: "))

        # blueback: ELI_BLUEBACK_TOKEN not set
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("ELI_BLUEBACK_TOKEN", None)
            bb = reg.status("blueback")
            self.assertFalse(bb["available"])
            self.assertIn("ELI_BLUEBACK_TOKEN", bb["reason"])
            with self.assertRaises(AdapterUnavailableError) as ctx:
                guard_adapter("blueback", lambda: None, registry=reg)
            self.assertTrue(str(ctx.exception).startswith("not available: "))

        # video_render: ffmpeg/ffprobe missing from PATH
        with mock.patch("shutil.which", return_value=None):
            vr = reg.status("video_render")
            self.assertFalse(vr["available"])
            self.assertIn("ffmpeg", vr["reason"])
            with self.assertRaises(AdapterUnavailableError) as ctx:
                guard_adapter("video_render", lambda: None, registry=reg)
            self.assertTrue(str(ctx.exception).startswith("not available: "))

    def test_broken_adapter_call_returns_clean_unavailable_error(self):
        broken_reg = AdapterRegistry(
            [
                AdapterSpec(
                    name="ollama",
                    tier=1,
                    enabled_by="test",
                    module="ai.ollama_bridge",
                    probe=lambda: (True, None),
                )
            ]
        )

        def _boom():
            raise ConnectionRefusedError("Ollama daemon not running")

        with self.assertRaises(AdapterUnavailableError) as ctx:
            broken_reg.guard("ollama", _boom)
        self.assertEqual(
            str(ctx.exception), "not available: Ollama daemon not running"
        )

    def test_tier0_save_recall_works_with_all_adapters_disabled(self):
        disabled_reg = AdapterRegistry(
            [
                AdapterSpec(
                    name=name,
                    tier=1,
                    enabled_by="disabled",
                    module="none",
                    probe=lambda n=name: (False, f"{n} disabled"),
                )
                for name in ("github", "ollama", "aws", "blueback", "video_render")
            ]
        )
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"ELI_HOME": tmp}, clear=False):
                os.environ.pop("ELI_TENANT", None)
                with create_eli_runtime(
                    profile="local", port=0, adapters=disabled_reg
                ) as rt:
                    caps = rt.capabilities()
                    self.assertTrue(caps["tier0"]["available"])
                    self.assertTrue(
                        all(not a["available"] for a in caps["adapters"].values())
                    )
                    folder = rt.workspace_root / "Session1"
                    state = _minimal_valid_state()
                    rev, _ = ledger.transition(
                        folder,
                        0,
                        "save",
                        lambda: store.save(folder, state),
                    )
                    self.assertEqual(rev, 1)
                    recalled = store.load(folder, "load")
                    self.assertEqual(recalled["bpm"], 120)
                    self.assertEqual(len(recalled["samples"]), 1)
                    self.assertEqual(ledger.revision(folder), 1)


    def test_narrow_adapter_interfaces_and_fakes(self):
        fake_aws = FakeAwsSyncAdapter()
        fake_github = FakeGithubImportAdapter()
        fake_ollama = FakeOllamaAdapter(response={"threshold": 30, "gap": 150})

        self.assertIsInstance(fake_aws, AwsSyncAdapter)
        self.assertIsInstance(fake_github, GithubImportAdapter)
        self.assertIsInstance(fake_ollama, OllamaAdapter)

        reg = default_registry(aws=fake_aws, github=fake_github, ollama=fake_ollama)
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"ELI_HOME": tmp, "ELI_TENANT": "local"}):
                runtime = create_eli_runtime("local", adapters=reg)
                try:
                    job = runtime.adapters.aws.enqueue("Beat94", "s3")
                    self.assertEqual(job["project"], "Beat94")
                    summary, failed = runtime.adapters.aws.process()
                    self.assertEqual(failed, 0)
                    self.assertIn("1 sent", summary)

                    imported = runtime.adapters.github.ingest("Beat94", "packs", "drums/kick.wav")
                    self.assertEqual(imported.name, "kick.wav")
                    self.assertEqual(len(fake_github.calls), 1)

                    proposal = runtime.adapters.ollama.suggest()
                    self.assertEqual(proposal, {"threshold": 30, "gap": 150})
                    self.assertEqual(fake_ollama.calls, 1)
                finally:
                    runtime.close()


class TestRuntimeWorkerPoolAndEvents(unittest.TestCase):
    def _make_runtime(self, tmp: str, **kwargs):
        with mock.patch.dict(os.environ, {"ELI_HOME": tmp}, clear=False):
            return create_eli_runtime(profile="local", port=0, **kwargs)

    def test_job_success_failure_and_bounded_history(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self._make_runtime(tmp) as rt:
                rt.max_job_history = 3
                completed_events: list[dict] = []
                failed_events: list[dict] = []
                done_ok = threading.Event()
                done_err = threading.Event()

                rt.subscribe(
                    "job_completed",
                    lambda p: (completed_events.append(p), done_ok.set()),
                )
                rt.subscribe(
                    "job_failed",
                    lambda p: (failed_events.append(p), done_err.set()),
                )

                jid_ok = rt.submit("ok-job", lambda: 42)
                self.assertTrue(done_ok.wait(timeout=5))
                st_ok = rt.job_status(jid_ok)
                self.assertIsNotNone(st_ok)
                self.assertEqual(st_ok["status"], "ok")
                self.assertIsNone(st_ok["error"])
                self.assertIsNotNone(st_ok["queued_at"])
                self.assertIsNotNone(st_ok["started_at"])
                self.assertIsNotNone(st_ok["finished_at"])
                self.assertEqual(len(completed_events), 1)

                def _fail():
                    raise RuntimeError("boom-job-error")

                jid_err = rt.submit("fail-job", _fail)
                self.assertTrue(done_err.wait(timeout=5))
                st_err = rt.job_status(jid_err)
                self.assertEqual(st_err["status"], "error")
                self.assertEqual(st_err["error"], "boom-job-error")
                self.assertEqual(len(failed_events), 1)

                # Submit more jobs to verify bounded history cap
                for i in range(4):
                    ev = threading.Event()
                    rt.submit(f"extra-{i}", ev.set)
                    self.assertTrue(ev.wait(timeout=5))
                table = rt.job_status()
                self.assertLessEqual(len(table["jobs"]), 3)

    def test_raising_subscriber_does_not_break_emit_or_other_subscribers(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self._make_runtime(tmp) as rt:
                seen: list[dict] = []

                def _bad(_payload):
                    raise RuntimeError("subscriber crashed")

                rt.subscribe("project_saved", _bad)
                rt.subscribe("project_saved", seen.append)
                # Must not raise
                rt.emit("project_saved", {"project": "Beat1", "revision": 1})
                self.assertEqual(seen, [{"project": "Beat1", "revision": 1}])

    def test_shutdown_with_running_job_and_no_threads_left_alive(self):
        with tempfile.TemporaryDirectory() as tmp:
            rt = self._make_runtime(tmp)
            started = threading.Event()
            release = threading.Event()

            def _slow_job():
                started.set()
                release.wait(timeout=2)

            jid = rt.submit("slow-job", _slow_job)
            self.assertTrue(started.wait(timeout=5))

            # Release shortly after close begins so close waits cleanly
            threading.Timer(0.1, release.set).start()
            rt.close(timeout=5.0)

            self.assertEqual(rt.job_status(jid)["status"], "ok")
            with self.assertRaises(RuntimeError):
                rt.submit("after-close", lambda: None)

            worker_threads = [
                t
                for t in threading.enumerate()
                if t.name.startswith("eli-worker") and t.is_alive()
            ]
            self.assertEqual(worker_threads, [])


if __name__ == "__main__":
    unittest.main()
