"""Axiom0 write gate: every validator with valid and invalid cases."""

import copy, math, os, sys, unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from eli_fixture import project, frames, without_samples
from core import axiom0_kernel as k


def mutate(fn):
    state = project()
    f = frames(state)
    d = without_samples(state)
    fn(d)
    return d, f


def track(d, b=0):
    return d["banks"][b]


INVALID = {
    "bpm low": lambda d: d.update(bpm=39),
    "bpm high": lambda d: d.update(bpm=241),
    "bpm fraction": lambda d: d.update(bpm=120.5),
    "bpm bool": lambda d: d.update(bpm=True),
    "bpm nan": lambda d: d.update(bpm=math.nan),
    "bpm string": lambda d: d.update(bpm="120"),
    "bpm missing": lambda d: d.pop("bpm"),
    "swing low": lambda d: d.update(swing=49),
    "swing high": lambda d: d.update(swing=76),
    "bars zero": lambda d: d.update(bars=0),
    "bars high": lambda d: d.update(bars=9),
    "pattern high": lambda d: d.update(pattern=8),
    "ppqn": lambda d: d.update(ppqn=96),
    "version": lambda d: d.update(version=2),
    "sensitivity": lambda d: d.update(sensitivity=86),
    "gap": lambda d: d.update(gap=39),
    "chain empty": lambda d: d.update(song=[]),
    "chain long": lambda d: d.update(song=[0] * 33),
    "chain index": lambda d: d.update(song=[0, 8]),
    "chain type": lambda d: d.update(song="0,1"),
    "no tracks": lambda d: d.update(banks=[], lanes=[]),
    "too many tracks": lambda d: d.update(
        banks=[None] * 64 + [track(d)], lanes=[None] * 64 + [d["lanes"][0]]
    ),
    "tracks over mixer limit": lambda d: d.update(
        banks=d["banks"] + [None] * 15, lanes=d["lanes"] + [None] * 15
    ),
    "mixer limit 32": lambda d: d["mixer"].update(limit=32),
    "active bank missing": lambda d: d.update(bank=5),
    "active bank null": lambda d: d["banks"].__setitem__(1, None),
    "15 pads": lambda d: track(d).pop(),
    "pad sample index": lambda d: track(d)[0].update(id=3),
    "pad sample negative": lambda d: track(d)[0].update(id=-1),
    "layer index": lambda d: track(d)[0].update(layer=9),
    "choke 9": lambda d: track(d)[0].update(group=9),
    "choke fraction": lambda d: track(d)[0].update(group=1.5),
    "start after end": lambda d: track(d)[0].update(start=0.6, end=0.5),
    "empty slice": lambda d: track(d)[0].update(start=0.5, end=0.5),
    "sub-sample slice": lambda d: track(d)[1].update(start=0.2, end=0.2001),
    "start negative": lambda d: track(d)[0].update(start=-0.1),
    "end past sample": lambda d: track(d)[0].update(end=1.1),
    "gain": lambda d: track(d)[0].update(gain=151),
    "gain infinity": lambda d: track(d)[0].update(gain=math.inf),
    "pan": lambda d: track(d)[0].update(pan=-101),
    "low pass": lambda d: track(d)[0].update(cut=59),
    "attack": lambda d: track(d)[0].update(attack=301),
    "fade": lambda d: track(d)[0].update(fade=2001),
    "tune": lambda d: track(d)[0].update(tune=25),
    "pad missing field": lambda d: track(d)[0].pop("fade"),
    "pad rev type": lambda d: track(d)[0].update(rev=1),
    "pad name type": lambda d: track(d)[0].update(name=7),
    "step velocity": lambda d: d["lanes"][0][0][0].__setitem__(0, 128),
    "step negative": lambda d: d["lanes"][0][0][0].__setitem__(0, -1),
    "step fraction": lambda d: d["lanes"][0][0][0].__setitem__(0, 1.5),
    "step bool": lambda d: d["lanes"][0][0][0].__setitem__(0, True),
    "127 steps": lambda d: d["lanes"][0][0][0].pop(),
    "15 rows": lambda d: d["lanes"][0][0].pop(),
    "7 patterns": lambda d: d["lanes"][0].pop(),
    "lanes count": lambda d: d["lanes"].append(None),
    "lanes missing": lambda d: d["lanes"].pop(),
    "cuts unsorted": lambda d: d.update(cuts=[0.5, 0.25]),
    "cuts duplicate": lambda d: d.update(cuts=[0.25, 0.25]),
    "cut at zero": lambda d: d.update(cuts=[0]),
    "cut at one": lambda d: d.update(cuts=[1]),
    "16 cuts": lambda d: d.update(cuts=[(i + 1) / 17 for i in range(16)]),
    "cut string": lambda d: d.update(cuts=["0.5"]),
    "raw pad 16": lambda d: d["raw"][0].update(i=16),
    "raw offset": lambda d: d["raw"][0].update(offset=91),
    "raw velocity": lambda d: d["raw"][0].update(velocity=128),
    "raw missing": lambda d: d["raw"][0].pop("s"),
    "clip negative start": lambda d: d["clips"][0].update(start=-1),
    "clip too short": lambda d: d["clips"][0].update(duration=0.01),
    "clip past source": lambda d: d["clips"][0].update(start=1.0, duration=1.1),
    "clip key traversal": lambda d: d["clips"][0].update(key="../" + "a" * 61 + ".mp4"),
    "clip key extension": lambda d: d["clips"][0].update(key="a" * 64 + ".exe"),
    "too many clips": lambda d: d.update(clips=d["clips"][:1] * 65),
    "vocal sample": lambda d: d["vocals"][0].update(id=3),
    "vocal ms": lambda d: d["vocals"][0].update(ms=600001),
    "vocal gain": lambda d: d["vocals"][0].update(gain=-1),
    "vocal mute type": lambda d: d["vocals"][0].update(mute="no"),
    "quant": lambda d: d.update(quant=101),
    "beat gain": lambda d: d.update(beatGain=131),
    "songOn type": lambda d: d.update(songOn=1),
    "design length": lambda d: d.update(design=[90, 400]),
    "design value": lambda d: d["design"].__setitem__(1, 3001),
    "design voice": lambda d: d["design"].__setitem__(4, 4),
    "mixer master": lambda d: d["mixer"].update(master=13),
    "mixer velocity": lambda d: d["mixer"].update(velocity=0),
    "mixer channel": lambda d: d["mixer"].update(inChannel=17),
    "mixer note": lambda d: d["mixer"]["notes"].__setitem__(0, 128),
    "mixer 15 notes": lambda d: d["mixer"]["notes"].pop(),
    "mixer 63 strips": lambda d: d["mixer"]["strips"].pop(),
    "strip name long": lambda d: d["mixer"]["strips"][0].update(name="x" * 21),
    "strip gate": lambda d: d["mixer"]["strips"][0].update(gate=0),
    "strip volume fraction": lambda d: d["mixer"]["strips"][0].update(volume=50.5),
    "strip channel": lambda d: d["mixer"]["strips"][0].update(channel=17),
    "strip transpose": lambda d: d["mixer"]["strips"][0].update(transpose=-25),
    "strip solo type": lambda d: d["mixer"]["strips"][0].update(solo=None),
    "schema version": lambda d: d.update(schema_version=99),
    "too many raw hits": lambda d: d.update(raw=d["raw"][:1] * (k.MAX_RAW + 1)),
}

