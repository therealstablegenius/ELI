import io
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
import unittest
from fractions import Fraction
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

import eli_video_timeline as video
from core import timebase as clock


L = json.loads((Path(__file__).parents[1] / "schema/eli.schema.json").read_text())[
    "limits"
]
KEY = "a" * 64 + ".mp4"
MUSIC = "b" * 64 + ".wav"
CLIP = dict(key=KEY, start=0, duration=1, limit=2)


class Timebase(unittest.TestCase):
    def test_exact_clock(self):
        for grid in (96, 480):
            for ticks in (0, 1, 5, 127, 123456789):
                seconds = clock.ticks_to_seconds(ticks, 94, grid)
                self.assertEqual(seconds, Fraction(ticks * 60, 94 * grid))
                self.assertEqual(clock.seconds_to_ticks(seconds, 94, grid), ticks)
                sample = clock.ticks_to_samples(ticks, 44100, 94, grid)
                self.assertLess(
                    clock.samples_to_ticks(sample - 1, 44100, 94, grid), ticks
                )
                self.assertGreaterEqual(
                    clock.samples_to_ticks(sample, 44100, 94, grid), ticks
                )

    def test_frame_rounding(self):
        for alias, n in (
            (23.976, 24),
            (29.97, 30),
            (47.952, 48),
            (59.94, 60),
            (119.88, 120),
        ):
            self.assertEqual(clock.fps_rational(alias), Fraction(n * 1000, 1001))
            self.assertEqual(
                clock.fps_rational(n * 1000 / 1001), Fraction(n * 1000, 1001)
            )
        self.assertEqual(clock.fps_rational(29.971), Fraction(29971, 1000))
        self.assertEqual(clock.fps_rational(23.98), Fraction(1199, 50))
        # Do not double-round an edit point by way of a sample deadline.
        self.assertEqual(clock.ticks_to_frames(3273, 137, 480, 29.97), 89)
        sample = clock.ticks_to_samples(3273, 44100, 137, 480)
        self.assertEqual(clock.samples_to_frames(sample, 44100, 29.97), 90)
        self.assertEqual(clock.samples_to_frames(800, 48000, 30), 1)
        self.assertEqual(clock.samples_to_frames(799, 48000, 30), 0)
        self.assertEqual(clock.seconds_to_frames(0.05, 30), 2)
        self.assertEqual(clock.frames_to_samples(1, 48000, 29.97), 1602)
        self.assertEqual(clock.frames_to_samples(1, 48000, 23.976), 2002)
        for fps in (24, 25, 30, Fraction(30000, 1001), Fraction(24000, 1001)):
            for n in (1, 17, 90000000):
                sample = clock.frames_to_samples(n, 44100, fps)
                self.assertEqual(clock.samples_to_frames(sample, 44100, fps), n)
        with self.assertRaises(ValueError):
            clock.frames_to_samples(1, 44100, 30, 0)


