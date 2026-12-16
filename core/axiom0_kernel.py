"""Local music constraints based on the supplied Axiom0 specification.

Two gates share these rules:

* ``verify(d, frames)`` is the original invariant set. It runs on every write
  and every read, so a project that fails it is never written and never
  opened.
* ``validate(d, frames)`` is the full pre-commit gate used before any write.
  It runs ``verify`` and then the extended checks below (mixer, flags, names,
  design voice, numeric sanity of every field the app sends). Fields that
  older builds did not send are optional, so projects saved by earlier
  versions still save and load.
* ``warnings(d, frames)`` runs the extended checks on read and returns
  messages instead of raising, so an older project with an odd value still
  opens.

All limits come from what ELI.html and engine/v53.js already allow.
"""

import json, sqlite3, time, math
from contextlib import closing

TRACK_LIMITS = (16, 64)
MAX_NAME = 1024
# Recorded hits accumulate while armed; this is far above a long session and
# well inside the 200 MiB request limit.
MAX_RAW = 1048576

# Inclusive [low, high] bounds, mirrored by schema/eli.schema.json.
LIMITS = {
    "version": (1, 1),
    "bpm": (40, 240),
    "swing": (50, 75),
    "bars": (1, 8),
    "pattern": (0, 7),
    "bank": (0, 63),
    "ppqn": (480, 480),
    "sensitivity": (5, 85),
    "gap": (40, 600),
    "song_length": (1, 32),
    "tracks": (1, 64),
    "pads": (16, 16),
    "patterns": (8, 8),
    "rows": (16, 16),
    "steps": (128, 128),
    "step_velocity": (0, 127),
    "cuts": (0, 15),
    "pad.start": (0, 1),
    "pad.end": (0, 1),
    "pad.gain": (0, 150),
    "pad.pan": (-100, 100),
    "pad.cut": (60, 20000),
    "pad.attack": (0, 300),
    "pad.fade": (0, 2000),
    "pad.tune": (-24, 24),
    "pad.group": (0, 8),
    "raw.i": (0, 15),
    "raw.k": (0, 7),
    "raw.s": (0, 127),
    "raw.b": (0, 63),
    "raw.offset": (-90, 90),
    "raw.velocity": (0, 127),
    "vocal.ms": (-1000, 600000),
    "vocal.gain": (0, 150),
    "quant": (0, 100),
    "beatGain": (0, 130),
    "design": (0, 3000),
    "design.voice": (0, 3),
    "mixer.master": (-24, 12),
    "mixer.velocity": (1, 127),
    "mixer.inChannel": (0, 16),
    "mixer.note": (0, 127),
    "strip.volume": (0, 150),
    "strip.pan": (-100, 100),
    "strip.channel": (1, 16),
    "strip.gate": (1, 480),
    "strip.transpose": (-24, 24),
    "strip.name_length": (0, 20),
    "clips": (0, 64),
    "clip.start": (0, 86400),
    "clip.duration": (0.033, 7200),
    "clip.limit": (0.01, 86400),
    "clip.tolerance": (0.04, 0.04),
}


def check(value, lo, hi, integer=False, name=None):
    if (
        type(value) not in ((int,) if integer else (int, float))
        or not math.isfinite(value)
        or not lo <= value <= hi
    ):
        kind = "a whole number " if integer else ""
        raise ValueError(
            (name + ": expected " + kind if name else "Expected ")
            + f"{lo} through {hi}"
        )


def flag(value, name):
    if type(value) is not bool:
        raise ValueError(name + ": expected true or false")


def text(value, name, longest):
    if not isinstance(value, str) or len(value) > longest or "\x00" in value:
        raise ValueError(f"{name}: expected text up to {longest} characters")


def items(d, key, kind=list):
    if key not in d:
        raise ValueError("Missing " + key)
    if not isinstance(d[key], kind):
        raise ValueError(key + ": wrong type")
    return d[key]


def proposal(p):
    if not isinstance(p, dict) or set(p) != {"threshold", "gap"}:
        raise ValueError("Unexpected proposal")
    check(p["threshold"], *LIMITS["sensitivity"], True, "threshold")
    check(p["gap"], *LIMITS["gap"], True, "gap")
    return p


PAD_FIELDS = [
    (k, *LIMITS["pad." + k])
    for k in ("start", "end", "gain", "pan", "cut", "attack", "fade", "tune")
]


