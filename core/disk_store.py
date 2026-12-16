"""Crash-safe project storage.

Write order for one manual save (each step is a complete file or nothing):

1. validate (core.axiom0_kernel.validate); nothing is written on failure
2. samples/<sha256>.wav, patterns/<sha256>.json, chop_maps/<sha256>.json
3. versions/<sha256>.json (points only at files from step 2)
4. the ledger row, committed by eli_saas_core.transition
5. project.json, pointed at the committed version (publish)

Steps 1-3 are prepare() and run inside transition(); step 5 runs after the
commit. Every file goes through a temp file in the destination directory,
fsync, os.replace and a directory fsync; the temp file is removed if any
step fails.

Crash at any point:
* before 4: the previous project.json and ledger are untouched; new files
  are unreferenced content-addressed copies.
* between 4 and 5: the ledger is one revision ahead. Recall (reconcile)
  rolls project.json forward to the ledger head.
* project.json missing or unreadable: it is renamed to
  project.json.damaged-<ns> and rebuilt from the ledger history.
* stale .eli-tmp-* files older than three hours are removed on save and recall.

Autosave writes steps 2-3 plus autosave.json and is not a ledger revision.
"""

from pathlib import Path
from hashlib import sha256
import os, base64, binascii, errno, json, wave, io, tempfile, re, time
from contextlib import closing
from .axiom0_kernel import verify, validate, warnings

TEMP_PREFIX = ".eli-tmp-"
STALE_SECONDS = 3 * 3600
GROUPS = ("samples", "patterns", "chop_maps", "versions", "imports", "media", "exports")
REF = re.compile(r"(samples|patterns|chop_maps|versions)/[0-9a-f]{64}\.(wav|json)")
ACTIONS = ("load", "previous", "forward", "recover")
WINDOWS = os.name == "nt"
UNSUPPORTED = {errno.EINVAL, errno.ENOTSUP, errno.EOPNOTSUPP, errno.EBADF, errno.EACCES}


