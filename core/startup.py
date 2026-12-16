"""Unified entry point, runtime factory, validation, and lifecycle management for ELI."""

from __future__ import annotations

import argparse
from collections import OrderedDict
from concurrent.futures import Future, ThreadPoolExecutor, wait as wait_futures
from dataclasses import dataclass, field
from http.server import ThreadingHTTPServer
import importlib.util
import ipaddress
import json
import logging
import os
from pathlib import Path
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any, Callable
from urllib.parse import urlsplit
import uuid
import webbrowser

from core.adapters import AdapterRegistry, default_registry
from core.log import current_level as current_log_level, log_event
from eli_saas_core import ident, workspace_root as _desktop_workspace_root

LOGGER = logging.getLogger("eli.runtime")
EVENTS = ("project_saved", "job_completed", "job_failed")
MAX_JOB_HISTORY = 100
DEFAULT_WORKERS = 2

SECRET_ENV_KEYS = (
    "ELI_STRIPE_KEY",
    "ELI_STRIPE_WEBHOOK",
    "ELI_REGISTRATION",
    "ELI_BLUEBACK_TOKEN",
    "AWS_ACCESS_KEY_ID",
    "AWS_SECRET_ACCESS_KEY",
    "AWS_SESSION_TOKEN",
    "GITHUB_TOKEN",
    "GH_TOKEN",
)

NON_SECRET_ENV_KEYS = (
    "ELI_HOME",
    "ELI_TENANT",
    "ELI_TEAM_HOME",
    "ELI_TEAM_ORIGIN",
    "ELI_AWS",
    "ELI_BUCKET",
    "ELI_TABLE",
    "ELI_FUNCTION",
    "ELI_ROLE",
    "ELI_MODEL",
    "ELI_OLLAMA_HOST",
    "ELI_BLUEBACK_URL",
    "ELI_STRIPE_PRICE",
    "ELI_LOG",
    "AWS_DEFAULT_REGION",
    "AWS_REGION",
)

VERSION = "0.2"
MODES = ("local", "hosted", "waveshare", "studio")
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORTS = {
    "local": 8753,
    "waveshare": 8753,
    "studio": 8753,
    "hosted": 8754,
}
REPO_ROOT = Path(__file__).resolve().parent.parent


class StartupError(Exception):
    """Raised when startup configuration or prerequisites are invalid."""


@dataclass
class RuntimeConfig:
    profile: str
    host: str
    port: int
    allow_non_loopback: bool
    no_browser: bool
    origin: str
    chromium_path: str | None = None
    blueback_dir: Path | None = None
    warnings: list[str] = field(default_factory=list)