def verify(d, frames):
    if not isinstance(d, dict):
        raise ValueError("Project must be an object")
    for key in ("version", "bpm", "swing", "bars", "pattern", "bank", "ppqn"):
        low, high = LIMITS[key]
        if key not in d:
            raise ValueError("Missing " + key)
        check(d[key], low, high, True, key)
    if "sensitivity" not in d or "gap" not in d:
        raise ValueError("Missing sensitivity or gap")
    proposal({"threshold": d["sensitivity"], "gap": d["gap"]})
    song = items(d, "song")
    check(len(song), *LIMITS["song_length"], name="song length")
    for k in song:
        check(k, *LIMITS["pattern"], True, "song pattern")
    banks = items(d, "banks")
    lanes = items(d, "lanes")
    check(len(banks), *LIMITS["tracks"], name="track count")
    if d["bank"] >= len(banks) or not banks[d["bank"]]:
        raise ValueError("Missing bank")
    for b, bank in enumerate(banks):
        if bank is None:
            continue
        if not isinstance(bank, list):
            raise ValueError(f"Track {b + 1}: wrong type")
        check(len(bank), *LIMITS["pads"], name=f"Track {b + 1} pad count")
        for n, p in enumerate(bank):
            where = f"Track {b + 1} pad {n + 1}"
            if not isinstance(p, dict):
                raise ValueError(where + ": wrong type")
            for key in ["id", "group"] + [k for k, _, _ in PAD_FIELDS]:
                if key not in p:
                    raise ValueError(f"{where}: missing {key}")
            check(p["id"], 0, len(frames) - 1, True, where + " sample")
            for key, l, h in PAD_FIELDS:
                check(p[key], l, h, name=f"{where} {key}")
            check(p["group"], *LIMITS["pad.group"], True, where + " choke group")
            if p.get("layer") is not None:
                check(p["layer"], 0, len(frames) - 1, True, where + " layer")
            if round(p["start"] * frames[p["id"]]) >= round(p["end"] * frames[p["id"]]):
                raise ValueError(where + ": empty slice (start must be before end)")
        if b >= len(lanes) or not isinstance(lanes[b], list):
            raise ValueError(f"Track {b + 1}: missing patterns")
        check(len(lanes[b]), *LIMITS["patterns"], name=f"Track {b + 1} pattern count")
        for pattern in lanes[b]:
            if not isinstance(pattern, list):
                raise ValueError("Pattern: wrong type")
            check(len(pattern), *LIMITS["rows"], name="pattern rows")
            for row in pattern:
                if not isinstance(row, list):
                    raise ValueError("Pattern row: wrong type")
                check(len(row), *LIMITS["steps"], name="pattern steps")
                for v in row:
                    check(v, *LIMITS["step_velocity"], True, "step velocity")
    cuts = items(d, "cuts")
    check(len(cuts), *LIMITS["cuts"], name="chop markers")
    prev = 0
    for x in cuts:
        if type(x) not in (int, float) or not prev < x < 1:
            raise ValueError("Bad chop markers")
        prev = x
    for h in items(d, "raw"):
        if not isinstance(h, dict):
            raise ValueError("Recorded hit: wrong type")
        for key in ("i", "k", "s", "b"):
            if key not in h:
                raise ValueError("Recorded hit: missing " + key)
            check(h[key], *LIMITS["raw." + key], True, "recorded hit " + key)
        if "offset" not in h:
            raise ValueError("Recorded hit: missing offset")
        check(h["offset"], *LIMITS["raw.offset"], name="recorded hit offset")
    from eli_video_timeline import validate as clips

    if not isinstance(d.get("clips", []), list):
        raise ValueError("clips: wrong type")
    clips(d.get("clips", []))
    vocals = d.get("vocals", [])
    if not isinstance(vocals, list):
        raise ValueError("vocals: wrong type")
    for take in vocals:
        if not isinstance(take, dict) or not {"id", "ms", "gain"} <= set(take):
            raise ValueError("Vocal take: missing id, ms or gain")
        check(take["id"], 0, len(frames) - 1, True, "vocal sample")
        check(take["ms"], *LIMITS["vocal.ms"], name="vocal offset ms")
        check(take["gain"], *LIMITS["vocal.gain"], name="vocal level")


