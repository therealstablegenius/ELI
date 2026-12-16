"""Local music constraints based on the supplied Axiom0 specification."""

import json, sqlite3, time, math


def check(value, lo, hi, integer=False):
    if (
        type(value) not in ((int,) if integer else (int, float))
        or not math.isfinite(value)
        or not lo <= value <= hi
    ):
        raise ValueError(f"Expected {lo} through {hi}")


def proposal(p):
    if set(p) != {"threshold", "gap"}:
        raise ValueError("Unexpected proposal")
    check(p["threshold"], 5, 85, True)
    check(p["gap"], 40, 600, True)
    return p


def verify(d, frames):
    for key, low, high in [
        ("version", 1, 1),
        ("bpm", 40, 240),
        ("swing", 50, 75),
        ("bars", 1, 8),
        ("pattern", 0, 7),
        ("bank", 0, 63),
        ("ppqn", 480, 480),
    ]:
        check(d[key], low, high, True)
    proposal({"threshold": d["sensitivity"], "gap": d["gap"]})
    check(len(d["song"]), 1, 32)
    for k in d["song"]:
        check(k, 0, 7, True)
    check(len(d["banks"]), 1, 64)
    if not d["banks"][d["bank"]]:
        raise ValueError("Missing bank")
    for b, bank in enumerate(d["banks"]):
        if bank is None:
            continue
        check(len(bank), 16, 16)
        for p in bank:
            check(p["id"], 0, len(frames) - 1, True)
            for key, l, h in [
                ("start", 0, 1),
                ("end", 0, 1),
                ("gain", 0, 150),
                ("pan", -100, 100),
                ("cut", 60, 20000),
                ("attack", 0, 300),
                ("fade", 0, 2000),
                ("tune", -24, 24),
            ]:
                check(p[key], l, h)
            check(p["group"], 0, 8, True)
            if p.get("layer") is not None:
                check(p["layer"], 0, len(frames) - 1, True)
            if round(p["start"] * frames[p["id"]]) >= round(p["end"] * frames[p["id"]]):
                raise ValueError("Empty slice")
        check(len(d["lanes"][b]), 8, 8)
        for pattern in d["lanes"][b]:
            check(len(pattern), 16, 16)
            for row in pattern:
                check(len(row), 128, 128)
                for v in row:
                    check(v, 0, 127, True)
    check(len(d["cuts"]), 0, 15)
    prev = 0
    for x in d["cuts"]:
        if not prev < x < 1:
            raise ValueError("Bad chop markers")
        prev = x
    for h in d["raw"]:
        for key, m in [("i", 15), ("k", 7), ("s", 127), ("b", 63)]:
            check(h[key], 0, m, True)
        check(h["offset"], -90, 90)
    from eli_video_timeline import validate

    validate(d.get("clips", []))
    for take in d.get("vocals", []):
        check(take["id"], 0, len(frames) - 1, True)
        check(take["ms"], -1000, 600000)
        check(take["gain"], 0, 150)


def audit(root, name, action, ok, detail):
    with sqlite3.connect(root / "ledger.sqlite") as db:
        db.execute(
            "create table if not exists decisions(time_ns integer,project text,action text,accepted integer,detail text)"
        )
        db.execute(
            "insert into decisions values(?,?,?,?,?)",
            (time.time_ns(), name, action, ok, json.dumps(detail, sort_keys=True)),
        )