@dataclass
class EliRuntime:
    """Shared runtime container returned by create_eli_runtime()."""

    profile: str
    config: RuntimeConfig
    workspace_root: Path
    tenant: str | None
    adapters: AdapterRegistry
    max_workers: int = DEFAULT_WORKERS
    max_job_history: int = MAX_JOB_HISTORY
    _lock: threading.Lock = field(default_factory=threading.Lock, init=False, repr=False)
    _executor: ThreadPoolExecutor | None = field(default=None, init=False, repr=False)
    _jobs: OrderedDict[str, dict[str, Any]] = field(
        default_factory=OrderedDict, init=False, repr=False
    )
    _futures: dict[str, Future] = field(default_factory=dict, init=False, repr=False)
    _subscribers: dict[str, list[Callable[[dict[str, Any]], Any]]] = field(
        default_factory=lambda: {name: [] for name in EVENTS}, init=False, repr=False
    )
    _closed: bool = field(default=False, init=False, repr=False)

    def capabilities(self) -> dict:
        return self.adapters.capabilities()

    def subscribe(
        self, event: str, callback: Callable[[dict[str, Any]], Any]
    ) -> Callable[[], None]:
        """Register a listener for project_saved, job_completed, or job_failed."""
        if event not in EVENTS:
            raise ValueError(f"Unknown event {event!r}; expected one of {', '.join(EVENTS)}")
        with self._lock:
            self._subscribers[event].append(callback)

        def _unsubscribe() -> None:
            with self._lock:
                listeners = self._subscribers[event]
                if callback in listeners:
                    listeners.remove(callback)

        return _unsubscribe

    def emit(self, event: str, payload: dict[str, Any] | None = None) -> None:
        """Emit an event to subscribers; subscriber errors are logged, never raised."""
        if event not in EVENTS:
            raise ValueError(f"Unknown event {event!r}; expected one of {', '.join(EVENTS)}")
        with self._lock:
            listeners = list(self._subscribers[event])
        data = dict(payload) if payload is not None else {}
        for cb in listeners:
            try:
                cb(data)
            except Exception as exc:
                LOGGER.warning("Subscriber error on event %s: %s", event, exc)

    def _prune_jobs_locked(self) -> None:
        if len(self._jobs) <= self.max_job_history:
            return
        for jid in list(self._jobs.keys()):
            if len(self._jobs) <= self.max_job_history:
                break
            if self._jobs[jid]["status"] in ("ok", "error"):
                self._jobs.pop(jid, None)
                self._futures.pop(jid, None)

    def submit(
        self,
        job_name: str,
        fn: Callable[..., Any],
        *args: Any,
        **kwargs: Any,
    ) -> str:
        """Submit optional background work off the request thread and return a job id."""
        job_id = uuid.uuid4().hex[:16]
        now = time.time()
        record: dict[str, Any] = {
            "id": job_id,
            "name": str(job_name)[:80],
            "status": "queued",
            "queued_at": now,
            "started_at": None,
            "finished_at": None,
            "error": None,
        }
        with self._lock:
            if self._closed:
                raise RuntimeError("Runtime is closed; not accepting new jobs.")
            if self._executor is None:
                self._executor = ThreadPoolExecutor(
                    max_workers=self.max_workers,
                    thread_name_prefix="eli-worker",
                )
            self._jobs[job_id] = record
            self._prune_jobs_locked()
            executor = self._executor

        def _runner() -> None:
            with self._lock:
                self._jobs[job_id]["status"] = "running"
                self._jobs[job_id]["started_at"] = time.time()
            try:
                fn(*args, **kwargs)
            except Exception as exc:
                err_text = (str(exc) or exc.__class__.__name__)[:300]
                finished_at = time.time()
                with self._lock:
                    self._jobs[job_id]["status"] = "error"
                    self._jobs[job_id]["finished_at"] = finished_at
                    self._jobs[job_id]["error"] = err_text
                    started_at = self._jobs[job_id]["started_at"] or finished_at
                    snapshot = dict(self._jobs[job_id])
                    self._futures.pop(job_id, None)
                log_event(
                    "job_failed",
                    level="error",
                    tenant=self.tenant,
                    op_id=job_id,
                    duration_ms=(finished_at - started_at) * 1000.0,
                    error=err_text,
                    job_name=snapshot["name"],
                )
                self.emit("job_failed", snapshot)
            else:
                finished_at = time.time()
                with self._lock:
                    self._jobs[job_id]["status"] = "ok"
                    self._jobs[job_id]["finished_at"] = finished_at
                    started_at = self._jobs[job_id]["started_at"] or finished_at
                    snapshot = dict(self._jobs[job_id])
                    self._futures.pop(job_id, None)
                log_event(
                    "job_completed",
                    level="info",
                    tenant=self.tenant,
                    op_id=job_id,
                    duration_ms=(finished_at - started_at) * 1000.0,
                    job_name=snapshot["name"],
                )
                self.emit("job_completed", snapshot)

        future = executor.submit(_runner)
        with self._lock:
            if job_id in self._jobs and self._jobs[job_id]["status"] in ("queued", "running"):
                self._futures[job_id] = future
        return job_id

    def job_status(self, job_id: str | None = None) -> dict[str, Any] | None:
        """Return a single job snapshot or the bounded job table (newest first)."""
        with self._lock:
            if job_id is not None:
                rec = self._jobs.get(job_id)
                return dict(rec) if rec is not None else None
            return {
                "jobs": [dict(rec) for rec in reversed(self._jobs.values())],
            }

    def close(self, *, timeout: float = 5.0) -> None:
        """Stop accepting new jobs, wait briefly for running ones, and stop workers."""
        with self._lock:
            self._closed = True
            executor = self._executor
            self._executor = None
            pending = list(self._futures.values())
        if executor is None:
            return
        if pending:
            wait_futures(pending, timeout=timeout)
        executor.shutdown(wait=True, cancel_futures=True)

    def __enter__(self) -> EliRuntime:
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()


