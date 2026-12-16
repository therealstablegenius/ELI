"""Tests for the unified ELI entry point, runtime factory, and backward-compatible wrappers."""

from __future__ import annotations

import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock
import urllib.request

from core.startup import (
    StartupError,
    VERSION,
    create_eli_runtime,
    format_config_summary,
    is_loopback_host,
)

REPO_ROOT = Path(__file__).resolve().parent.parent


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _run_cli(
    args: list[str], env: dict[str, str] | None = None, unset: tuple[str, ...] = ()
) -> subprocess.CompletedProcess:
    full_env = os.environ.copy()
    full_env["PYTHONPATH"] = str(REPO_ROOT)
    for name in unset:
        full_env.pop(name, None)
    if env:
        full_env.update(env)
    return subprocess.run(
        [sys.executable, *args],
        cwd=REPO_ROOT,
        env=full_env,
        capture_output=True,
        text=True,
        timeout=15,
    )


class TestEntrypointCLI(unittest.TestCase):
    def test_version_per_mode(self):
        for mode in ("local", "hosted", "waveshare", "studio"):
            with self.subTest(mode=mode):
                res = _run_cli(["main.py", "--mode", mode, "--version"])
                self.assertEqual(res.returncode, 0, res.stderr)
                self.assertIn(f"ELI {VERSION}", res.stdout)

    def test_default_mode_is_local(self):
        with tempfile.TemporaryDirectory() as tmp:
            port = _free_port()
            res = _run_cli(
                ["main.py", "--check", "--port", str(port)],
                env={"ELI_HOME": tmp},
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertIn("mode=local", res.stdout)
            self.assertIn(f"127.0.0.1:{port}", res.stdout)
            self.assertIn("Configuration OK", res.stdout)

    def test_check_waveshare_mode_without_chromium(self):
        with tempfile.TemporaryDirectory() as tmp:
            port = _free_port()
            res = _run_cli(
                ["main.py", "--mode", "waveshare", "--check", "--port", str(port)],
                env={
                    "ELI_HOME": tmp,
                    "CHROME": "/nonexistent/chromium-binary",
                },
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertIn("mode=waveshare", res.stdout)
            self.assertIn("kiosk_browser: not found", res.stdout)
            self.assertIn("not found", res.stderr)

    def test_check_studio_mode_without_blueback_fails_cleanly(self):
        with tempfile.TemporaryDirectory() as tmp:
            port = _free_port()
            res = _run_cli(
                ["main.py", "--mode", "studio", "--check", "--port", str(port)],
                env={"ELI_HOME": tmp},
            )
            # Unless sibling Blueback happens to be installed, studio --check fails cleanly.
            if not (REPO_ROOT.parent / "Blueback" / "src" / "server.mjs").is_file():
                self.assertEqual(res.returncode, 1)
                self.assertIn("Blueback companion", res.stderr)

    def test_check_hosted_mode_reports_missing_deps_or_passes(self):
        with tempfile.TemporaryDirectory() as tmp:
            port = _free_port()
            res = _run_cli(
                ["main.py", "--mode", "hosted", "--check", "--port", str(port)],
                env={"ELI_TEAM_HOME": tmp},
            )
            if res.returncode == 0:
                self.assertIn("mode=hosted", res.stdout)
                self.assertIn("Configuration OK", res.stdout)
            else:
                self.assertEqual(res.returncode, 1)
                self.assertIn("Flask and waitress", res.stderr)

    def test_refuses_non_loopback_without_opt_in(self):
        with tempfile.TemporaryDirectory() as tmp:
            res = _run_cli(
                ["main.py", "--check", "--host", "0.0.0.0", "--port", "0"],
                env={"ELI_HOME": tmp},
            )
            self.assertEqual(res.returncode, 1)
            self.assertIn("--allow-non-loopback", res.stderr)

    def test_allows_non_loopback_with_opt_in_for_local(self):
        with tempfile.TemporaryDirectory() as tmp:
            res = _run_cli(
                [
                    "main.py",
                    "--check",
                    "--host",
                    "0.0.0.0",
                    "--port",
                    "0",
                    "--allow-non-loopback",
                ],
                env={"ELI_HOME": tmp},
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertIn("loopback=False", res.stdout)

    def test_hosted_non_loopback_requires_https_origin(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(
                os.environ,
                {"ELI_TEAM_HOME": tmp},
                clear=False,
            ):
                os.environ.pop("ELI_TEAM_ORIGIN", None)
                with mock.patch("importlib.util.find_spec", return_value=object()):
                    with self.assertRaises(StartupError) as ctx:
                        create_eli_runtime(
                            profile="hosted",
                            host="0.0.0.0",
                            port=8754,
                            allow_non_loopback=True,
                            create_dirs=False,
                        )
                    self.assertIn("https://", str(ctx.exception))

    def test_hosted_stripe_partial_config_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(
                os.environ,
                {
                    "ELI_TEAM_HOME": tmp,
                    "ELI_STRIPE_PRICE": "price_test_123",
                },
                clear=False,
            ):
                os.environ.pop("ELI_STRIPE_KEY", None)
                os.environ.pop("ELI_STRIPE_WEBHOOK", None)
                with mock.patch("importlib.util.find_spec", return_value=object()):
                    with self.assertRaises(StartupError) as ctx:
                        create_eli_runtime(
                            profile="hosted",
                            port=0,
                            create_dirs=False,
                        )
                    self.assertIn("ELI_STRIPE_KEY", str(ctx.exception))
                    self.assertIn("ELI_STRIPE_WEBHOOK", str(ctx.exception))

    def test_config_summary_never_leaks_secrets(self):
        secret_reg = "super-secret-reg-token-999"
        secret_bb = "super-secret-bb-token-888"
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(
                os.environ,
                {
                    "ELI_HOME": tmp,
                    "ELI_REGISTRATION": secret_reg,
                    "ELI_BLUEBACK_TOKEN": secret_bb,
                },
                clear=False,
            ):
                rt = create_eli_runtime(profile="local", port=0, create_dirs=False)
                summary = format_config_summary(rt, include_capabilities=True)
                self.assertNotIn(secret_reg, summary)
                self.assertNotIn(secret_bb, summary)
                self.assertIn("blueback_token_configured: yes", summary)

    def test_local_mode_never_imports_hosted_or_aws_packages(self):
        code = (
            "import sys, tempfile, os; "
            "tmp = tempfile.mkdtemp(); "
            "os.environ['ELI_HOME'] = tmp; "
            "import main; "
            "from core.startup import create_eli_runtime; "
            "rt = create_eli_runtime(profile='local', port=0, create_dirs=False); "
            "rt.capabilities(); "
            "forbidden = [m for m in ('flask', 'waitress', 'stripe', 'boto3') if m in sys.modules]; "
            "assert not forbidden, f'Forbidden modules imported: {forbidden}'; "
            "print('OK')"
        )
        res = _run_cli(["-c", code])
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(res.stdout.strip(), "OK")

    def test_launch_studio_wrapper_still_works(self):
        res = _run_cli(["launch_studio.py", "--version"])
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn(f"ELI {VERSION}", res.stdout)

    def test_is_loopback_host(self):
        self.assertTrue(is_loopback_host("127.0.0.1"))
        self.assertTrue(is_loopback_host("127.0.1.1"))
        self.assertTrue(is_loopback_host("::1"))
        self.assertTrue(is_loopback_host("[::1]"))
        self.assertTrue(is_loopback_host("localhost"))
        self.assertFalse(is_loopback_host("0.0.0.0"))
        self.assertFalse(is_loopback_host("192.168.1.10"))
        self.assertFalse(is_loopback_host("example.com"))

    def test_start_serve_stop_local_on_free_port(self):
        with tempfile.TemporaryDirectory() as tmp:
            port = _free_port()
            env = os.environ.copy()
            env["ELI_HOME"] = tmp
            env["PYTHONPATH"] = str(REPO_ROOT)
            proc = subprocess.Popen(
                [
                    sys.executable,
                    "main.py",
                    "--mode",
                    "local",
                    "--no-browser",
                    "--port",
                    str(port),
                ],
                cwd=REPO_ROOT,
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            try:
                assert proc.stdout is not None
                ready_line = proc.stdout.readline()
                self.assertIn(f"http://127.0.0.1:{port}", ready_line)

                url = f"http://127.0.0.1:{port}/"
                with urllib.request.urlopen(url, timeout=5) as resp:
                    self.assertEqual(resp.status, 200)
                    body = resp.read()
                    self.assertIn(b"<!doctype html>", body[:200].lower())

                with urllib.request.urlopen(
                    f"http://127.0.0.1:{port}/capabilities", timeout=5
                ) as resp:
                    self.assertEqual(resp.status, 200)
                    caps = json.loads(resp.read())
                    self.assertTrue(caps["tier0"]["available"])
                    self.assertIn("ollama", caps["adapters"])

                with urllib.request.urlopen(
                    f"http://127.0.0.1:{port}/jobs", timeout=5
                ) as resp:
                    self.assertEqual(resp.status, 200)
                    jobs = json.loads(resp.read())
                    self.assertEqual(jobs, {"jobs": []})

                proc.send_signal(signal.SIGTERM)
                exit_code = proc.wait(timeout=5)
                self.assertEqual(exit_code, 0)
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait(timeout=5)
                if proc.stdout:
                    proc.stdout.close()
                if proc.stderr:
                    proc.stderr.close()

    def test_print_config_redacts_secrets(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = {
                "ELI_HOME": tmp,
                "ELI_TENANT": "studio_a",
                "ELI_LOG": "info",
                "ELI_BLUEBACK_TOKEN": "bb_super_secret_token_999",
                "ELI_STRIPE_KEY": "sk_live_never_show_this",
                "ELI_STRIPE_WEBHOOK": "whsec_never_show_this",
                "ELI_REGISTRATION": "reg_secret_value_123",
                "AWS_SECRET_ACCESS_KEY": "aws_secret_never_show",
                "GITHUB_TOKEN": "ghp_never_show_this",
            }
            # The developer's own shell may hold AWS keys; this test expects them absent.
            proc = _run_cli(["main.py", "--print-config"], env=env, unset=("AWS_ACCESS_KEY_ID",))
            self.assertEqual(proc.returncode, 0, proc.stderr)
            combined = proc.stdout + proc.stderr
            for secret_val in (
                "bb_super_secret_token_999",
                "sk_live_never_show_this",
                "whsec_never_show_this",
                "reg_secret_value_123",
                "aws_secret_never_show",
                "ghp_never_show_this",
            ):
                self.assertNotIn(secret_val, combined)

            data = json.loads(proc.stdout)
            self.assertEqual(data["profile"], "local")
            self.assertEqual(data["tenant"], "studio_a")
            self.assertEqual(data["log_level"], "info")
            self.assertEqual(data["secrets"]["ELI_BLUEBACK_TOKEN"], "[REDACTED]")
            self.assertEqual(data["secrets"]["ELI_STRIPE_KEY"], "[REDACTED]")
            self.assertEqual(data["secrets"]["AWS_SECRET_ACCESS_KEY"], "[REDACTED]")
            self.assertEqual(data["secrets"]["GITHUB_TOKEN"], "[REDACTED]")
            self.assertIsNone(data["secrets"]["AWS_ACCESS_KEY_ID"])

    def test_hosted_non_default_port_syncs_origin_and_root(self):
        """Regression test for stale module-level origin/root when hosted.py runs with --port."""
        import types
        from core.startup import _serve_hosted, create_eli_runtime

        with tempfile.TemporaryDirectory() as tmp:
            team_dir = Path(tmp) / "teams"
            fake_hosted = types.SimpleNamespace(
                app=object(),
                origin="http://127.0.0.1:8754",
                root=Path("/stale/path"),
            )

            class _FakeServer:
                effective_port = 9012

                def run(self):
                    return None

                def close(self):
                    return None

            fake_waitress_server = types.SimpleNamespace(
                create_server=lambda app, host, port, max_request_body_size: _FakeServer()
            )
            fake_waitress = types.SimpleNamespace(server=fake_waitress_server)

            env = {"ELI_TEAM_HOME": str(team_dir)}
            with mock.patch.dict(os.environ, env, clear=False):
                os.environ.pop("ELI_TEAM_ORIGIN", None)
                with mock.patch("importlib.util.find_spec", return_value=object()):
                    runtime = create_eli_runtime("hosted", port=9012)
                with mock.patch.dict(
                    sys.modules,
                    {
                        "waitress": fake_waitress,
                        "waitress.server": fake_waitress_server,
                    },
                ):
                    rc = _serve_hosted(runtime, hosted_module=fake_hosted)

            self.assertEqual(rc, 0)
            self.assertEqual(fake_hosted.origin, "http://127.0.0.1:9012")
            self.assertEqual(fake_hosted.root, team_dir)


if __name__ == "__main__":
    unittest.main()
