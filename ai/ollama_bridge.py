"""Bounded, opt-in chop advice. No samples or project data are sent."""

import http.client
import ipaddress
import json
import os
import threading
from urllib.parse import urlsplit
from core.axiom0_kernel import proposal

DEFAULTS = {"threshold": 15, "gap": 80, "fallback": True}
SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["threshold", "gap"],
    "properties": {
        "threshold": {"type": "integer", "minimum": 5, "maximum": 85},
        "gap": {"type": "integer", "minimum": 40, "maximum": 600},
    },
}
MAX_BYTES = 65536
CONNECT_TIMEOUT = 0.5
READ_TIMEOUT = 3
DEADLINE = 4
_slot = threading.BoundedSemaphore()


def _connection():
    url = urlsplit(os.getenv("ELI_OLLAMA_HOST", "http://127.0.0.1:11434"))
    if (url.scheme not in ("http", "https") or not url.hostname or url.username is not None
            or url.query or url.fragment or url.path not in ("", "/") or url.port == 0):
        raise ValueError("Invalid Ollama origin")
    host = url.hostname
    if os.getenv("ELI_OLLAMA_ALLOW_REMOTE") != "1":
        if host == "localhost":
            host = "127.0.0.1"
        address = ipaddress.ip_address(host)
        if not address.is_loopback or "%" in host:
            raise ValueError("Ollama must be local")
        host = str(address)
    # Direct connections only: ignore proxy environment and never follow redirects.
    cls = http.client.HTTPSConnection if url.scheme == "https" else http.client.HTTPConnection
    return cls(host, url.port or 11434, timeout=CONNECT_TIMEOUT)


def configured():
    """Cheap adapter probe; does not connect or claim a model is running."""
    try:
        _connection().close()
        return True
    except (ValueError, http.client.InvalidURL):
        return False


def _unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("Duplicate key")
    return obj


def _invalid(value):
    raise ValueError("Nonfinite number")


def _parse(data):
    return json.loads(data, object_pairs_hook=_unique, parse_constant=_invalid)


def _generate():
    payload = {
        "model": os.getenv("ELI_MODEL", "llama3.2"),
        "format": SCHEMA,
        "options": {"temperature": 0},
        "stream": False,
        "prompt": "Propose RMS threshold percent and minimum gap in milliseconds for a drum break. Return threshold and gap only.",
    }
    conn = _connection()
    try:
        conn.connect()
        conn.sock.settimeout(READ_TIMEOUT)
        conn.request("POST", "/api/generate", json.dumps(payload).encode(),
                     {"Content-Type": "application/json"})
        with conn.getresponse() as response:
            if response.status != 200:
                raise ValueError("Generation failed")
            data = response.read(MAX_BYTES + 1)
            if len(data) > MAX_BYTES:
                raise ValueError("Reply too large")
    finally:
        conn.close()
    reply = _parse(data)
    if "error" in reply or reply.get("done") is False:
        raise ValueError("Incomplete generation")
    values = _parse(reply["response"])
    if not isinstance(values, dict):
        raise ValueError("Expected an object")
    proposal(values)
    try:
        from pydantic import BaseModel, ConfigDict, Field
    except ImportError:
        return values
    if hasattr(BaseModel, "model_validate"):
        class ChopProposal(BaseModel):
            model_config = ConfigDict(strict=True, extra="forbid")
            threshold: int = Field(ge=5, le=85)
            gap: int = Field(ge=40, le=600)

        ChopProposal.model_validate(values)
    return values


def adapter_suggestion(adapter):
    """Even a substituted provider must satisfy the same local apply gate."""
    try:
        answer = dict(adapter.suggest())
        fallback = answer.pop("fallback", False)
        if fallback is not False:
            return DEFAULTS.copy()
        return dict(proposal(answer), fallback=False)
    except Exception:
        return DEFAULTS.copy()


def suggest():
    """At most one generation in flight, even for a slow trickle or DNS stall."""
    if not _slot.acquire(blocking=False):
        return DEFAULTS.copy()
    results = []

    def generate():
        try:
            results.append(dict(_generate(), fallback=False))
        except Exception:
            pass  # Never expose model output, prompts or transport details.
        finally:
            _slot.release()

    try:
        worker = threading.Thread(target=generate, daemon=True)
        worker.start()
    except Exception:
        _slot.release()
        return DEFAULTS.copy()
    worker.join(DEADLINE)
    return results[0] if results else DEFAULTS.copy()