def is_loopback_host(host: str) -> bool:
    """Return True if host is localhost or a loopback IP address."""
    candidate = host.strip()
    if candidate.startswith("[") and candidate.endswith("]"):
        candidate = candidate[1:-1]
    if not candidate:
        return False
    if candidate.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(candidate).is_loopback
    except ValueError:
        return False


def format_url_host(host: str) -> str:
    """Format host for URLs and Host headers, bracketing IPv6 literals."""
    stripped = host.strip()
    if stripped.startswith("[") and stripped.endswith("]"):
        return stripped
    if ":" in stripped:
        return f"[{stripped}]"
    return stripped


def validate_origin(origin_url: str) -> str | None:
    """Return an error string if origin_url is invalid, else None."""
    if not origin_url or origin_url.endswith("/"):
        return "ELI_TEAM_ORIGIN must be an http(s) origin without a trailing slash"
    parsed = urlsplit(origin_url)
    if parsed.scheme not in ("http", "https"):
        return "ELI_TEAM_ORIGIN must use http:// or https://"
    if not parsed.netloc or not parsed.hostname:
        return "ELI_TEAM_ORIGIN must include a valid host"
    if parsed.path or parsed.query or parsed.fragment:
        return "ELI_TEAM_ORIGIN must not include a path, query, or fragment"
    if parsed.scheme == "http" and not is_loopback_host(parsed.hostname):
        return "ELI_TEAM_ORIGIN must use https:// for non-loopback origins"
    return None


def find_chromium() -> tuple[str | None, str | None]:
    """Locate a Chromium executable, respecting CHROME and CHROMIUM env vars.

    Returns (executable_path_or_none, warning_or_none).
    """
    for env_key in ("CHROME", "CHROMIUM"):
        configured = os.environ.get(env_key)
        if configured:
            candidate = Path(configured)
            if candidate.is_file() and os.access(candidate, os.X_OK):
                return str(candidate), None
            resolved = shutil.which(configured)
            if resolved:
                return resolved, None
            return None, (
                f"{env_key}={configured!r} was not found or is not executable; "
                "kiosk browser will not be launched automatically."
            )
    for name in ("chromium", "chromium-browser", "google-chrome", "google-chrome-stable"):
        resolved = shutil.which(name)
        if resolved:
            return resolved, None
    return None, (
        "Chromium executable not found on PATH. Set CHROME or CHROMIUM, "
        "or open the URL manually with: chromium --kiosk <url>"
    )


def _check_dir_writable(path: Path) -> str | None:
    """Verify path (or its nearest existing ancestor) is a writable directory."""
    target = path.expanduser()
    if target.exists():
        if not target.is_dir():
            return f"Data path is not a directory: {target}"
        if not os.access(target, os.W_OK):
            return f"Data directory is not writable: {target}"
        return None
    ancestor = target
    while not ancestor.exists():
        parent = ancestor.parent
        if parent == ancestor:
            return f"Cannot resolve parent directory for: {target}"
        ancestor = parent
    if not ancestor.is_dir() or not os.access(ancestor, os.W_OK):
        return f"Parent directory is not writable for {target}: {ancestor}"
    return None


def _check_port_bindable(host: str, port: int) -> str | None:
    """Test whether (host, port) can be bound right now."""
    bind_host = host[1:-1] if host.startswith("[") and host.endswith("]") else host
    family = socket.AF_INET6 if ":" in bind_host else socket.AF_INET
    try:
        with socket.socket(family, socket.SOCK_STREAM) as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind((bind_host, port))
    except OSError as exc:
        return f"Cannot bind {host}:{port}: {exc}"
    return None


