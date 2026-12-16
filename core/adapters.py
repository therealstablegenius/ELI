"""Capability tiers and optional adapter registry for ELI (stdlib only).

Tier 0 (beats, pads, chop, vocals, timeline, hard-drive save) is always available
with zero external dependencies. Tier 1 adapters describe and guard optional
integrations without adding a second ledger, validator, or project model.
"""

from __future__ import annotations

from dataclasses import dataclass
import importlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
from typing import Any, Callable, Protocol, runtime_checkable

REPO_ROOT = Path(__file__).resolve().parent.parent

TIER0_FEATURES = (
    "beats",
    "pads",
    "chop",
    "vocals",
    "timeline",
    "local_save",
)


class AdapterUnavailableError(ValueError):
    """Raised when an optional adapter is disabled, missing, or fails."""

    def __init__(self, adapter: str, reason: str):
        self.adapter = adapter
        self.reason = reason
        super().__init__(f"not available: {reason}")


@dataclass(frozen=True)
class AdapterSpec:
    name: str
    tier: int
    enabled_by: str
    module: str
    probe: Callable[[], tuple[bool, str | None]]

    def available(self) -> bool:
        ok, _ = self.probe()
        return ok

    def status(self) -> dict[str, Any]:
        ok, reason = self.probe()
        return {
            "name": self.name,
            "tier": self.tier,
            "enabled_by": self.enabled_by,
            "module": self.module,
            "available": ok,
            "reason": None if ok else (reason or "unavailable"),
        }


