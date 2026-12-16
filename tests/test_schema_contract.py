"""The Axiom0 kernel and schema/eli.schema.json describe the same rules.

Shared fixtures from test_kernel are fed to both. A small stdlib validator
covers the JSON Schema keywords the contract uses. Skipped when the schema
file is not in the tree.
"""

import json, math, os, re, sys, unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_kernel import INVALID, VALID, mutate
from core import axiom0_kernel as k

SCHEMA = Path(__file__).resolve().parent.parent / "schema" / "eli.schema.json"

# Rules that need more than one field or the decoded audio. The kernel owns
# these; the schema documents them in prose ("Axiom0 enforces cross-field,
# asset and ordering checks").
CROSS_FIELD = {
    "tracks over mixer limit", "active bank missing", "active bank null",
    "pad sample index", "layer index", "start after end", "empty slice",
    "sub-sample slice", "cuts unsorted", "cuts duplicate", "clip past source",
    "vocal sample", "lanes count", "lanes missing", "too many raw hits",
    "design voice", "design length", "mixer limit 32", "schema version",
}


class MiniSchema:
    def __init__(self, schema):
        self.root = schema

    def ref(self, s):
        while "$ref" in s:
            node = self.root
            for part in s["$ref"].lstrip("#/").split("/"):
                node = node[part]
            s = node
        return s

    def ok(self, value, s):
        s = self.ref(s)
        if "anyOf" in s and not any(self.ok(value, x) for x in s["anyOf"]):
            return False
        if "const" in s and not (value == s["const"] and type(value) is type(s["const"])):
            return False
        if "enum" in s and value not in s["enum"]:
            return False
        t = s.get("type")
        num = type(value) in (int, float) and math.isfinite(value)
        if t == "integer" and type(value) is not int:
            return False
        if t == "number" and not num:
            return False
        if t == "string" and not isinstance(value, str):
            return False
        if t == "boolean" and type(value) is not bool:
            return False
        if t == "null" and value is not None:
            return False
        if t == "array" and not isinstance(value, list):
            return False
        if t == "object" and not isinstance(value, dict):
            return False
        if num:
            if "minimum" in s and value < s["minimum"]:
                return False
            if "maximum" in s and value > s["maximum"]:
                return False
            if "exclusiveMinimum" in s and value <= s["exclusiveMinimum"]:
                return False
            if "exclusiveMaximum" in s and value >= s["exclusiveMaximum"]:
                return False
        if isinstance(value, str):
            if "pattern" in s and not re.search(s["pattern"], value):
                return False
            if "maxLength" in s and len(value) > s["maxLength"]:
                return False
        if isinstance(value, list):
            if len(value) < s.get("minItems", 0) or len(value) > s.get("maxItems", math.inf):
                return False
            if "items" in s and not all(self.ok(x, s["items"]) for x in value):
                return False
        if isinstance(value, dict):
            if not set(s.get("required", [])) <= set(value):
                return False
            for key, sub in s.get("properties", {}).items():
                if key in value and not self.ok(value[key], sub):
                    return False
        return True

    def state(self, d):
        """A resolved editor state (lanes/cuts inline, samples as base64)."""
        defs = self.root["$defs"]
        manifest = dict(defs["manifest"])
        props = dict(manifest["properties"])
        props["lanes"] = {"$ref": "#/$defs/lanes"}
        props["cuts"] = {"$ref": "#/$defs/cuts"}
        props.pop("samples", None)
        manifest["properties"] = props
        manifest["required"] = [r for r in manifest["required"] if r != "samples"]
        return self.ok(d, manifest)


@unittest.skipUnless(SCHEMA.is_file(), "schema/eli.schema.json not in this tree")
class TestSchemaContract(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.raw = json.loads(SCHEMA.read_text())
        cls.schema = MiniSchema(cls.raw)

    def test_valid_fixtures_pass_both(self):
        for name, fn in VALID.items():
            with self.subTest(name):
                d, f = mutate(fn)
                k.validate(d, f)
                self.assertTrue(self.schema.state(d), name)

    def test_invalid_fixtures_fail_both(self):
        for name, fn in INVALID.items():
            d, f = mutate(fn)
            with self.subTest(name):
                self.assertRaises(ValueError, k.validate, d, f)
                if name not in CROSS_FIELD:
                    self.assertFalse(self.schema.state(d), name + " passes the schema")

    def test_limit_tables_agree(self):
        L, K = self.raw["limits"], k.LIMITS
        pairs = [
            ((L["minBpm"], L["maxBpm"]), K["bpm"]),
            ((L["minSwing"], L["maxSwing"]), K["swing"]),
            ((L["minBars"], L["maxBars"]), K["bars"]),
            ((0, L["patterns"] - 1), K["pattern"]),
            ((L["ppqn"], L["ppqn"]), K["ppqn"]),
            ((1, L["maxChain"]), K["song_length"]),
            ((0, L["maxCuts"]), K["cuts"]),
            ((L["pads"], L["pads"]), K["pads"]),
            ((0, L["pads"] - 1), K["raw.i"]),
            ((0, L["chokeGroups"]), K["pad.group"]),
            ((L["sliceMin"], L["sliceMax"]), K["pad.start"]),
            ((L["sliceMin"], L["sliceMax"]), K["pad.end"]),
            ((-L["maxOffset"], L["maxOffset"]), K["raw.offset"]),
            ((L["minVelocity"], L["maxVelocity"]), K["mixer.velocity"]),
            ((0, L["maxVelocity"]), K["step_velocity"]),
            ((1, max(L["trackCounts"])), K["tracks"]),
            ((0, L["maxClips"]), K["clips"]),
            ((L["minDuration"], L["maxDuration"]), K["clip.duration"]),
            ((L["minSource"], L["maxSource"]), K["clip.limit"]),
            ((0, L["maxSource"]), K["clip.start"]),
            ((L["sourceTolerance"],) * 2, K["clip.tolerance"]),
        ]
        for schema, kernel in pairs:
            with self.subTest(kernel=kernel):
                self.assertEqual(tuple(schema), tuple(kernel))
        self.assertEqual(tuple(L["trackCounts"]), k.TRACK_LIMITS)

    def test_property_bounds_agree(self):
        d = self.raw["$defs"]
        m = d["manifest"]["properties"]

        def bounds(s):
            return (s.get("minimum"), s.get("maximum"))

        for key in ("bpm", "swing", "bars", "pattern", "bank", "quant", "beatGain", "sensitivity", "gap"):
            if key in m:
                with self.subTest(key):
                    self.assertEqual(bounds(m[key]), k.LIMITS[key])
        for key in ("start", "end", "gain", "pan", "cut", "attack", "fade", "tune", "group"):
            with self.subTest("pad." + key):
                self.assertEqual(bounds(d["pad"]["properties"][key]), k.LIMITS["pad." + key])
        for key in ("i", "k", "s", "b", "offset", "velocity"):
            with self.subTest("raw." + key):
                self.assertEqual(bounds(d["raw"]["properties"][key]), k.LIMITS["raw." + key])
        for key in ("volume", "pan", "channel", "gate", "transpose"):
            if "strip" in d:
                with self.subTest("strip." + key):
                    self.assertEqual(bounds(d["strip"]["properties"][key]), k.LIMITS["strip." + key])


if __name__ == "__main__":
    unittest.main()