VALID = {
    "as sent": lambda d: None,
    "tempo bounds": lambda d: d.update(bpm=240, swing=75, bars=8, pattern=7),
    "tempo low": lambda d: d.update(bpm=40, swing=50, bars=1, pattern=0),
    "sparse tracks": lambda d: d.update(
        banks=[d["banks"][0], None, None, d["banks"][1]],
        lanes=[d["lanes"][0], None, None, d["lanes"][1]],
        bank=3,
    ),
    "64 tracks": lambda d: (
        d["mixer"].update(limit=64),
        d.update(
            banks=[None] * 63 + [d["banks"][0]],
            lanes=[None] * 63 + [d["lanes"][0]],
            bank=63,
        ),
    ),
    "no mixer (older project)": lambda d: d.pop("mixer"),
    "no optional keys": lambda d: [
        d.pop(x) for x in ("mixer", "vocals", "clips", "quant", "beatGain", "design", "songOn")
    ],
    "empty chop map": lambda d: d.update(cuts=[]),
    "15 cuts": lambda d: d.update(cuts=[(i + 1) / 16 for i in range(15)]),
    "float pad values": lambda d: track(d)[0].update(gain=84.5, pan=-0.5, tune=-23.9),
    "clip at source end with tolerance": lambda d: d["clips"][0].update(
        start=0.5, duration=1.54
    ),
    "clip without limit": lambda d: d["clips"][0].pop("limit"),
    "chain full": lambda d: d.update(song=[7] * 32),
    "vocal bounds": lambda d: d["vocals"][0].update(ms=-1000, gain=150),
    "raw without velocity": lambda d: d["raw"][0].pop("velocity"),
    "raw fractional offset": lambda d: d["raw"][0].update(offset=-89.5),
    "strip name 20": lambda d: d["mixer"]["strips"][0].update(name="x" * 20),
    "zero gain": lambda d: track(d)[0].update(gain=0),
    "schema version 1": lambda d: d.update(schema_version=1),
    "unknown editor key kept": lambda d: d.update(futureField={"a": 1}),
}


