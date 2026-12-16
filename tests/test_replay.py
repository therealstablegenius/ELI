"""Deterministic replay: a recorded command stream rebuilds byte-identical state.

A session is recorded as canonical JSON envelopes plus the ledger clock
readings each one used. Replaying into an empty workspace must reproduce
every project file byte for byte and every ledger hash.
"""

import json, os, sys, tempfile, time, unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from eli_fixture import project

os.environ.pop("ELI_TENANT", None)
import eli_saas_core as ledger
from core import commands
from core.disk_store import encode

NAME = "Replay Beat"


def session():
    a, b, c, d = project(0), project(1), project(2), project(3)
    bad = dict(project(4), bpm=999)
    return [
        ("save", dict(name=NAME, state=a, expected=0)),
        ("save", dict(name=NAME, state=b, expected=1)),
        ("save", dict(name=NAME, state=bad, expected=2)),  # refused by Axiom0
        ("save", dict(name=NAME, state=c, expected=2, auto=True)),
        ("previous", dict(name=NAME)),
        ("save", dict(name=NAME, state=d, expected=2)),  # stale: refused
        ("forward", dict(name=NAME)),
        ("load", dict(name=NAME)),
        ("save", dict(name=NAME, state=d, expected=4)),
        ("recover", dict(name=NAME)),
    ]


def record(root):
    journal = []
    for action, body in session():
        cmd = commands.envelope(action, body)
        clock = []
        real = time.time_ns

        def tick():
            clock.append(real())
            return clock[-1]

        with patch("time.time_ns", side_effect=tick):
            try:
                commands.execute(root, cmd)
                ok = True
            except ValueError:
                ok = False
        journal.append(dict(command=cmd.as_dict(), clock=clock, ok=ok))
    return encode(journal)


def replay(root, data):
    for entry in json.loads(data):
        cmd = commands.parse(entry["command"])
        clock = iter(entry["clock"])
        with patch("time.time_ns", side_effect=lambda: next(clock)):
            try:
                commands.execute(root, cmd)
                ok = True
            except ValueError:
                ok = False
        assert ok == entry["ok"], entry["command"]["type"]


def snapshot(root):
    folder = Path(root) / NAME
    files = {
        p.relative_to(folder).as_posix(): p.read_bytes()
        for p in sorted(folder.rglob("*"))
        if p.is_file()
    }
    with ledger.db_for(folder) as db:
        rows = db.execute(
            "SELECT rev, previous, hash, record FROM history ORDER BY rev"
        ).fetchall()
        pending = db.execute("SELECT id, revision, ref FROM pending ORDER BY revision").fetchall()
    return files, rows, pending


class TestReplay(unittest.TestCase):
    def test_replay_is_byte_identical(self):
        with tempfile.TemporaryDirectory() as one, tempfile.TemporaryDirectory() as two:
            data = record(Path(one))
            replay(Path(two), data)
            first, second = snapshot(one), snapshot(two)
            self.assertEqual(sorted(first[0]), sorted(second[0]))
            for name in first[0]:
                with self.subTest(name):
                    self.assertEqual(first[0][name], second[0][name])
            self.assertEqual(first[1], second[1])
            self.assertEqual(first[2], second[2])
            self.assertEqual([r[0] for r in first[1]], [1, 2, 3, 4, 5])
            self.assertEqual(ledger.verify_chain(Path(two) / NAME), 5)
            self.assertIn("autosave.json", first[0])

    def test_envelope_round_trips(self):
        for action, body in session():
            cmd = commands.envelope(action, body)
            again = commands.parse(json.loads(encode(cmd.as_dict())))
            self.assertEqual(again, cmd)


if __name__ == "__main__":
    unittest.main()
