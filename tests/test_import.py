"""eli_github_bridge.ingest: allow-list, traversal, symlink, extension and Git checks."""

import json, os, shutil, subprocess, sys, tempfile, unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from eli_fixture import wav
import eli_github_bridge as bridge
from core.disk_store import TEMP_PREFIX

HAS_GIT = shutil.which("git") is not None


def fake_probe(path):
    data = Path(path).read_bytes()
    if not data.startswith(b"RIFF"):
        raise ValueError("Not media")
    return 0.1


class TestImport(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        self.src = base / "band"
        self.home = base / "home"
        self.outside = base / "secret"
        for d in (self.src / "loops", self.home, self.outside):
            d.mkdir(parents=True)
        (self.src / "loops" / "kick.wav").write_bytes(wav(441))
        (self.outside / "x.wav").write_bytes(wav(441))
        (self.src / "run.sh").write_text("echo hi")
        self.roots = {"band": str(self.src), "rel": "band", "missing": str(base / "nope")}
        p = patch.object(bridge, "probe", side_effect=fake_probe)
        p.start()
        self.addCleanup(p.stop)

    def ingest(self, relative, alias="band", commit=None, project="Session"):
        return bridge.ingest(project, alias, relative, commit, roots=self.roots, root=self.home)

    def imports(self):
        d = self.home / "Session" / "imports"
        return sorted(p.name for p in d.iterdir()) if d.exists() else []

    def test_local_import_records_provenance(self):
        dest = self.ingest("loops/kick.wav")
        self.assertEqual(dest.read_bytes(), (self.src / "loops" / "kick.wav").read_bytes())
        meta = [json.loads((dest.parent / n).read_text()) for n in self.imports() if n.endswith(".json")]
        self.assertEqual(meta[0]["path"], "loops/kick.wav")
        self.assertEqual(meta[0]["sha256"], dest.stem)
        self.assertIsNone(meta[0]["commit"])
        self.assertEqual(self.ingest("loops/kick.wav"), dest)  # idempotent

    def test_attacks_copy_nothing(self):
        os.symlink(self.outside / "x.wav", self.src / "loops" / "escape.wav")
        os.symlink(self.outside, self.src / "linkdir")
        os.symlink(self.src / "run.sh", self.src / "loops" / "fake.wav")
        os.symlink(self.src / "loops" / "kick.wav", self.src / "loops" / "kick.txt")
        cases = [
            ("../secret/x.wav", "band"),
            ("loops/../../secret/x.wav", "band"),
            (str(self.outside / "x.wav"), "band"),
            ("/etc/passwd", "band"),
            ("loops/escape.wav", "band"),
            ("linkdir/x.wav", "band"),
            ("loops/fake.wav", "band"),
            ("loops/kick.txt", "band"),
            ("run.sh", "band"),
            ("loops", "band"),
            ("loops/none.wav", "band"),
            ("loops\\..\\..\\secret\\x.wav", "band"),
            ("", "band"),
            ("loops/kick.wav", "unknown"),
            ("loops/kick.wav", "rel"),
            ("loops/kick.wav", "missing"),
        ]
        for relative, alias in cases:
            with self.subTest(relative=relative, alias=alias):
                with self.assertRaises((ValueError, OSError)):
                    self.ingest(relative, alias)
        for project in ("../x", "a/b", "", " "):
            with self.subTest(project=project), self.assertRaises(ValueError):
                self.ingest("loops/kick.wav", project=project)
        self.assertEqual(self.imports(), [])

    def test_bad_media_and_failed_copy_leave_nothing(self):
        (self.src / "loops" / "bad.wav").write_bytes(b"not audio")
        with self.assertRaises(ValueError):
            self.ingest("loops/bad.wav")
        with patch("os.replace", side_effect=OSError("disk")), self.assertRaises(OSError):
            self.ingest("loops/kick.wav")
        with patch.object(bridge, "MAX_BYTES", 10), self.assertRaisesRegex(ValueError, "too large"):
            self.ingest("loops/kick.wav")
        self.assertEqual(self.imports(), [])

    def test_commit_format(self):
        for c in ("abc", "A" * 40, "g" * 40, "a" * 41, "HEAD", "a" * 39 + "\n"):
            with self.subTest(c), self.assertRaisesRegex(ValueError, "Git SHA"):
                self.ingest("loops/kick.wav", commit=c)

    @unittest.skipUnless(HAS_GIT, "git not installed")
    def test_git_commit_import(self):
        def g(*a):
            return subprocess.run(
                ["git", "-C", str(self.src), "-c", "user.name=t", "-c", "user.email=t@t", *a],
                check=True, capture_output=True,
            ).stdout.decode().strip()

        g("init", "-q")
        os.symlink("kick.wav", self.src / "loops" / "alias.wav")
        g("add", "loops/kick.wav", "loops/alias.wav")
        g("commit", "-q", "-m", "x")
        sha = g("rev-parse", "HEAD")
        original = (self.src / "loops" / "kick.wav").read_bytes()
        (self.src / "loops" / "kick.wav").write_bytes(wav(882))  # working tree differs
        dest = self.ingest("loops/kick.wav", commit=sha)
        self.assertEqual(dest.read_bytes(), original)
        meta = [n for n in self.imports() if n.endswith(".json")]
        self.assertEqual(json.loads((dest.parent / meta[0]).read_text())["commit"], sha)
        with self.assertRaisesRegex(ValueError, "regular file"):
            self.ingest("loops/alias.wav", commit=sha)  # symlink blob in the commit
        with self.assertRaisesRegex(ValueError, "Commit not found"):
            self.ingest("loops/kick.wav", commit="0" * 40)
        tree = g("rev-parse", "HEAD^{tree}")
        with self.assertRaisesRegex(ValueError, "Commit not found"):
            self.ingest("loops/kick.wav", commit=tree)
        self.assertFalse([p for p in (self.home).rglob("*") if p.name.startswith(TEMP_PREFIX)])


    @unittest.skipUnless(shutil.which("ffprobe"), "ffprobe not installed")
    def test_real_probe(self):
        import eli_video_timeline

        with patch.object(bridge, "probe", eli_video_timeline.probe):
            dest = self.ingest("loops/kick.wav")
            meta = [n for n in self.imports() if n.endswith(".json")]
            self.assertAlmostEqual(json.loads((dest.parent / meta[0]).read_text())["duration"], 0.01, places=2)


if __name__ == "__main__":
    unittest.main()