def build_parser(default_mode: str = "local") -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="main.py",
        description="ELI V53 Workstation unified entry point.",
    )
    parser.add_argument(
        "--mode",
        choices=MODES,
        default=default_mode,
        help=f"Run mode (default: {default_mode}).",
    )
    parser.add_argument(
        "--host",
        default=DEFAULT_HOST,
        help=f"Bind address (default: {DEFAULT_HOST}; loopback only unless --allow-non-loopback).",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=None,
        help="TCP port (default: 8753 for local/waveshare/studio, 8754 for hosted).",
    )
    parser.add_argument(
        "--allow-non-loopback",
        action="store_true",
        help="Explicitly allow binding a non-loopback address.",
    )
    parser.add_argument(
        "--no-browser",
        action="store_true",
        help="Do not open a browser automatically.",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Validate configuration and exit 0 (ok) or 1 (error) without starting.",
    )
    parser.add_argument(
        "--print-config",
        action="store_true",
        help="Print resolved configuration as JSON with secrets redacted and exit.",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"ELI {VERSION}",
    )
    return parser


def create_eli_runtime(
    profile: str = "local",
    *,
    host: str = DEFAULT_HOST,
    port: int | None = None,
    allow_non_loopback: bool = False,
    no_browser: bool = False,
    create_dirs: bool = True,
    check_port: bool = False,
    adapters: AdapterRegistry | None = None,
) -> EliRuntime:
    """Shared runtime factory and validator used by all ELI profiles."""
    if profile not in MODES:
        raise StartupError(
            f"Unknown profile {profile!r}; expected one of {', '.join(MODES)}."
        )

    clean_host = (host or "").strip()
    resolved_port = DEFAULT_PORTS[profile] if port is None else port
    errors: list[str] = []
    warnings: list[str] = []

    if not clean_host:
        errors.append("Host must not be empty.")
    elif not is_loopback_host(clean_host):
        if not allow_non_loopback:
            errors.append(
                f"Refusing to bind non-loopback host {clean_host!r} without --allow-non-loopback."
            )
        elif profile != "hosted":
            warnings.append(
                f"Binding desktop profile {profile!r} to non-loopback host {clean_host!r} "
                "exposes unauthenticated project read/write and render endpoints on the network."
            )

    if not isinstance(resolved_port, int) or isinstance(resolved_port, bool) or not (0 <= resolved_port <= 65535):
        errors.append(f"Port must be between 0 and 65535 (got {resolved_port!r}).")

    data_dir: Path | None = None
    tenant: str | None = None
    chromium_path: str | None = None
    blueback_dir: Path | None = None
    url_host = format_url_host(clean_host) if clean_host else DEFAULT_HOST

    if profile == "hosted":
        team_home_env = os.environ.get("ELI_TEAM_HOME")
        if team_home_env == "":
            errors.append("ELI_TEAM_HOME cannot be empty.")
        else:
            data_dir = Path(team_home_env) if team_home_env else Path.home() / "ELITeams"
            eli_home_env = os.environ.get("ELI_HOME")
            if eli_home_env:
                try:
                    if (
                        Path(eli_home_env).expanduser().resolve()
                        == data_dir.expanduser().resolve()
                    ):
                        errors.append("ELI_TEAM_HOME must be separate from ELI_HOME.")
                except OSError:
                    pass

        origin_env = os.environ.get("ELI_TEAM_ORIGIN")
        if origin_env is not None:
            origin = origin_env
        else:
            origin = f"http://{url_host}:{resolved_port}"
            if clean_host and not is_loopback_host(clean_host):
                errors.append(
                    "Set ELI_TEAM_ORIGIN to an https:// origin when binding hosted mode "
                    "to a non-loopback host."
                )

        origin_err = validate_origin(origin)
        if origin_err:
            errors.append(origin_err)

        if os.environ.get("ELI_STRIPE_PRICE"):
            if not os.environ.get("ELI_STRIPE_KEY"):
                errors.append(
                    "ELI_STRIPE_KEY is required when ELI_STRIPE_PRICE is set."
                )
            if not os.environ.get("ELI_STRIPE_WEBHOOK"):
                errors.append(
                    "ELI_STRIPE_WEBHOOK is required when ELI_STRIPE_PRICE is set."
                )

        missing_hosted = [
            pkg
            for pkg in ("flask", "waitress")
            if importlib.util.find_spec(pkg) is None
        ]
        if missing_hosted:
            errors.append(
                "Hosted mode requires Flask and waitress "
                f"(missing: {', '.join(missing_hosted)}). "
                "Install with: python3 -m pip install --require-hashes --no-deps "
                "-r requirements-hosted.lock.txt"
            )
    else:
        if os.environ.get("ELI_HOME") == "":
            errors.append("ELI_HOME cannot be empty.")
        else:
            try:
                tenant = ident(os.getenv("ELI_TENANT", "local"))
                data_dir = _desktop_workspace_root()
            except ValueError as exc:
                errors.append(f"Invalid ELI_TENANT: {exc}")

        origin = f"http://{url_host}:{resolved_port}"

        if profile == "studio":
            blueback_dir = REPO_ROOT.parent / "Blueback"
            if not (blueback_dir / "src" / "server.mjs").is_file():
                errors.append("Install the optional Blueback companion first.")
            if shutil.which("node") is None:
                errors.append("Node.js is required on PATH for studio mode.")

        if profile == "waveshare":
            chromium_path, warn = find_chromium()
            if warn:
                warnings.append(warn)

    if not errors and data_dir is not None:
        if create_dirs:
            try:
                data_dir.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                errors.append(f"Cannot create data directory {data_dir}: {exc}")
        else:
            dir_err = _check_dir_writable(data_dir)
            if dir_err:
                errors.append(dir_err)

    if check_port and not errors and resolved_port > 0:
        bind_err = _check_port_bindable(clean_host, resolved_port)
        if bind_err:
            errors.append(bind_err)

    if errors:
        raise StartupError("\n".join(errors))

    assert data_dir is not None
    config = RuntimeConfig(
        profile=profile,
        host=clean_host,
        port=resolved_port,
        allow_non_loopback=bool(allow_non_loopback),
        no_browser=bool(no_browser),
        origin=origin,
        chromium_path=chromium_path,
        blueback_dir=blueback_dir,
        warnings=warnings,
    )
    return EliRuntime(
        profile=profile,
        config=config,
        workspace_root=data_dir,
        tenant=tenant,
        adapters=adapters if adapters is not None else default_registry(),
    )