def _sync_dir(folder):
    if os.name != "posix":
        return  # Windows has no directory fsync; NTFS journals the rename.
    try:
        fd = os.open(folder, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError as e:
        # Some network and FUSE filesystems refuse directory fsync; real I/O
        # errors still fail the write.
        if e.errno not in UNSUPPORTED:
            raise
    finally:
        os.close(fd)


def _replace(src, dst):
    # On Windows os.replace fails while another process (indexer, antivirus)
    # holds the target open. Retry briefly instead of failing the save.
    for attempt in range(10):
        try:
            return os.replace(src, dst)
        except PermissionError:
            if not WINDOWS or attempt == 9:
                raise
            time.sleep(0.05 * (attempt + 1))


def _discard(name):
    try:
        os.unlink(name)
    except OSError:
        pass


def stage(folder, chunks, suffix=""):
    """Write chunks to a synced temp file in folder. Returns (temp, sha256, size)."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=TEMP_PREFIX, suffix=suffix, dir=folder)
    digest, size = sha256(), 0
    try:
        with os.fdopen(fd, "wb") as f:
            for chunk in chunks:
                f.write(chunk)
                digest.update(chunk)
                size += len(chunk)
            f.flush()
            os.fsync(f.fileno())
    except BaseException:
        _discard(name)
        raise
    return Path(name), digest.hexdigest(), size


def commit(temp, path):
    """Atomically move a staged temp file into place, removing it on failure."""
    path = Path(path)
    try:
        _replace(temp, path)
    except BaseException:
        _discard(temp)
        raise
    _sync_dir(path.parent)


def atomic(path, data):
    path = Path(path)
    temp, _, _ = stage(path.parent, [data])
    commit(temp, path)


def cleanup(root, older=STALE_SECONDS):
    """Remove temp files left by an interrupted write. Returns the count."""
    root, removed = Path(root), 0
    cutoff = time.time() - older
    for folder in [root] + [root / g for g in GROUPS]:
        try:
            entries = list(os.scandir(folder))
        except OSError:
            continue
        for e in entries:
            try:
                if (
                    e.name.startswith(TEMP_PREFIX)
                    and e.is_file(follow_symlinks=False)
                    and e.stat(follow_symlinks=False).st_mtime < cutoff
                ):
                    os.unlink(e.path)
                    removed += 1
            except OSError:
                pass
    return removed


def cache_budget():
    try:
        return max(0, int(os.getenv("ELI_PROXY_CACHE_MB", "4096"))) * 1024**2
    except ValueError:
        return 4096 * 1024**2


def prune_proxies(root, keep=None, budget=None):
    """Keep preview proxies (media/*.proxy.mp4, regenerated on demand) within
    ELI_PROXY_CACHE_MB, removing least recently used first. Source media,
    samples and exports are never touched. Returns bytes removed."""
    budget = cache_budget() if budget is None else budget
    keep = Path(keep).resolve() if keep else None
    files = []
    for p in Path(root).glob("*/media/*.proxy.mp4"):
        try:
            if p.is_symlink() or not p.is_file():
                continue
            st = p.stat()
        except OSError:
            continue
        files.append((max(st.st_atime, st.st_mtime), st.st_size, p))
    total = sum(size for _, size, _ in files)
    removed = 0
    for _, size, p in sorted(files, key=lambda x: x[0]):
        if total <= budget:
            break
        if keep is not None and p.resolve() == keep:
            continue
        try:
            p.unlink()  # POSIX: a stream already open keeps reading
        except OSError:
            continue  # Windows: in use by another request
        total -= size
        removed += size
    return removed


def _present(path, content):
    # Content-addressed: same name means same bytes, unless a file was
    # truncated outside ELI. Rewrite when the size does not match.
    try:
        return path.stat().st_size == len(content)
    except OSError:
        return False


def put(folder, data):
    key = sha256(data).hexdigest()
    if not _present(folder / key, data):
        atomic(folder / key, data)
    return key


def encode(d):
    """The one canonical JSON used for every content hash and ledger record:
    sorted keys, compact separators, ASCII-escaped (so the bytes are also
    valid UTF-8), NaN/Infinity refused, floats as Python's shortest
    round-trip repr, bools distinct from numbers."""
    return json.dumps(
        d, sort_keys=True, allow_nan=False, separators=(",", ":")
    ).encode()


def info(blob):
    try:
        with wave.open(io.BytesIO(blob)) as w:
            if (
                w.getsampwidth() != 2
                or w.getnchannels() not in (1, 2)
                or not w.getnframes()
            ):
                raise ValueError("Expected PCM16 mono or stereo")
            return w.getnframes()
    except (wave.Error, EOFError) as e:
        raise ValueError("Sample is not a readable WAV file") from e


def _decode(samples):
    if not isinstance(samples, list):
        raise ValueError("samples: wrong type")
    out = []
    for i, x in enumerate(samples):
        if not isinstance(x, str):
            raise ValueError(f"Sample {i + 1}: expected base64 text")
        try:
            out.append(base64.b64decode(x, validate=True))
        except (binascii.Error, ValueError) as e:
            raise ValueError(f"Sample {i + 1}: invalid base64") from e
    return out


def _manifest(path):
    """Read project.json, quarantining it if it cannot be parsed."""
    try:
        old = json.loads(path.read_bytes())
        if (
            isinstance(old, dict)
            and isinstance(old.get("versions"), list)
            and all(isinstance(r, str) and REF.fullmatch(r) for r in old["versions"])
            and type(old.get("index")) is int
            and -1 <= old["index"] < len(old["versions"])
        ):
            return old
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        pass
    _replace(path, path.with_name(f"project.json.damaged-{time.time_ns()}"))
    return None


def prepare(root, state, auto=False):
    """Validate, then write assets and the version file. Returns the version ref.

    Nothing that a reader follows (project.json) changes here, so this is
    safe to run inside the ledger transaction: if the commit fails, the
    files written are unreferenced content-addressed copies.
    """
    root = Path(root)
    if not isinstance(state, dict) or "samples" not in state:
        raise ValueError("Missing project state")
    d = state.copy()
    waves = _decode(d.pop("samples"))
    validate(d, [info(w) for w in waves])
    cleanup(root)

    def add(group, content, ext):
        name = sha256(content).hexdigest() + ext
        path = root / group / name
        if not _present(path, content):
            atomic(path, content)
        return group + "/" + name

    d["samples"] = [add("samples", w, ".wav") for w in waves]
    for key, folder in [("lanes", "patterns"), ("cuts", "chop_maps")]:
        d[key] = add(folder, encode(d[key]), ".json")
    ref = add("versions", encode(d), ".json")
    if auto:
        atomic(root / "autosave.json", encode(d))
    return ref


def publish(root, ref):
    """Point project.json at a committed version. Idempotent."""
    root = Path(root)
    path = root / "project.json"
    old = _manifest(path)
    if old is None:
        refs = [r for r in history(root) if r != ref]
        old = {"versions": refs, "index": len(refs) - 1}
    v, i = old["versions"], old["index"]
    if 0 <= i < len(v) and v[i] == ref:
        return ref
    if ref in v[: i + 1] or ref in v[i + 1 :]:
        i = v.index(ref)
    else:
        v = v[: i + 1] + [ref]
        i = len(v) - 1
    d = json.loads(_reader(root)(ref))
    atomic(path, encode(dict(d, versions=v, index=i)))
    return ref


def save(root, state, auto=False):
    """prepare() plus publish(). Callers with a ledger should run prepare()
    inside transition() and publish() after it commits (see main.py)."""
    ref = prepare(root, state, auto)
    if not auto:
        publish(root, ref)
    return ref


def head(root):
    """The ledger's newest version ref for this folder, or None."""
    refs = history(root, latest=True)
    return refs[-1] if refs else None


def history(root, latest=False):
    """Version refs recorded by the ledger for this folder, oldest first.

    With latest=True only the newest record is read (one row)."""
    root = Path(root)
    try:
        import eli_saas_core as ledger

        with closing(ledger.db_for(root)) as db:
            rows = db.execute(
                "SELECT record FROM history WHERE tenant=? AND project=? ORDER BY rev"
                + (" DESC LIMIT 1" if latest else ""),
                ledger.scope(root),
            ).fetchall()
    except Exception:
        return []
    refs = []
    for (record,) in rows:
        try:
            ref = json.loads(record).get("ref")
        except (ValueError, AttributeError):
            continue
        if isinstance(ref, str) and REF.fullmatch(ref) and (root / ref).is_file():
            if ref in refs:
                refs.remove(ref)
            refs.append(ref)
    return refs


def _reader(root):
    def read(ref):
        if not isinstance(ref, str) or not REF.fullmatch(ref):
            raise ValueError("Invalid asset path")
        p = root / ref
        if not p.exists():
            p = root.parent / "Library" / Path(ref).name
        try:
            data = p.read_bytes()
        except FileNotFoundError:
            raise ValueError("Missing asset " + ref) from None
        if sha256(data).hexdigest() != p.stem:
            raise ValueError("Asset checksum failed")
        return data

    return read


def repair(root):
    """Rebuild project.json from the newest version the ledger can still open."""
    root = Path(root)
    read = _reader(root)
    refs = history(root)
    for i in range(len(refs) - 1, -1, -1):
        try:
            d = json.loads(read(refs[i]))
            _open(root, d, read)
        except (ValueError, TypeError, KeyError, OSError):
            continue
        manifest = dict(d, versions=refs[: i + 1], index=i)
        atomic(root / "project.json", encode(manifest))
        return manifest
    return None


def _open(root, d, read):
    if not isinstance(d, dict):
        raise ValueError("Invalid project")
    d = dict(d)
    for key in ("lanes", "cuts"):
        d[key] = json.loads(read(d[key]))
    if not isinstance(d.get("samples"), list):
        raise ValueError("samples: wrong type")
    waves = list(map(read, d["samples"]))
    frames = list(map(info, waves))
    verify(d, frames)
    notes = warnings(d, frames)
    d["samples"] = [base64.b64encode(w).decode() for w in waves]
    return d, notes


def reconcile(root):
    """Make project.json agree with the ledger after an interrupted save.

    The ledger commit is the point of no return. If the process stopped
    after the commit but before project.json moved, roll the manifest
    forward to the ledger head. If project.json moved without a commit
    (older callers that publish inside the writer), point it back at the
    ledger head. Projects with no ledger history are left alone.
    Returns (manifest, note) where manifest may be None.
    """
    root = Path(root)
    path = root / "project.json"
    d = _manifest(path)
    note = None
    if d is None:
        d = repair(root)
        if d is not None:
            note = "project.json was rebuilt from the revision ledger"
        return d, note
    ref = head(root)
    v, i = d["versions"], d["index"]
    if ref is None or (0 <= i < len(v) and v[i] == ref) or not (root / ref).is_file():
        return d, None
    try:
        _open(root, json.loads(_reader(root)(ref)), _reader(root))
    except (ValueError, TypeError, KeyError, OSError):
        return d, None
    publish(root, ref)
    return _manifest(path), "project.json was moved to the last committed revision"


def step(root, action):
    """Ref that previous/forward would open, after reconcile, or None at an end."""
    d, _ = reconcile(root)
    if d is None:
        raise ValueError("No saved project in this folder")
    v = d["versions"]
    if not v:
        raise ValueError("No saved versions")
    i = max(0, min(len(v) - 1, d["index"] + (-1 if action == "previous" else 1)))
    return None if i == d["index"] else v[i]


def load(root, action):
    """Open a project. previous/forward move through saved versions and are
    recorded in the ledger as their own revisions, so the ledger head and
    project.json always name the same version."""
    root = Path(root)
    if action not in ACTIONS:
        raise ValueError("Unknown action")
    read = _reader(root)
    cleanup(root)
    notes = []
    if action == "recover":
        path = root / "autosave.json"
        if not path.exists():
            raise ValueError("No autosave in this folder")
        d = json.loads(path.read_bytes())
    else:
        if action in ("previous", "forward"):
            ref = step(root, action)
            if ref is not None:
                _open(root, json.loads(read(ref)), read)
                import eli_saas_core as ledger

                ledger.transition(
                    root, ledger.revision(root), action, lambda: ref
                )
                publish(root, ref)
        d, note = reconcile(root)
        if d is None:
            raise ValueError("No saved project in this folder")
        if note:
            notes.append(note)
    d, more = _open(root, d, read)
    notes += more
    if notes:
        d["warnings"] = notes
    return d
