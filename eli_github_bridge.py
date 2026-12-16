"""Import allowlisted media from local folders or exact Git commit objects.

Nothing is copied into a project until every check passes:

* the source alias is listed under "roots" in eli_sources.json and is an
  absolute directory;
* the relative path is not absolute, has no "..", and resolves (following
  symlinks) inside the root, so a symlink cannot point elsewhere;
* the extension of both the requested path and its target is allowlisted;
* for Git imports the commit is a full 40 or 64 character hex ID that names a
  commit, and the path is a regular blob in that commit (not a symlink or
  submodule);
* the data is staged in a temp file inside the project's imports folder,
  size-limited, then probed for a duration of 0.01 s to 24 h.

Only then is the staged file renamed into place (atomic, same directory),
followed by the provenance record and the audit row. Repository scripts are
never executed.
"""

import hashlib, json, subprocess, sys, re
from pathlib import Path, PurePosixPath
from eli_saas_core import workspace_root
from core.disk_store import atomic, encode, stage, commit, _discard
from core.axiom0_kernel import audit
from eli_video_timeline import probe

MEDIA = {".wav", ".flac", ".mp3", ".mp4", ".mov", ".mkv", ".webm", ".m4v"}
MAX_BYTES = 8 * 1024**3
PROJECT = re.compile("[A-Za-z0-9 _-]{1,60}")
COMMIT = re.compile("[0-9a-f]{40}|[0-9a-f]{64}")


def registry():
    return json.loads(Path(__file__).with_name("eli_sources.json").read_text())


def source_root(alias, roots=None):
    roots = registry().get("roots", {}) if roots is None else roots
    if not isinstance(alias, str) or alias not in roots:
        raise ValueError("Unknown source. Add it under roots in eli_sources.json")
    raw = Path(str(roots[alias])).expanduser()
    if not raw.is_absolute():
        raise ValueError("Source roots must be absolute paths")
    src = raw.resolve(strict=True)
    if not src.is_dir():
        raise ValueError("Source root is not a directory")
    return src


def check_relative(src, relative):
    if not isinstance(relative, str) or not relative or "\x00" in relative:
        raise ValueError("Outside registered source")
    rel = Path(relative)
    posix = PurePosixPath(relative.replace("\\", "/"))
    if (
        rel.is_absolute()
        or posix.is_absolute()
        or rel.drive
        or ".." in rel.parts
        or ".." in posix.parts
    ):
        raise ValueError("Outside registered source")
    try:
        p = (src / rel).resolve(strict=True)
    except (OSError, RuntimeError):
        raise ValueError("File not found in registered source") from None
    if not p.is_relative_to(src) or not p.is_file():
        raise ValueError("Outside registered source")
    if posix.suffix.lower() not in MEDIA or p.suffix.lower() not in MEDIA:
        raise ValueError("Media only")
    return p, posix.as_posix()


def git(src, *args):
    return subprocess.run(
        ["git", "-C", str(src), *args],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        timeout=60,
    )


def git_chunks(src, commit_id, path):
    if not isinstance(commit_id, str) or not COMMIT.fullmatch(commit_id):
        raise ValueError("Expected full Git SHA")
    if git(src, "cat-file", "-t", commit_id).stdout.strip() != b"commit":
        raise ValueError("Commit not found in source")
    entry = git(src, "ls-tree", "-z", commit_id, "--", path).stdout.split(b"\0")[0]
    mode, kind = entry.split(b" ")[:2] if entry else (b"", b"")
    if kind != b"blob" or mode not in (b"100644", b"100755"):
        raise ValueError("Path is not a regular file in that commit")
    proc = subprocess.Popen(
        ["git", "-C", str(src), "cat-file", "blob", f"{commit_id}:{path}"],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )

    def chunks():
        done = False
        try:
            while chunk := proc.stdout.read(2**20):
                yield chunk
            done = True
        finally:
            proc.stdout.close()
            if not done:
                proc.kill()
            code = proc.wait(timeout=60)
        if code:
            raise ValueError("Git could not read that file")

    return chunks()


def file_chunks(p):
    with p.open("rb") as f:
        while chunk := f.read(2**20):
            yield chunk


def limited(chunks, limit=None):
    limit = MAX_BYTES if limit is None else limit
    total = 0
    for chunk in chunks:
        total += len(chunk)
        if total > limit:
            raise ValueError("File too large")
        yield chunk


def ingest(project, alias, relative, commit_id=None, roots=None, root=None):
    root = workspace_root() if root is None else Path(root)
    if not isinstance(project, str) or not PROJECT.fullmatch(project) or not project.strip():
        raise ValueError("Project name")
    src = source_root(alias, roots)
    p, rel = check_relative(src, relative)
    ext = PurePosixPath(rel).suffix.lower()
    folder = root / project / "imports"
    folder.mkdir(parents=True, exist_ok=True)
    if not folder.resolve().is_relative_to(root.resolve()):
        raise ValueError("Project folder outside workspace")
    chunks = git_chunks(src, commit_id, rel) if commit_id else file_chunks(p)
    temp, digest, size = stage(folder, limited(chunks), ext)
    try:
        if not size:
            raise ValueError("Empty file")
        seconds = probe(temp)
        dest = folder / (digest + ext)
        if dest.is_file() and dest.stat().st_size == size:
            _discard(temp)
        else:
            commit(temp, dest)
    except BaseException:
        _discard(temp)
        raise
    entry = dict(
        alias=alias,
        path=rel,
        commit=commit_id,
        sha256=digest,
        bytes=size,
        duration=seconds,
    )
    atomic(
        dest.with_name(
            digest + "-" + hashlib.sha256(encode(entry)).hexdigest()[:12] + ".json"
        ),
        encode(entry),
    )
    audit(root, project, "import", True, entry)
    return dest


if __name__ == "__main__":
    print(ingest(*sys.argv[1:]))
