"""Generate reference data without importing ELI. Review the JSON diff before committing."""

import base64
import io
import json
import math
import wave
from fractions import Fraction as F
from hashlib import sha256
from pathlib import Path


def digest(data):
    return sha256(data).hexdigest()


def write(name, value):
    folder = Path(__file__).with_name("vectors")
    folder.mkdir(exist_ok=True)
    # Keep long arrays of integers on one line, not one line per sample.
    import re

    data = json.dumps(value, indent=2, ensure_ascii=False)
    data = re.sub(
        r"\[\s*\d+(?:,\s*\d+){10,}\s*\]", lambda m: "".join(m[0].split()), data
    )
    (folder / (name + ".json")).write_text(data + "\n", encoding="utf8")


def nearest(value):
    return math.floor(value + F(1, 2))


def timing(rate, ppqn, swing, bars, tempos):
    # Integrate beats across tempo segments. A change applies at the specified
    # audio frame, not at the next quantized step or rounded whole tick.
    def sample(tick):
        beats = F(tick, ppqn)
        for (start, bpm), (end, _) in zip(tempos, tempos[1:] + [[10**10, 0]]):
            frames = beats * rate * 60 / bpm
            if frames <= end - start:
                return start + math.ceil(frames)
            beats -= F((end - start) * bpm, rate * 60)
        raise AssertionError("tempo map exhausted")

    shift = nearest(F(swing - 50, 100) * 48) * F(ppqn, 96)
    return dict(
        rate=rate,
        ppqn=ppqn,
        swing=swing,
        bars=bars,
        tempos=tempos,
        ticks=[sample(t) for t in range(bars * 4 * ppqn)],
        steps=[sample(F(s * ppqn, 4) + (s % 2) * shift) for s in range(bars * 16)],
    )


def conversion(tick, rate, bpm, ppqn, fps, ratio):
    sec = F(tick * 60, bpm * ppqn)
    samples = math.ceil(sec * rate)
    frame = nearest(sec * ratio)
    return dict(
        tick=tick,
        rate=rate,
        bpm=bpm,
        ppqn=ppqn,
        fps=fps,
        ratio=ratio.as_integer_ratio(),
        seconds=sec.as_integer_ratio(),
        sample=samples,
        frame=frame,
        frameSample=math.ceil(frame * rate / ratio),
        sampleFrame=nearest(samples * ratio / rate),
        containingFrame=math.floor(samples * ratio / rate),
    )


def snapshot():
    audio = io.BytesIO()
    with wave.open(audio, "wb") as wav:
        wav.setparams((1, 2, 48000, 0, "NONE", ""))
        wav.writeframes(b"\x00\x01" * 100)
    pad = dict(
        id=0,
        start=0,
        end=1,
        group=0,
        gain=100,
        pan=0,
        cut=18000,
        attack=2,
        fade=5,
        tune=0,
        name="Kick",
    )
    strip = dict(volume=100, pan=0, channel=1, gate=1, transpose=0, name="Beat")
    media = "fixture media"
    state = dict(
        version=1,
        ppqn=480,
        bpm=40,
        swing=50,
        bars=1,
        bank=0,
        banks=[[pad] * 16],
        pattern=0,
        song=[0],
        sensitivity=15,
        gap=80,
        raw=[dict(b=0, i=15, k=0, s=0, offset=0, velocity=127)],
        mixer=dict(
            limit=16,
            master=0,
            velocity=127,
            inChannel=0,
            notes=list(range(36, 52)),
            strips=[strip] * 64,
        ),
        samples=[base64.b64encode(audio.getvalue()).decode()],
        lanes=[[[[0] * 128] * 16] * 8],
        cuts=[0.25, 0.75],
        clips=[dict(key=digest(media.encode()) + ".mp4", start=0, duration=1, limit=1)],
    )
    return dict(state=state, media=media)


def ledger():
    prev = "GENESIS"
    project = digest(b"Beat")[:32]
    rows = []
    for rev, action in enumerate(("save", "save", "previous"), 1):
        ref = "versions/" + digest(b"second" if rev == 2 else b"first") + ".json"
        ns = 1700000000000000000 + rev
        # Explicit wire order, no call to a JSON encoder to determine record bytes.
        raw = (
            f'{{"action":"{action}","base_revision":{rev - 1},"previous":"{prev}",'
            f'"project_id":"{project}","ref":"{ref}","revision":{rev},'
            f'"schema_version":1,"tenant_id":"studio","time_ns":{ns}}}'
        )
        prev = digest(raw.encode())
        rows.append(dict(record=raw, hash=prev))
    return dict(folder="Beat", tenant="studio", rows=rows)


if __name__ == "__main__":
    write("project", snapshot())
    write(
        "timing",
        [
            timing(48000, 96, 50, 1, [[0, 120]]),
            timing(44100, 480, 63, 2, [[0, 137]]),
            timing(96000, 96, 75, 1, [[0, 240]]),
            timing(48000, 480, 56, 1, [[0, 40], [3001, 191], [40961, 97]]),
        ],
    )
    write(
        "conversions",
        [
            conversion(t, rate, bpm, ppqn, fps, ratio)
            for fps, ratio in [
                (30, F(30)),
                (29.97, F(30000, 1001)),
                (23.976, F(24000, 1001)),
                (59.94, F(60000, 1001)),
                (29.971, F(29971, 1000)),
                (23.98, F(1199, 50)),
            ]
            for t, rate, bpm, ppqn in [
                (0, 48000, 120, 480),
                (48, 48000, 120, 96),
                (145, 44100, 137, 480),
                (9216123, 96000, 191, 480),
                (3273, 44100, 137, 480),
                (3177, 44100, 137, 480),
            ]
        ],
    )
    write("ledger", ledger())
    write(
        "canonical",
        [
            dict(input=raw, canonical=expected, sha256=digest(expected.encode()))
            for raw, expected in [
                ('{"z":1,"a":{"b":true,"a":null}}', '{"a":{"a":null,"b":true},"z":1}'),
                ('{"𝄞":"café","a":"聲"}', r'{"a":"\u8072","\ud834\udd1e":"caf\u00e9"}'),
                ('{"x":1e-7,"a":-0.0,"b":1.50}', '{"a":-0.0,"b":1.5,"x":1e-07}'),
                (
                    '{"ns":1700000000000000001,"i":9007199254740993}',
                    '{"i":9007199254740993,"ns":1700000000000000001}',
                ),
            ]
        ],
    )