def _probe_github() -> tuple[bool, str | None]:
    sources_path = REPO_ROOT / "eli_sources.json"
    if not sources_path.is_file():
        return False, "eli_sources.json is missing"
    try:
        data = json.loads(sources_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return False, f"eli_sources.json could not be parsed ({exc})"
    roots = data.get("roots") if isinstance(data, dict) else None
    if not isinstance(roots, dict) or not roots:
        return False, "no roots configured in eli_sources.json"
    if shutil.which("git") is None:
        return False, "git is not installed on PATH"
    if shutil.which("ffprobe") is None:
        return False, "ffprobe is not installed on PATH"
    return True, None


def _probe_ollama() -> tuple[bool, str | None]:
    try:
        mod = importlib.import_module("ai.ollama_bridge")
    except Exception as exc:
        return False, f"ai.ollama_bridge unavailable ({exc})"
    configured = getattr(mod, "configured", None)
    if callable(configured):
        try:
            ok = bool(configured())
        except Exception:
            return False, "invalid Ollama configuration"
        if not ok:
            return False, "invalid Ollama configuration"
    return True, None


def _probe_aws() -> tuple[bool, str | None]:
    if os.environ.get("ELI_AWS") != "1":
        return False, "ELI_AWS is not set to 1"
    tenant = os.environ.get("ELI_TENANT", "local")
    if tenant == "local":
        return False, "ELI_TENANT is 'local' (set a named ELI_TENANT for cloud sync)"
    if not os.environ.get("ELI_BUCKET"):
        return False, "ELI_BUCKET is not set"
    if importlib.util.find_spec("boto3") is None:
        return False, "boto3 is not installed"
    return True, None


def _probe_blueback() -> tuple[bool, str | None]:
    if os.environ.get("ELI_BLUEBACK_TOKEN"):
        return True, None
    return False, "ELI_BLUEBACK_TOKEN is not set (headend not configured)"


def _probe_video_render() -> tuple[bool, str | None]:
    missing = [tool for tool in ("ffmpeg", "ffprobe") if shutil.which(tool) is None]
    if missing:
        return (
            False,
            f"{', '.join(missing)} not found on PATH (required for video proxy and MP4 rendering)",
        )
    return True, None


@runtime_checkable
class AwsSyncAdapter(Protocol):
    """Narrow interface for cloud outbox queueing and processing."""

    def enqueue(self, project: str, service: str = "s3", **extra: Any) -> Any: ...

    def process(self, client: Any = None) -> tuple[str, int]: ...


@runtime_checkable
class GithubImportAdapter(Protocol):
    """Narrow interface for allowlisted local/Git media import."""

    def ingest(
        self,
        project: str,
        alias: str,
        relative: str,
        commit: str | None = None,
    ) -> Path: ...


@runtime_checkable
class OllamaAdapter(Protocol):
    """Narrow interface for local Ollama chop proposals."""

    def suggest(self) -> dict[str, Any]: ...


class ModuleAwsSyncAdapter:
    """Lazy, guarded wrapper around ``eli_aws_sync``."""

    def __init__(self, registry: "AdapterRegistry"):
        self._registry = registry

    def enqueue(self, project: str, service: str = "s3", **extra: Any) -> Any:
        mod = importlib.import_module("eli_aws_sync")
        return mod.enqueue(project, service, **extra)

    def process(self, client: Any = None) -> tuple[str, int]:
        def _call() -> tuple[str, int]:
            mod = importlib.import_module("eli_aws_sync")
            return mod.process(client=client)

        return self._registry.guard("aws", _call)


class ModuleGithubImportAdapter:
    """Lazy, guarded wrapper around ``eli_github_bridge``."""

    def __init__(self, registry: "AdapterRegistry"):
        self._registry = registry

    def ingest(
        self,
        project: str,
        alias: str,
        relative: str,
        commit: str | None = None,
    ) -> Path:
        def _call() -> Path:
            mod = importlib.import_module("eli_github_bridge")
            return Path(mod.ingest(project, alias, relative, commit=commit))

        return self._registry.guard("github", _call)


class ModuleOllamaAdapter:
    """Lazy, guarded wrapper around ``ai.ollama_bridge``."""

    def __init__(self, registry: "AdapterRegistry"):
        self._registry = registry

    def suggest(self) -> dict[str, Any]:
        def _call() -> dict[str, Any]:
            mod = importlib.import_module("ai.ollama_bridge")
            return dict(mod.suggest())

        return self._registry.guard("ollama", _call)


class FakeAwsSyncAdapter:
    """In-memory fake for AWS outbox tests (zero network, zero boto3)."""

    def __init__(self, *, fail_count: int = 0, summary: str | None = None):
        self.queued: list[dict[str, Any]] = []
        self.processed_calls: int = 0
        self.fail_count = fail_count
        self.summary = summary

    def enqueue(self, project: str, service: str = "s3", **extra: Any) -> dict[str, Any]:
        job = {"project": project, "service": service, **extra}
        self.queued.append(job)
        return job

    def process(self, client: Any = None) -> tuple[str, int]:
        self.processed_calls += 1
        sent = max(0, len(self.queued) - self.fail_count)
        text = self.summary or f"Fake outbox processed • {sent} sent • {self.fail_count} failed"
        return text, self.fail_count


class FakeGithubImportAdapter:
    """In-memory fake for GitHub/local media import tests (zero git/ffprobe)."""

    def __init__(self, base_dir: Path | None = None):
        self.base_dir = base_dir or Path("/tmp/eli-fake-imports")
        self.calls: list[dict[str, Any]] = []

    def ingest(
        self,
        project: str,
        alias: str,
        relative: str,
        commit: str | None = None,
    ) -> Path:
        self.calls.append(
            {
                "project": project,
                "alias": alias,
                "relative": relative,
                "commit": commit,
            }
        )
        return self.base_dir / project / "imports" / Path(relative).name


class FakeOllamaAdapter:
    """In-memory fake for Ollama proposal tests (zero HTTP/Ollama)."""

    def __init__(self, response: dict[str, Any] | None = None):
        self.response = response if response is not None else {"threshold": 25, "gap": 120}
        self.calls: int = 0

    def suggest(self) -> dict[str, Any]:
        self.calls += 1
        return dict(self.response)


class AdapterRegistry:
    """Registry of optional ELI adapters with cheap, network-free probes."""

    def __init__(
        self,
        adapters: tuple[AdapterSpec, ...] | list[AdapterSpec],
        *,
        aws: AwsSyncAdapter | None = None,
        github: GithubImportAdapter | None = None,
        ollama: OllamaAdapter | None = None,
    ):
        self._adapters: dict[str, AdapterSpec] = {a.name: a for a in adapters}
        self.aws: AwsSyncAdapter = aws if aws is not None else ModuleAwsSyncAdapter(self)
        self.github: GithubImportAdapter = (
            github if github is not None else ModuleGithubImportAdapter(self)
        )
        self.ollama: OllamaAdapter = (
            ollama if ollama is not None else ModuleOllamaAdapter(self)
        )

    def names(self) -> tuple[str, ...]:
        return tuple(self._adapters.keys())

    def get(self, name: str) -> AdapterSpec:
        if name not in self._adapters:
            raise KeyError(f"Unknown adapter: {name}")
        return self._adapters[name]

    def available(self, name: str) -> bool:
        return self.get(name).available()

    def status(self, name: str) -> dict[str, Any]:
        return self.get(name).status()

    def capabilities(self) -> dict[str, Any]:
        return {
            "tier0": {
                "available": True,
                "features": list(TIER0_FEATURES),
            },
            "adapters": {
                name: spec.status() for name, spec in self._adapters.items()
            },
        }

    def guard(self, name: str, fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        """Run an adapter callable, turning unavailable/broken adapters into a clean message."""
        spec = self.get(name)
        ok, reason = spec.probe()
        if not ok:
            raise AdapterUnavailableError(name, reason or "unavailable")
        try:
            return fn(*args, **kwargs)
        except AdapterUnavailableError:
            raise
        except ValueError:
            raise
        except Exception as exc:
            raise AdapterUnavailableError(name, str(exc) or exc.__class__.__name__) from None


def default_registry(
    *,
    aws: AwsSyncAdapter | None = None,
    github: GithubImportAdapter | None = None,
    ollama: OllamaAdapter | None = None,
) -> AdapterRegistry:
    """Build the default Tier 1 adapter registry describing existing ELI integrations."""
    return AdapterRegistry(
        (
            AdapterSpec(
                name="github",
                tier=1,
                enabled_by="eli_sources.json roots + git + ffprobe on PATH",
                module="eli_github_bridge",
                probe=_probe_github,
            ),
            AdapterSpec(
                name="ollama",
                tier=1,
                enabled_by="optional ELI_MODEL / ELI_OLLAMA_HOST (local Ollama, opt-in)",
                module="ai.ollama_bridge",
                probe=_probe_ollama,
            ),
            AdapterSpec(
                name="aws",
                tier=1,
                enabled_by="ELI_AWS=1 + named ELI_TENANT + ELI_BUCKET + boto3 installed",
                module="eli_aws_sync",
                probe=_probe_aws,
            ),
            AdapterSpec(
                name="blueback",
                tier=1,
                enabled_by="ELI_BLUEBACK_TOKEN (or sibling Blueback companion in studio mode)",
                module="blueback_link",
                probe=_probe_blueback,
            ),
            AdapterSpec(
                name="video_render",
                tier=1,
                enabled_by="ffmpeg and ffprobe on PATH",
                module="eli_video_timeline",
                probe=_probe_video_render,
            ),
        ),
        aws=aws,
        github=github,
        ollama=ollama,
    )


def guard_adapter(
    name: str,
    fn: Callable[..., Any],
    *args: Any,
    registry: AdapterRegistry | None = None,
    **kwargs: Any,
) -> Any:
    """Convenience helper for handlers to guard an optional adapter call."""
    reg = registry if registry is not None else default_registry()
    return reg.guard(name, fn, *args, **kwargs)
