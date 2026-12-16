import tempfile, subprocess, os, hashlib, re, uuid, math
from pathlib import Path
from core.axiom0_kernel import check


def file(root, key):
    if not re.fullmatch("[a-f0-9]{64}\\.(mp4|mov|mkv|webm|wav|m4v)", key):
        raise ValueError("Bad media key")
    return root / "media" / key


def upload(root, stream, n, ext):
    check(n, 1, 8 * 1024**3, True)
    out = root / "media"
    out.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256()
    with tempfile.NamedTemporaryFile(dir=out, delete=False) as temp:
        while n:
            chunk = stream.read(min(n, 2**20))
            if not chunk:
                raise ValueError("Interrupted stream")
            temp.write(chunk)
            digest.update(chunk)
            n -= len(chunk)
        temp.flush()
        os.fsync(temp.fileno())
    key = digest.hexdigest() + "." + ext
    dest = file(root, key)
    os.replace(temp.name, dest)
    return key


def run(args):
    p = subprocess.run(
        [
            "ffmpeg",
            "-nostdin",
            "-v",
            "error",
            "-protocol_whitelist",
            "file,pipe",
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
                "-protocol_whitelist",
                "file,pipe",
                "-show_entries",
                "format=duration",
                "-of",
                "csv=p=0",
                str(path),
            ],
            timeout=30,
        )
    )
    check(duration, 0.01, 86400)
    return duration


def proxy(root, key):
    src = file(root, key)
    dest = src.with_suffix(".proxy.mp4")
    if not dest.exists():
        temp = dest.with_name(uuid.uuid4().hex + ".mp4")
        run(
            [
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
                str(temp),
            ]
        )
        os.replace(temp, dest)
    return dest


def validate(clips, root=None):
    check(len(clips), 0, 64)
    for c in clips:
        p = file(root or Path("."), c["key"])
        check(c["start"], 0, 86400)
        check(c["duration"], 0.033, 7200)
        if root and c["start"] + c["duration"] > probe(p) + 0.04:
            raise ValueError("Clip exceeds source")


def render(root, clips, music):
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
            "-protocol_whitelist",
            "file,pipe",
            "-i",
            str(file(root, c["key"])),
        ]
        filters.append(
            f"[{i}:v]scale=1280:720:force_original_aspect_ratio=decrease,pad=1280:720:(ow-iw)/2:(oh-ih)/2,setsar=1,fps=30,format=yuv420p,setpts=PTS-STARTPTS[v{i}]"
        )
        total += c["duration"]
    filters.append(
        "".join(f"[v{i}]" for i in range(len(clips)))
        + f"concat=n={len(clips)}:v=1:a=0[out]"
    )
    dest = root / "exports"
    dest.mkdir(exist_ok=True)
    target = dest / ("ELI-" + uuid.uuid4().hex[:12] + ".mp4")
    run(
        args
        + [
            "-i",
            str(file(root, music)),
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
            str(target),
        ]
    )
    return target
