"""Cross-check ELI's Python gates against language-neutral inputs and byte oracles."""

import base64
import hashlib
import json
import os
import tempfile
import unittest
from contextlib import closing
from fractions import Fraction
from pathlib import Path
from unittest.mock import patch

import eli_saas_core as ledger
import eli_video_timeline as timeline
from core import axiom0_kernel as kernel, disk_store as disk, timebase as clock


def vector(name):
    file = Path(__file__).parent / "conformance/vectors" / (name + ".json")
    return json.loads(file.read_text(encoding="utf8"))


class Conformance(unittest.TestCase):
    def test_projects(self):
        for case in vector("invariants"):
            with self.subTest(rule=case["rule"]):
                state = vector("project")["state"]
                frames = [disk.info(base64.b64decode(s)) for s in state.pop("samples")]
                for key in [*case["set"], *case.get("drop", [])]:
                    node = state
                    *parts, last = key.split(".")
                    for part in parts:
                        node = node[int(part) if part.isdigit() else part]
                    if key in case["set"]:
                        node[last] = case["set"][key]
                    else:
                        del node[last]
                before = disk.encode(state)
                if "reject" in case:
                    with self.assertRaisesRegex(ValueError, "(?i)" + case["reject"]):
                        kernel.validate(state, frames)
                else:
                    kernel.validate(state, frames)
                self.assertEqual(before, disk.encode(state), "validator changed input")

    def test_schema_limits(self):
        schema = json.loads(
            (Path(__file__).parents[1] / "schema/eli.schema.json").read_text()
        )
        defs, limits = schema["$defs"], schema["limits"]
        project = defs["manifest"]["properties"]
        mixer = project["mixer"]["properties"]
        self.assertEqual(list(kernel.TRACK_LIMITS), mixer["limit"]["enum"])
        self.assertEqual(
            kernel.MAX_NAME, defs["pad"]["properties"]["name"]["maxLength"]
        )
        self.assertEqual(kernel.MAX_RAW, project["raw"]["maxItems"])
        self.assertEqual(timeline.LIMITS, limits)
        lanes = defs["lanes"]["items"]["anyOf"][1]
        fields = {
            **project,
            "tracks": project["banks"],
            "song_length": project["song"],
            "pads": project["banks"]["items"]["anyOf"][1],
            "cuts": defs["cuts"],
            "patterns": lanes,
            "rows": lanes["items"],
            "steps": lanes["items"]["items"],
            "step_velocity": lanes["items"]["items"]["items"],
            "design": project["design"]["items"],
            "design.voice": project["design"]["allOf"][0]["prefixItems"][4],
            "mixer.note": mixer["notes"]["items"],
            "clip.tolerance": {"const": limits["sourceTolerance"]},
            "strip.name_length": {
                "minimum": 0,
                "maximum": defs["strip"]["properties"]["name"]["maxLength"],
            },
        }
        for prefix, props in [
            ("mixer", mixer),
            ("vocal", project["vocals"]["items"]["properties"]),
        ] + [(key, defs[key]["properties"]) for key in ("raw", "pad", "clip", "strip")]:
            fields.update({prefix + "." + key: prop for key, prop in props.items()})
        for key, bounds in kernel.LIMITS.items():
            with self.subTest(key=key):
                rule = fields[key]
                if "const" in rule:
                    expected = (rule["const"],) * 2
                elif rule.get("type") == "array":
                    expected = rule.get("minItems", 0), rule["maxItems"]
                else:
                    expected = rule["minimum"], rule["maximum"]
                self.assertEqual(bounds, expected)
        for key, pair in {
            "bpm": ("minBpm", "maxBpm"),
            "swing": ("minSwing", "maxSwing"),
            "bars": ("minBars", "maxBars"),
            "pad.start": ("sliceMin", "sliceMax"),
            "pad.end": ("sliceMin", "sliceMax"),
            "mixer.velocity": ("minVelocity", "maxVelocity"),
            "clip.limit": ("minSource", "maxSource"),
            "clip.duration": ("minDuration", "maxDuration"),
        }.items():
            self.assertEqual(kernel.LIMITS[key], tuple(limits[k] for k in pair), key)
        self.assertEqual(kernel.LIMITS["raw.i"], (0, limits["pads"] - 1))
        self.assertEqual(kernel.LIMITS["tracks"], (1, max(limits["trackCounts"])))
        self.assertEqual(
            kernel.LIMITS["raw.offset"], (-limits["maxOffset"], limits["maxOffset"])
        )

    def test_canonical(self):
        for case in vector("canonical"):
            data = disk.encode(json.loads(case["input"]))
            self.assertEqual(data, case["canonical"].encode())
            self.assertEqual(hashlib.sha256(data).hexdigest(), case["sha256"])
            self.assertEqual(ledger.digest(data), case["sha256"])

    def test_chain(self):
        stream = vector("ledger")
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.dict(os.environ, ELI_TENANT=stream["tenant"]),
        ):
            folder = Path(tmp) / stream["folder"]
            for row in stream["rows"]:
                record = json.loads(row["record"])
                with patch.object(
                    ledger.time, "time_ns", return_value=record["time_ns"]
                ):
                    result = ledger.transition(
                        folder,
                        record["base_revision"],
                        record["action"],
                        lambda: record["ref"],
                    )
                self.assertEqual(result, (record["revision"], row["hash"]))
            self.assertEqual(ledger.verify_chain(folder), len(stream["rows"]))
            with closing(ledger.db_for(folder)) as db:
                actual = db.execute(
                    "select record from history order by rev"
                ).fetchall()
                self.assertEqual(
                    actual, [(row["record"].encode(),) for row in stream["rows"]]
                )

    def test_conversions(self):
        for c in vector("conversions"):
            with self.subTest(tick=c["tick"], fps=c["fps"]):
                tick, rate, bpm, ppqn, fps = (
                    c[k] for k in ("tick", "rate", "bpm", "ppqn", "fps")
                )
                seconds = Fraction(*c["seconds"])
                self.assertEqual(clock.fps_rational(fps), Fraction(*c["ratio"]))
                self.assertEqual(clock.ticks_to_seconds(tick, bpm, ppqn), seconds)
                self.assertEqual(clock.seconds_to_ticks(seconds, bpm, ppqn), tick)
                self.assertEqual(
                    clock.ticks_to_samples(tick, rate, bpm, ppqn), c["sample"]
                )
                self.assertEqual(
                    int(clock.samples_to_ticks(c["sample"], rate, bpm, ppqn)), tick
                )
                self.assertEqual(
                    clock.ticks_to_frames(tick, bpm, ppqn, fps), c["frame"]
                )
                self.assertEqual(
                    clock.samples_to_frames(c["sample"], rate, fps), c["sampleFrame"]
                )
                self.assertEqual(
                    clock.frames_to_samples(c["frame"], rate, fps), c["frameSample"]
                )

    def test_cut_list(self):
        clip = vector("project")["state"]["clips"][0]
        for case in vector("conversions"):
            seconds = Fraction(*case["seconds"])
            if case["fps"] == timeline.FPS and 0.033 <= seconds <= 7200:
                first = dict(clip, duration=float(seconds), limit=7200)
                timeline.validate([first, dict(clip, position=case["frame"])])
                with self.assertRaises(ValueError):
                    timeline.validate([first, dict(clip, position=case["frame"] + 1)])
