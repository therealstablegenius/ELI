"""Tests for core.log structured JSON logging."""

from __future__ import annotations

import io
import json
import os
import unittest
from unittest import mock

from core.log import current_level, debug, error, info, log_event, timed_event, warning


class TestStructuredLog(unittest.TestCase):
    def test_quiet_by_default(self):
        buf = io.StringIO()
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("ELI_LOG", None)
            self.assertEqual(current_level(), "quiet")
            self.assertIsNone(info("project_saved", project="Beat94", stream=buf))
            self.assertIsNone(error("sync_failed", project="Beat94", stream=buf))
            self.assertEqual(buf.getvalue(), "")

    def test_level_filtering_and_json_line_shape(self):
        buf = io.StringIO()
        with mock.patch.dict(os.environ, {"ELI_LOG": "warning"}):
            self.assertEqual(current_level(), "warning")
            self.assertIsNone(debug("d", stream=buf))
            self.assertIsNone(info("i", stream=buf))
            rec = warning(
                "outbox_retry",
                tenant="studio_a",
                project="Beat94",
                revision=4,
                op_id="op-123",
                duration_ms=12.3456,
                stream=buf,
            )
            self.assertIsNotNone(rec)
            lines = buf.getvalue().splitlines()
            self.assertEqual(len(lines), 1)
            parsed = json.loads(lines[0])
            self.assertEqual(parsed["level"], "warning")
            self.assertEqual(parsed["event"], "outbox_retry")
            self.assertEqual(parsed["tenant"], "studio_a")
            self.assertEqual(parsed["project"], "Beat94")
            self.assertEqual(parsed["revision"], 4)
            self.assertEqual(parsed["op_id"], "op-123")
            self.assertEqual(parsed["duration_ms"], 12.346)
            self.assertIn("ts", parsed)

    def test_redacts_secret_like_extra_keys(self):
        buf = io.StringIO()
        with mock.patch.dict(os.environ, {"ELI_LOG": "info"}):
            log_event(
                "auth_check",
                api_token="super-secret-value",
                webhook_secret="whsec_1234",
                safe_note="ok",
                stream=buf,
            )
        parsed = json.loads(buf.getvalue().strip())
        self.assertEqual(parsed["api_token"], "[REDACTED]")
        self.assertEqual(parsed["webhook_secret"], "[REDACTED]")
        self.assertEqual(parsed["safe_note"], "ok")
        self.assertNotIn("super-secret-value", buf.getvalue())
        self.assertNotIn("whsec_1234", buf.getvalue())

    def test_timed_event_success_and_error(self):
        buf = io.StringIO()
        with mock.patch.dict(os.environ, {"ELI_LOG": "info"}):
            with timed_event(
                "project_saved",
                tenant="local",
                project="Beat94",
                op_id="op-1",
                stream=buf,
            ) as ctx:
                ctx["revision"] = 7

            with self.assertRaises(RuntimeError):
                with timed_event(
                    "project_saved",
                    tenant="local",
                    project="Beat94",
                    op_id="op-2",
                    stream=buf,
                ):
                    raise RuntimeError("disk full")

        lines = [json.loads(line) for line in buf.getvalue().splitlines()]
        self.assertEqual(len(lines), 2)
        self.assertEqual(lines[0]["level"], "info")
        self.assertEqual(lines[0]["revision"], 7)
        self.assertGreaterEqual(lines[0]["duration_ms"], 0.0)
        self.assertEqual(lines[1]["level"], "error")
        self.assertEqual(lines[1]["op_id"], "op-2")
        self.assertIn("disk full", lines[1]["error"])


if __name__ == "__main__":
    unittest.main()