def resolve_config_dict(
    runtime: EliRuntime,
    *,
    actual_port: int | None = None,
) -> dict[str, Any]:
    """Return resolved runtime configuration as JSON-safe data with all secrets redacted."""
    cfg = runtime.config
    port = cfg.port if actual_port is None else actual_port
    env_resolved: dict[str, str | None] = {
        key: os.environ.get(key) for key in NON_SECRET_ENV_KEYS
    }
    secrets_redacted: dict[str, str | None] = {
        key: ("[REDACTED]" if os.environ.get(key) else None)
        for key in SECRET_ENV_KEYS
    }
    return {
        "version": VERSION,
        "profile": runtime.profile,
        "host": cfg.host,
        "port": port,
        "loopback": is_loopback_host(cfg.host),
        "allow_non_loopback": cfg.allow_non_loopback,
        "no_browser": cfg.no_browser,
        "origin": cfg.origin,
        "data_dir": str(runtime.workspace_root),
        "tenant": runtime.tenant,
        "log_level": current_log_level(),
        "env": env_resolved,
        "secrets": secrets_redacted,
        "capabilities": runtime.capabilities(),
        "warnings": list(cfg.warnings),
    }


def format_config_summary(
    runtime: EliRuntime,
    *,
    actual_port: int | None = None,
    include_capabilities: bool = False,
) -> str:
    """Format effective configuration without exposing any secret values."""
    cfg = runtime.config
    port = cfg.port if actual_port is None else actual_port
    lines = [
        f"ELI {VERSION} mode={runtime.profile}",
        f"  bind: {format_url_host(cfg.host)}:{port} (loopback={is_loopback_host(cfg.host)})",
        f"  origin: {cfg.origin}",
        f"  data_dir: {runtime.workspace_root}",
    ]
    if runtime.profile == "hosted":
        lines.append(
            f"  registration_configured: {'yes' if os.environ.get('ELI_REGISTRATION') else 'no'}"
        )
        lines.append(
            f"  stripe_configured: {'yes' if os.environ.get('ELI_STRIPE_PRICE') else 'no'}"
        )
    else:
        lines.append(f"  tenant: {runtime.tenant}")
        lines.append(
            f"  aws_enabled: {'yes' if os.environ.get('ELI_AWS') == '1' else 'no'}"
        )
        lines.append(
            f"  ollama_model: {os.environ.get('ELI_MODEL', 'llama3.2 (default, opt-in)')}"
        )
        lines.append(
            f"  blueback_token_configured: {'yes' if os.environ.get('ELI_BLUEBACK_TOKEN') else 'no'}"
        )
        if runtime.profile == "waveshare":
            lines.append(f"  kiosk_browser: {cfg.chromium_path or 'not found'}")
        if runtime.profile == "studio":
            lines.append(f"  blueback_dir: {cfg.blueback_dir}")

    if include_capabilities:
        caps = runtime.capabilities()
        lines.append(f"  tier0: available ({', '.join(caps['tier0']['features'])})")
        lines.append("  adapters:")
        for name, info in caps["adapters"].items():
            state = "available" if info["available"] else f"unavailable ({info['reason']})"
            lines.append(f"    - {name} [tier {info['tier']}]: {state}")
    return "\n".join(lines)


