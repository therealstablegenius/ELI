"""Content-addressed media and a contiguous, ordered 30 fps cut list."""

import tempfile, subprocess, os, hashlib, re, uuid, json, threading
from contextlib import contextmanager
from pathlib import Path
from core.axiom0_kernel import check
from core.timebase import seconds_to_frames

LIMITS = json.loads((Path(__file__).parent / "schema/eli.schema.json").read_text())[
    "limits"
]
FPS = LIMITS["fps"]
VIDEO = r"[a-f0-9]{64}\.(mp4|mov|mkv|webm|m4v)"
# Apply to EACH input, including soundtrack. No playlists or external protocols.
FORMATS = [
    "-protocol_whitelist",
    "file",
    "-format_whitelist",
    "mov,matroska,webm,wav,mp3,flac",
]
_locks = [threading.Lock() for _ in range(64)]


def confined(root, folder, name=""):
    root = Path(root).absolute()
    directory = root / folder
    path = directory / name
    if root.is_symlink() or directory.is_symlink() or path.is_symlink():
        raise ValueError("Project media cannot be a symbolic link")
    if not path.resolve().is_relative_to(root.resolve()):
        raise ValueError("Outside project")
    return path


def file(root, key):
    if not isinstance(key, str) or not re.fullmatch(
        r"[a-f0-9]{64}\.(mp4|mov|mkv|webm|wav|m4v)", key
    ):
        raise ValueError("Bad media key")
    return confined(root, "media", key)


def publish(temp, dest):
    with temp.open("rb") as f:
        if not os.fstat(f.fileno()).st_size:
            raise ValueError("Empty media")
        os.fsync(f.fileno())
    os.replace(temp, dest)
    if hasattr(os, "O_DIRECTORY"):
        fd = os.open(dest.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


@contextmanager
def output(dest):
    temp = dest.with_name(".eli-tmp-" + uuid.uuid4().hex + ".mp4")
    try:
        yield temp
        publish(temp, dest)
    finally:
        temp.unlink(missing_ok=True)


def upload(root, stream, n, ext):
    check(n, 1, 8 * 1024**3, True)
    out = file(root, "0" * 64 + "." + ext).parent
    out.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256()
    temp = tempfile.NamedTemporaryFile(dir=out, prefix=".eli-tmp-", delete=False)
    path = Path(temp.name)
    try:
        with temp:
            while n:
                chunk = stream.read(min(n, 2**20))
                if not chunk or len(chunk) > n:
                    raise ValueError("Interrupted stream")
                temp.write(chunk)
                digest.update(chunk)
                n -= len(chunk)
        key = digest.hexdigest() + "." + ext
        publish(path, file(root, key))
        return key
    finally:
        path.unlink(missing_ok=True)


def run(args):
    p = subprocess.run(
        [
            "ffmpeg",
            "-nostdin",
            "-v",
            "error",
            "-n",
            "-threads",
            "2",
            *args,
        ],
        stderr=subprocess.PIPE,
        timeout=7200,
    )
    if p.returncode:
        raise ValueError(p.stderr.decode(errors="replace")[-500:])


def probe(path):
    duration = float(
        subprocess.check_output(
            [
                "ffprobe",
                "-v",
                "error",
                *FORMATS,
                "-show_entries",
                "format=duration",
                "-of",
                "csv=p=0",
                str(Path(path).absolute()),
            ],
            timeout=30,
        )
    )
    check(duration, LIMITS["minSource"], LIMITS["maxSource"])
    return duration


def proxy(root, key):
    src = file(root, key)
    if not re.fullmatch(VIDEO, key) or not src.is_file():
        raise ValueError("Missing video")
    # Bound lock storage, and deduplicate simultaneous Range requests within
    # the local ThreadingHTTPServer. Source extensions share the same digest.
    with _locks[int(key[:2], 16) % len(_locks)]:
        dest = confined(root, "media", src.stem + ".proxy.mp4")
        if dest.is_file() and dest.stat().st_size:
            return dest
        with output(dest) as temp:
            run(
                [
                    *FORMATS,
                    "-i",
                    str(src),
                    "-vf",
                    "scale=480:-2",
                    "-an",
                    "-c:v",
                    "libx264",
                    "-preset",
                    "ultrafast",
                    "-threads",
                    "2",
                    "-g",
                    str(FPS),
                    "-movflags",
                    "+faststart",
                    str(temp),
                ]
            )
    return dest


def validate(clips, root=None):
    if not isinstance(clips, list):
        raise ValueError("Expected a clip list")
    check(len(clips), 0, LIMITS["maxClips"])
    frame = 0
    durations = {}
    for c in clips:
        if (
            not isinstance(c, dict)
            or not isinstance(c.get("key"), str)
            or not re.fullmatch(VIDEO, c["key"])
        ):
            raise ValueError("Invalid video clip")
        check(c.get("start"), 0, LIMITS["maxSource"])
        check(c.get("duration"), LIMITS["minDuration"], LIMITS["maxDuration"])
        # Source order is arbitrary (including repeats). Output order is not.
        check(c.get("position", frame), frame, frame, True)
        frame += max(1, seconds_to_frames(c["duration"], FPS))
        limit = c.get("limit", LIMITS["maxSource"])
        check(limit, LIMITS["minSource"], LIMITS["maxSource"])
        if root is not None:
            p = file(root, c["key"])
            if p not in durations:
                durations[p] = probe(p)
            limit = min(limit, durations[p])
        if (
            c["start"] >= limit
            or c["start"] + c["duration"] > limit + LIMITS["sourceTolerance"]
        ):
            raise ValueError("Clip exceeds source")


def render(root, clips, music):
    soundtrack = file(root, music)
    if soundtrack.suffix != ".wav":
        raise ValueError("Expected WAV soundtrack")
    validate(clips, root)
    if not clips:
        raise ValueError("Add video first")
    args = []
    filters = []
    total = 0
    for i, c in enumerate(clips):
        args += [
            "-ss",
            str(c["start"]),
            "-t",
            str(c["duration"]),
            "-threads",
            "2",
            *FORMATS,
            "-i",
            str(file(root, c["key"])),
        ]
        filters.append(
            f"[{i}:v]scale=1280:720:force_original_aspect_ratio=decrease,pad=1280:720:(ow-iw)/2:(oh-ih)/2,setsar=1,fps={FPS},format=yuv420p,setpts=PTS-STARTPTS[v{i}]"
        )
        total += c["duration"]
    filters.append(
        "".join(f"[v{i}]" for i in range(len(clips)))
        + f"concat=n={len(clips)}:v=1:a=0[out]"
    )
    dest = confined(root, "exports")
    dest.mkdir(exist_ok=True)
    target = confined(root, "exports", "ELI-" + uuid.uuid4().hex[:12] + ".mp4")
    with output(target) as temp:
        run(
            args
            + [
                *FORMATS,
                "-i",
                str(soundtrack),
                "-filter_complex",
                ";".join(filters),
                "-map",
                "[out]",
                "-map",
                f"{len(clips)}:a",
                "-af",
                "apad",
                "-t",
                str(total),
                "-c:v",
                "libx264",
                "-threads",
                "2",
                "-preset",
                "veryfast",
                "-c:a",
                "aac",
                "-movflags",
                "+faststart",
                str(temp),
            ]
        )
    return target