class Timeline(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "media").mkdir()
        self.src = video.file(self.root, KEY)
        self.src.write_bytes(b"video")

    def test_contract(self):
        self.assertEqual(video.FPS, L["fps"])
        video.validate([CLIP] * L["maxClips"])
        video.validate(
            [
                dict(CLIP, duration=n, limit=L["maxSource"])
                for n in (L["minDuration"], L["maxDuration"])
            ]
        )
        video.validate([dict(CLIP, start=1), dict(CLIP, position=L["fps"])])
        video.validate([dict(CLIP, duration=2 + L["sourceTolerance"])])
        for invalid in (
            None,
            {},
            [False],
            [{}],
            [CLIP] * (L["maxClips"] + 1),
            [CLIP, dict(CLIP, position=L["fps"] - 1)],
        ):
            with self.assertRaises(ValueError):
                video.validate(invalid)
        for k, v in [
            ("start", -1),
            ("start", True),
            ("start", L["maxSource"]),
            ("limit", L["maxSource"] + 1),
            ("limit", 0),
            ("duration", float("nan")),
            ("duration", L["minDuration"] - 0.001),
            ("duration", 2.041),
            ("duration", L["maxDuration"] + 1),
            ("position", 0.5),
            ("key", MUSIC),
            ("key", None),
            ("key", "../" + KEY),
        ]:
            with self.subTest(k=k, v=v), self.assertRaises(ValueError):
                video.validate([dict(CLIP, **{k: v})])

    @patch("subprocess.check_output", return_value=b"1.0")
    def test_probe_once_and_verify_actual_duration(self, probe):
        video.validate([CLIP, CLIP], self.root)
        probe.assert_called_once()
        self.assertEqual(probe.call_args.kwargs["timeout"], 30)
        with self.assertRaises(ValueError):
            video.validate([dict(CLIP, duration=1.1)], self.root)
        for value in (b"NaN", b"0", b"86401"):
            probe.return_value = value
            with self.assertRaises(ValueError):
                video.probe(self.src)

    def test_confined_uploads_and_cleanup(self):
        with self.assertRaises(ValueError):
            video.upload(self.root, io.BytesIO(b"abc"), 4, "mp4")
        self.assertEqual(list(self.src.parent.iterdir()), [self.src])
        self.assertEqual(
            video.upload(self.root, io.BytesIO(b"abc"), 3, "mov")[:-4],
            video.upload(self.root, io.BytesIO(b"abc"), 3, "mp4")[:-4],
        )
        self.src.unlink()
        self.src.symlink_to(self.root.parent / KEY)
        with self.assertRaises(ValueError):
            video.proxy(self.root, KEY)
        (self.root / "media").rename(self.root / "original")
        (self.root / "media").symlink_to(self.root.parent, target_is_directory=True)
        with self.assertRaises(ValueError):
            video.upload(self.root, io.BytesIO(b"abc"), 3, "mp4")

    def test_cache_and_failures(self):
        def encode(cmd, **kw):
            self.assertIsInstance(cmd, list)
            self.assertFalse(kw.get("shell"))
            self.assertGreater(kw["timeout"], 0)
            self.assertEqual(cmd.count("-protocol_whitelist"), cmd.count("-i"))
            Path(cmd[-1]).write_bytes(b"encoded")
            return subprocess.CompletedProcess(cmd, 0)

        with patch("subprocess.run", side_effect=encode) as run:
            with ThreadPoolExecutor(8) as pool:
                results = list(
                    pool.map(lambda _: video.proxy(self.root, KEY), range(8))
                )
            run.assert_called_once()
            self.assertEqual(len(set(results)), 1)
            self.assertEqual(results[0].read_bytes(), b"encoded")
            with patch.object(video, "probe", return_value=2):
                path = video.render(self.root, [CLIP, CLIP], MUSIC)
            self.assertEqual(path.read_bytes(), b"encoded")
            self.assertIn("fps=" + str(L["fps"]), " ".join(run.call_args.args[0]))
        results[0].unlink()

        def timeout(cmd, **kw):
            Path(cmd[-1]).write_bytes(b"partial")
            raise subprocess.TimeoutExpired(cmd, 1)

        with (
            patch("subprocess.run", side_effect=timeout),
            self.assertRaises(subprocess.TimeoutExpired),
        ):
            video.proxy(self.root, KEY)
        self.assertEqual(list(self.src.parent.iterdir()), [self.src])

    @unittest.skipUnless(
        shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg unavailable"
    )
    def test_real_render(self):
        for spec, path in [
            ("testsrc2=size=128x96:rate=30:duration=1", self.src),
            ("sine=duration=1", video.file(self.root, MUSIC)),
        ]:
            subprocess.run(
                ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", spec, str(path)],
                check=True,
                timeout=30,
            )
        start = time.perf_counter()
        p = video.proxy(self.root, KEY)
        cached = time.perf_counter()
        self.assertEqual(p, video.proxy(self.root, KEY))
        print(
            "proxy ms (cold / warm): %.2f / %.2f"
            % ((cached - start) * 1000, (time.perf_counter() - cached) * 1000)
        )
        path = video.render(self.root, [dict(CLIP, duration=0.5)] * 2, MUSIC)
        self.assertAlmostEqual(video.probe(path), 1, delta=0.04)
        rate = subprocess.check_output(
            [
                "ffprobe",
                "-v",
                "error",
                "-select_streams",
                "v:0",
                "-show_entries",
                "stream=r_frame_rate",
                "-of",
                "csv=p=0",
                str(path),
            ],
            timeout=30,
        )
        self.assertEqual(rate.strip(), b"30/1")
