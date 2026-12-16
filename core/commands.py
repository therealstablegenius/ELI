"""Typed, versioned command envelope for the project actions of main.py.

The page keeps its wire format (POST /save {name, state, auto, expected},
POST /load {name}, ...). envelope() turns that into

    {"v": 1, "type": ..., "project": ..., "base_revision": ..., "payload": {...}}

and execute() runs it with explicit preconditions, using the same code the
HTTP handler uses. A list of envelopes is a replayable session
(tests/test_replay.py).

Preconditions
  save      base_revision is an int equal to the ledger head; state passes
            core.axiom0_kernel.validate; enough free disk space
  autosave  same, but no ledger revision is created
  previous, forward, load
            a saved project exists (or can be rebuilt from the ledger)
  recover   an autosave exists
"""

import os, re, shutil
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType

from . import disk_store as store

VERSION = 1
PROJECT = re.compile("[A-Za-z0-9 _-]{1,60}")
TYPES = ("save", "autosave", "load", "previous", "forward", "recover")
WIRE = ("save", "load", "previous", "forward", "recover")


class CommandError(ValueError):
    """A refused command. code is short and stable for clients and logs."""

    def __init__(self, message, code="invalid"):
        super().__init__(message)
        self.code = code


def code(e):
    if isinstance(e, CommandError):
        return e.code
    text = str(e)
    if text.startswith("Stale revision") or text.startswith("Recall latest revision"):
        return "stale"
    if text.startswith("No saved") or text.startswith("No autosave"):
        return "not_found"
    if isinstance(e, OSError):
        return "io"
    if isinstance(e, (ValueError, KeyError, TypeError)):
        return "invalid"
    return "internal"


def project_name(name):
    if not isinstance(name, str) or not PROJECT.fullmatch(name) or not name.strip():
        raise CommandError("Invalid folder name")
    return name


@dataclass(frozen=True)
class Command:
    type: str
    project: str
    base_revision: "int | None" = None
    payload: "MappingProxyType" = field(default_factory=lambda: MappingProxyType({}))
    v: int = VERSION

    def __post_init__(self):
        if self.v != VERSION:
            raise CommandError("Unsupported command version")
        if self.type not in TYPES:
            raise CommandError("Unknown action")
        project_name(self.project)
        if self.type in ("save", "autosave"):
            if type(self.base_revision) is not int or self.base_revision < 0:
                raise CommandError("Missing base revision", "stale")
            if not isinstance(self.payload.get("state"), dict):
                raise CommandError("Missing project state")
        elif self.base_revision is not None:
            raise CommandError("base_revision applies to saves only")
        if not isinstance(self.payload, MappingProxyType):
            object.__setattr__(self, "payload", MappingProxyType(dict(self.payload)))

    def as_dict(self):
        return dict(
            v=self.v,
            type=self.type,
            project=self.project,
            base_revision=self.base_revision,
            payload=dict(self.payload),
        )


def parse(d):
    if not isinstance(d, dict) or set(d) != {"v", "type", "project", "base_revision", "payload"}:
        raise CommandError("Malformed command")
    if not isinstance(d["payload"], dict):
        raise CommandError("Malformed command")
    return Command(d["type"], d["project"], d["base_revision"], d["payload"], d["v"])


def envelope(action, body):
    """Build a Command from the page's existing request body."""
    if action not in WIRE or not isinstance(body, dict):
        raise CommandError("Unknown action")
    name = body.get("name")
    if action == "save":
        auto = bool(body.get("auto"))
        expected = body.get("expected")
        state = body.get("state")
        if not isinstance(state, dict):
            project_name(name)
            raise CommandError("Missing project state")
        return Command("autosave" if auto else "save", name, expected, {"state": state})
    return Command(action, name)


def min_free():
    try:
        return max(0, int(os.getenv("ELI_MIN_FREE_MB", "64"))) * 1024**2
    except ValueError:
        return 64 * 1024**2


def require_space(root, need):
    """Refuse a write early when the volume would drop below the margin."""
    root = Path(root)
    probe = root
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    try:
        free = shutil.disk_usage(probe).free
    except OSError:
        return
    if free < need + min_free():
        raise CommandError(
            f"Not enough disk space: {free // 1024**2} MiB free, "
            f"need {(need + min_free()) // 1024**2} MiB. Free space or set ELI_HOME to another drive.",
            "disk_full",
        )


_verified = {}


def verified(folder):
    """{"ok", "head"} from the ledger chain check, cached per head revision.
    None when there is no ledger history or the check cannot run."""
    import eli_saas_core as ledger
    from contextlib import closing

    try:
        with closing(ledger.db_for(folder)) as db:
            rev, head = ledger.latest(db, ledger.scope(folder))
    except Exception:
        return None
    if not rev:
        return None
    key = str(Path(folder).resolve())
    if _verified.get(key, (None,))[0] == (rev, head):
        return _verified[key][1]
    try:
        ledger.verify_chain(folder)
        result = {"ok": True, "head": head}
    except ValueError:
        result = {"ok": False, "head": head}
    except Exception:
        return None
    _verified[key] = ((rev, head), result)
    return result


def execute(root, cmd):
    """Run one command against ROOT. Returns (result, audit detail).

    Callers serialise commands per workspace (main.py holds its lock)."""
    import eli_saas_core as ledger

    folder = Path(root) / cmd.project
    if cmd.type in ("save", "autosave"):
        if ledger.revision(folder) != cmd.base_revision:
            raise CommandError(
                "Stale revision. Recall the latest save or use a new folder."
                if cmd.type == "save"
                else "Recall latest revision first",
                "stale",
            )
        state = cmd.payload["state"]
        require_space(root, sum(len(s) for s in state.get("samples", []) if isinstance(s, str)))
        if cmd.type == "autosave":
            detail = store.save(folder, state, True)
            rev = ledger.revision(folder)
        else:
            ref = []
            rev, detail = ledger.transition(
                folder,
                cmd.base_revision,
                "save",
                lambda: ref.append(store.prepare(folder, state)) or ref[0],
            )
            # After the commit: a crash here is rolled forward on recall.
            store.publish(folder, ref[0])
        result = {"path": str(folder), "revision": rev}
        if (v := verified(folder)) is not None:
            result["verified"] = v
        return result, detail
    result = store.load(folder, cmd.type)
    result["revision"] = ledger.revision(folder)
    if (v := verified(folder)) is not None:
        result["verified"] = v
    return result, result.get("index")
