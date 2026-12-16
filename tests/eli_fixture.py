"""A realistic project in the exact shape ELI.html snapshot() sends to /save."""

import base64, copy, functools, io, math, wave


@functools.lru_cache(maxsize=None)
def wav(frames=4410, channels=1, rate=44100, freq=110):
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(2)
        w.setframerate(rate)
        data = bytearray()
        for i in range(frames):
            v = int(12000 * math.sin(2 * math.pi * freq * i / rate))
            data += v.to_bytes(2, "little", signed=True) * channels
        w.writeframes(bytes(data))
    return out.getvalue()


def pad(i, sample, start=0, end=1):
    # assign() in ELI.html, plus the layer key snapshot() always adds.
    return dict(
        id=sample,
        name="Pad " + str(i + 1),
        start=start,
        end=end,
        tune=0,
        gain=85,
        pan=0,
        rev=False,
        fade=5,
        attack=2,
        cut=18000,
        mute=False,
        group=1 if i in (2, 3) else 0,
        layer=None,
    )


def strip(i):
    # trackDefaults in ELI.html
    return dict(
        name="Track " + str(i + 1),
        volume=100,
        pan=0,
        solo=False,
        mute=False,
        channel=i % 16 + 1,
        gate=60,
        transpose=0,
    )


def empty_lane():
    return [[[0] * 128 for _ in range(16)] for _ in range(8)]


def project(seed=0):
    samples = [
        wav(4410, 1, 44100, 110 + seed),
        wav(2205, 2, 48000, 220),
        wav(8820, 1, 44100, 55),
    ]
    first = [pad(i, i % 2, (i % 4) / 4, (i % 4 + 1) / 4) for i in range(16)]
    first[5]["layer"] = 1
    first[7].update(tune=-12, pan=-100, gain=150, fade=2000, attack=300, cut=60, group=8)
    second = copy.deepcopy(first)  # createTrack() clones track 1
    second[0].update(start=0.0001, end=0.9999, rev=True, mute=True, tune=24)
    lanes = [empty_lane(), empty_lane()]
    lanes[0][0][0][0] = 116
    lanes[0][1][3][17] = 127
    lanes[1][7][15][127] = 1
    return dict(
        version=1,
        mixer=dict(
            limit=16,
            master=6,
            velocity=116,
            strips=[strip(i) for i in range(64)],
            notes=[36 + i for i in range(16)],
            inChannel=0,
            fixed=False,
        ),
        vocals=[dict(id=2, gain=85, ms=-250.5, mute=False)],
        clips=[
            dict(key="a" * 64 + ".mp4", duration=1.5, start=0.25, limit=2.0),
            dict(key="b" * 64 + ".webm", duration=0.75, start=0, limit=0.75),
        ],
        beatGain=85,
        quant=100,
        ppqn=480,
        bpm=94 + seed,
        swing=55,
        bars=2,
        pattern=1,
        bank=1,
        banks=[first, second],
        lanes=lanes,
        song=[0, 1, 1, 7],
        songOn=False,
        cuts=[0.25, 0.5, 0.75],
        design=[90, 400, 35, 10, 0],
        sensitivity=15,
        gap=80,
        raw=[
            dict(b=0, k=0, i=3, s=5, offset=-12, velocity=116),
            dict(b=1, k=7, i=15, s=127, offset=90, velocity=1),
        ],
        samples=[base64.b64encode(s).decode() for s in samples],
    )


def frames(state):
    from core.disk_store import info

    return [info(base64.b64decode(s)) for s in state["samples"]]


def without_samples(state):
    d = copy.deepcopy(state)
    d.pop("samples")
    return d