def extended(d, frames):
    """Checks added for the write gate. Optional keys are checked only when present."""
    if "schema_version" in d and (type(d["schema_version"]) is not int or d["schema_version"] != 1):
        raise ValueError("Unsupported schema_version")
    for key in ("quant", "beatGain"):
        if key in d:
            check(d[key], *LIMITS[key], name=key)
    if "songOn" in d:
        flag(d["songOn"], "songOn")
    if "design" in d:
        design = d["design"]
        if not isinstance(design, list) or len(design) != 5:
            raise ValueError("design: expected 5 values")
        for x in design:
            check(x, *LIMITS["design"], name="design")
        check(design[4], *LIMITS["design.voice"], True, "design voice")
    limit = 64
    if d.get("mixer") is not None:
        m = d["mixer"]
        if not isinstance(m, dict):
            raise ValueError("mixer: wrong type")
        for key in ("limit", "master", "velocity", "strips", "notes", "inChannel"):
            if key not in m:
                raise ValueError("mixer: missing " + key)
        if type(m["limit"]) is not int or m["limit"] not in TRACK_LIMITS:
            raise ValueError("mixer limit: expected 16 or 64 tracks")
        limit = m["limit"]
        check(m["master"], *LIMITS["mixer.master"], True, "master")
        check(m["velocity"], *LIMITS["mixer.velocity"], True, "hit velocity")
        check(m["inChannel"], *LIMITS["mixer.inChannel"], True, "MIDI input channel")
        if "fixed" in m:
            flag(m["fixed"], "fixed velocity")
        if not isinstance(m["notes"], list) or len(m["notes"]) != 16:
            raise ValueError("mixer notes: expected 16")
        for n in m["notes"]:
            check(n, *LIMITS["mixer.note"], True, "pad note")
        if not isinstance(m["strips"], list) or len(m["strips"]) != 64:
            raise ValueError("mixer strips: expected 64")
        for i, t in enumerate(m["strips"]):
            where = f"Track {i + 1} strip"
            if not isinstance(t, dict):
                raise ValueError(where + ": wrong type")
            for key in ("volume", "pan", "channel", "gate", "transpose"):
                if key not in t:
                    raise ValueError(f"{where}: missing {key}")
                check(t[key], *LIMITS["strip." + key], True, f"{where} {key}")
            if "name" not in t:
                raise ValueError(where + ": missing name")
            text(t["name"], where + " name", LIMITS["strip.name_length"][1])
            for key in ("solo", "mute"):
                if key in t:
                    flag(t[key], f"{where} {key}")
    if len(d["banks"]) > limit:
        raise ValueError(f"Project has {len(d['banks'])} tracks; limit is {limit}")
    if d["bank"] >= limit:
        raise ValueError("Active track outside track limit")
    if len(d["lanes"]) != len(d["banks"]):
        raise ValueError("lanes: expected one pattern set per track")
    if len(d["raw"]) > MAX_RAW:
        raise ValueError(f"Too many recorded hits (limit {MAX_RAW})")
    for b, bank in enumerate(d["banks"]):
        for n, p in enumerate(bank or []):
            where = f"Track {b + 1} pad {n + 1}"
            if "name" in p:
                text(p["name"], where + " name", MAX_NAME)
            for key in ("rev", "mute"):
                if key in p:
                    flag(p[key], f"{where} {key}")
    for h in d["raw"]:
        if "velocity" in h:
            check(h["velocity"], *LIMITS["raw.velocity"], name="recorded hit velocity")
    for c in d.get("clips", []):
        # Source bound when the editor recorded it (eli_video_timeline also
        # checks this once it knows the probed duration).
        if "limit" in c:
            check(c["limit"], *LIMITS["clip.limit"], name="clip source length")
            if c["start"] + c["duration"] > c["limit"] + LIMITS["clip.tolerance"][1]:
                raise ValueError("Clip exceeds source")
    for take in d.get("vocals", []):
        if "mute" in take:
            flag(take["mute"], "vocal mute")


def validate(d, frames):
    """Full pre-commit gate: raises ValueError and nothing is written."""
    verify(d, frames)
    extended(d, frames)
    return d


def warnings(d, frames):
    """Extended checks on read: report instead of refusing an existing project."""
    try:
        extended(d, frames)
    except (ValueError, TypeError, KeyError) as e:
        return [str(e)]
    return []


def audit(root, name, action, ok, detail):
    with closing(sqlite3.connect(root / "ledger.sqlite", timeout=10)) as db, db:
        db.execute(
            "create table if not exists decisions(time_ns integer,project text,action text,accepted integer,detail text)"
        )
        db.execute(
            "insert into decisions values(?,?,?,?,?)",
            (time.time_ns(), name, action, ok, json.dumps(detail, sort_keys=True)),
        )