def _install_signal_handlers(stop_event: threading.Event):
    """Install SIGINT/SIGTERM handlers if on main thread; return a restore callable."""
    if threading.current_thread() is not threading.main_thread():
        return lambda: None

    previous = {}

    def _handle(_signum, _frame):
        stop_event.set()

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            previous[sig] = signal.getsignal(sig)
            signal.signal(sig, _handle)
        except (ValueError, OSError):
            pass

    def _restore():
        for sig, prev in previous.items():
            try:
                signal.signal(sig, prev)
            except (ValueError, OSError):
                pass

    return _restore


def _terminate_process(proc: subprocess.Popen | None) -> None:
    if proc is None or proc.poll() is not None:
        return
    proc.terminate()
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=5)


def _serve_desktop(runtime: EliRuntime, main_module=None) -> int:
    if main_module is None:
        import main as main_module

    cfg = runtime.config
    bind_host = (
        cfg.host[1:-1]
        if cfg.host.startswith("[") and cfg.host.endswith("]")
        else cfg.host
    )
    main_module.ROOT = runtime.workspace_root
    main_module.RUNTIME = runtime
    server = ThreadingHTTPServer((bind_host, cfg.port), main_module.Station)
    actual_port = server.server_address[1]
    effective_host = f"{format_url_host(cfg.host)}:{actual_port}"
    main_module.HOST = effective_host
    url = f"http://{effective_host}"

    print(url, runtime.workspace_root, flush=True)
    print(
        format_config_summary(runtime, actual_port=actual_port),
        file=sys.stderr,
        flush=True,
    )
    for warning in cfg.warnings:
        print(f"WARNING: {warning}", file=sys.stderr, flush=True)

    kiosk_proc: subprocess.Popen | None = None
    if runtime.profile == "waveshare":
        if not cfg.no_browser:
            if cfg.chromium_path:
                kiosk_proc = subprocess.Popen(
                    [
                        cfg.chromium_path,
                        "--kiosk",
                        "--noerrdialogs",
                        "--disable-infobars",
                        "--window-size=1024,600",
                        url + "/",
                    ]
                )
            else:
                print(
                    f"Kiosk browser not launched. Open {url}/ manually in Chromium kiosk mode.",
                    file=sys.stderr,
                    flush=True,
                )
    elif not cfg.no_browser:
        webbrowser.open(url)

    stop_event = threading.Event()
    restore_signals = _install_signal_handlers(stop_event)
    worker = threading.Thread(
        target=server.serve_forever, kwargs={"poll_interval": 0.2}, daemon=True
    )
    worker.start()
    try:
        while worker.is_alive() and not stop_event.is_set():
            stop_event.wait(timeout=0.2)
    except KeyboardInterrupt:
        stop_event.set()
    finally:
        restore_signals()
        server.shutdown()
        server.server_close()
        worker.join(timeout=5)
        _terminate_process(kiosk_proc)
        runtime.close()
    return 0


