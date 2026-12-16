"""Import allowlisted media from local folders or exact Git commit objects."""

import json, subprocess, hashlib, sys, os, re, tempfile
from pathlib import Path
from core.disk_store import atomic, encode
from core.axiom0_kernel import audit
from eli_video_timeline import probe


def ingest(project, alias, relative, commit=None):
    root = Path(os.getenv("ELI_HOME", str(Path.home() / "ELIProjects")))
    registry = json.loads(Path(__file__).with_name("eli_sources.json").read_text())
    src = Path(registry["roots"][alias]).expanduser().resolve(strict=True)
    if not re.fullmatch("[A-Za-z0-9 _-]{1,60}", project):
        raise ValueError("Project name")
    p = (src / relative).resolve(strict=True)
    if (
        not p.is_relative_to(src)
        or Path(relative).is_absolute()
        or ".." in Path(relative).parts
    ):
        raise ValueError("Outside registered source")
    ext = p.suffix.lower()
    if ext not in {".wav", ".flac", ".mp3", ".mp4", ".mov", ".mkv", ".webm", ".m4v"}:
        raise ValueError("Media only")
    if commit:
        if not re.fullmatch("[0-9a-f]{40}", commit):
            raise ValueError("Expected full Git SHA")
        data = subprocess.check_output(
            ["git", "-C", str(src), "cat-file", "blob", commit + ":" + relative]
        )
    else:
        data = p.read_bytes()
    digest = hashlib.sha256(data).hexdigest()
    dest = root / project / "imports" / (digest + ext)
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        f = Path(tmp) / ("asset" + ext)
        f.write_bytes(data)
        seconds = probe(f)
    if not dest.exists():
        atomic(dest, data)
    entry = dict(
        alias=alias, path=relative, commit=commit, sha256=digest, duration=seconds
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