class TestKernel(unittest.TestCase):
    def test_valid(self):
        for name, fn in VALID.items():
            with self.subTest(name):
                d, f = mutate(fn)
                self.assertIs(k.validate(d, f), d)

    def test_invalid(self):
        for name, fn in INVALID.items():
            with self.subTest(name):
                d, f = mutate(fn)
                with self.assertRaises(ValueError) as e:
                    k.validate(d, f)
                self.assertTrue(str(e.exception))

    def test_errors_name_the_field(self):
        d, f = mutate(lambda d: d.update(bpm=300))
        with self.assertRaisesRegex(ValueError, "bpm: expected a whole number 40 through 240"):
            k.validate(d, f)
        d, f = mutate(lambda d: d.pop("swing"))
        with self.assertRaisesRegex(ValueError, "Missing swing"):
            k.validate(d, f)
        d, f = mutate(lambda d: track(d, 1)[4].update(group=9))
        with self.assertRaisesRegex(ValueError, "Track 2 pad 5 choke group"):
            k.validate(d, f)

    def test_read_only_warns_for_extended_rules(self):
        d, f = mutate(lambda d: d["mixer"]["strips"][0].update(name="x" * 30))
        k.verify(d, f)  # still opens
        self.assertTrue(k.warnings(d, f))
        with self.assertRaises(ValueError):
            k.validate(d, f)
        d, f = mutate(lambda d: None)
        self.assertEqual(k.warnings(d, f), [])

    def test_proposal(self):
        self.assertEqual(k.proposal({"threshold": 15, "gap": 80}), {"threshold": 15, "gap": 80})
        for bad in [
            {"threshold": 4, "gap": 80},
            {"threshold": 15, "gap": 601},
            {"threshold": 15.5, "gap": 80},
            {"threshold": True, "gap": 80},
            {"threshold": 15},
            {"threshold": 15, "gap": 80, "extra": 1},
            [15, 80],
        ]:
            with self.subTest(bad), self.assertRaises(ValueError):
                k.proposal(bad)

    def test_proposal_and_manual_edit_share_one_gate(self):
        # Ollama's accept path calls proposal(); a saved edit of the same
        # fields runs verify(), which calls proposal() too.
        d, f = mutate(lambda d: d.update(sensitivity=90))
        with self.assertRaises(ValueError):
            k.validate(d, f)
        with self.assertRaises(ValueError):
            k.proposal({"threshold": 90, "gap": 80})

    def test_limits_table_drives_checks(self):
        for key in ("bpm", "swing", "bars", "pattern"):
            lo, hi = k.LIMITS[key]
            for value, ok in [(lo, True), (hi, True), (lo - 1, False), (hi + 1, False)]:
                with self.subTest(key=key, value=value):
                    d, f = mutate(lambda d: d.update({key: value}))
                    if ok:
                        k.validate(d, f)
                    else:
                        self.assertRaises(ValueError, k.validate, d, f)


if __name__ == "__main__":
    unittest.main()
