from pathlib import Path
from hashlib import sha256
import os, base64, json, wave, io, tempfile, re
from .axiom0_kernel import verify


def atomic(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.replace(f.name, path)
    if os.name == "posix":
        fd = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def put(folder, data):
    key = sha256(data).hexdigest()
    if not (folder / key).exists():
        atomic(folder / key, data)
    return key


def encode(d):
    return json.dumps(
        d, sort_keys=True, allow_nan=False, separators=(",", ":")
    ).encode()


def info(blob):
    with wave.open(io.BytesIO(blob)) as w:
        if (
            w.getsampwidth() != 2
            or w.getnchannels() not in (1, 2)
            or not w.getnframes()
        ):
            raise ValueError("Expected PCM16 mono or stereo")
        return w.getnframes()


def save(root, state, auto=False):
    d = state.copy()
    waves = [base64.b64decode(x, validate=True) for x in d.pop("samples")]
    verify(d, list(map(info, waves)))

    def add(group, content, ext):
        name = sha256(content).hexdigest() + ext
        path = root / group / name
        if not path.exists():
            atomic(path, content)
        return group + "/" + name

    d["samples"] = [add("samples", w, ".wav") for w in waves]
    for key, folder in [("lanes", "patterns"), ("cuts", "chop_maps")]:
        d[key] = add(folder, encode(d[key]), ".json")
    ref = add("versions", encode(d), ".json")
    if auto:
        atomic(root / "autosave.json", encode(d))
    else:
        path = root / "project.json"
        old = (
            json.loads(path.read_bytes())
            if path.exists()
            else {"versions": [], "index": -1}
        )
        versions = old["versions"][: old["index"] + 1] + [ref]
        atomic(path, encode(dict(d, versions=versions, index=len(versions) - 1)))
    return ref


def load(root, action):
    def read(ref):
        if not re.fullmatch(
            r"(samples|patterns|chop_maps|versions)/[0-9a-f]{64}\.(wav|json)", ref
        ):
            raise ValueError("Invalid asset path")
        p = root / ref
        if not p.exists():
            p = root.parent / "Library" / Path(ref).name
        data = p.read_bytes()
        if sha256(data).hexdigest() != p.stem:
            raise ValueError("Asset checksum failed")
        return data

    path = root / ("autosave.json" if action == "recover" else "project.json")
    d = json.loads(path.read_bytes())
    if action in ("previous", "forward"):
        v = d["versions"]
        i = max(0, min(len(v) - 1, d["index"] + (-1 if action == "previous" else 1)))
        d = dict(json.loads(read(v[i])), versions=v, index=i)
    meta = encode(d)
    for key in ("lanes", "cuts"):
        d[key] = json.loads(read(d[key]))
    waves = list(map(read, d["samples"]))
    verify(d, list(map(info, waves)))
    d["samples"] = [base64.b64encode(w).decode() for w in waves]
    if action in ("previous", "forward"):
        atomic(path, meta)
    return d