def _serve_studio(runtime: EliRuntime, main_module=None) -> int:
    assert runtime.config.blueback_dir is not None
    with tempfile.TemporaryDirectory() as tmp:
        env = dict(
            os.environ,
            BLUEBACK_DEMO="1",
            HOST="127.0.0.1",
            PORT="8787",
            DATA_DIR=tmp,
        )
        for key in (
            "SHOW_CONFIG",
            "DEVICES_CONFIG",
            "TLS_CERT",
            "TLS_KEY",
            "ELI_BLUEBACK_TOKEN",
        ):
            env.pop(key, None)
        proc = subprocess.Popen(
            ["node", "src/server.mjs"], cwd=runtime.config.blueback_dir, env=env
        )
        try:
            time.sleep(0.6)
            if proc.poll() is not None:
                raise StartupError(
                    "Blueback failed to start. Check Node and port 8787."
                )
            return _serve_desktop(runtime, main_module=main_module)
        finally:
            _terminate_process(proc)


def _serve_hosted(runtime: EliRuntime, hosted_module=None) -> int:
    cfg = runtime.config
    os.environ["ELI_TEAM_HOME"] = str(runtime.workspace_root)
    os.environ.setdefault("ELI_TEAM_ORIGIN", cfg.origin)

    if hosted_module is None:
        import hosted as hosted_module
    from waitress.server import create_server

    hosted_module.root = runtime.workspace_root
    hosted_module.origin = cfg.origin

    bind_host = (
        cfg.host[1:-1]
        if cfg.host.startswith("[") and cfg.host.endswith("]")
        else cfg.host
    )
    server = create_server(
        hosted_module.app,
        host=bind_host,
        port=cfg.port,
        max_request_body_size=85 * 1024**2,
    )
    actual_port = getattr(server, "effective_port", cfg.port)
    url = f"http://{format_url_host(cfg.host)}:{actual_port}"
    if not os.environ.get("ELI_TEAM_ORIGIN") or (cfg.port == 0 and cfg.origin == f"http://{format_url_host(cfg.host)}:0"):
        hosted_module.origin = url
    print(url, runtime.workspace_root, flush=True)
    print(
        format_config_summary(runtime, actual_port=actual_port),
        file=sys.stderr,
        flush=True,
    )

    stop_event = threading.Event()
    restore_signals = _install_signal_handlers(stop_event)
    worker = threading.Thread(target=server.run, daemon=True)
    worker.start()
    try:
        while worker.is_alive() and not stop_event.is_set():
            stop_event.wait(timeout=0.2)
    except KeyboardInterrupt:
        stop_event.set()
    finally:
        restore_signals()
        server.close()
        worker.join(timeout=5)
        runtime.close()
    return 0


def run(
    argv: list[str] | None = None,
    *,
    default_mode: str = "local",
    main_module=None,
    hosted_module=None,
) -> int:
    parser = build_parser(default_mode=default_mode)
    args = parser.parse_args(argv)
    inspect_only = args.check or args.print_config
    try:
        runtime = create_eli_runtime(
            profile=args.mode,
            host=args.host,
            port=args.port,
            allow_non_loopback=args.allow_non_loopback,
            no_browser=args.no_browser,
            create_dirs=not inspect_only,
            check_port=args.check,
        )
    except StartupError as exc:
        print(f"Configuration error:\n{exc}", file=sys.stderr, flush=True)
        return 1

    if args.print_config:
        print(
            json.dumps(resolve_config_dict(runtime), indent=2, sort_keys=True),
            flush=True,
        )
        return 0

    if args.check:
        print(format_config_summary(runtime, include_capabilities=True), flush=True)
        for warning in runtime.config.warnings:
            print(f"WARNING: {warning}", file=sys.stderr, flush=True)
        print("Configuration OK", flush=True)
        return 0

    try:
        if runtime.profile == "hosted":
            return _serve_hosted(runtime, hosted_module=hosted_module)
        if runtime.profile == "studio":
            return _serve_studio(runtime, main_module=main_module)
        return _serve_desktop(runtime, main_module=main_module)
    except StartupError as exc:
        print(f"Startup error: {exc}", file=sys.stderr, flush=True)
        return 1
