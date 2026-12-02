"""`odin3-flow --walls`: the options, and runs on one micro design. The runs need ODIN3_CLI and
VTR_ROOT (CTest python_tools); the option tests need neither."""

from __future__ import annotations

import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import odin3_flow as flow
import walls
import walls_flow

from .helpers import run_main

ODIN3 = os.environ.get("ODIN3_CLI", "")
VTR_ROOT = os.environ.get("VTR_ROOT", "")
DEMO = Path(__file__).resolve().parent / "fixtures" / "hint_demo.v"


def parse(*extra: str) -> flow.FlowArgs:
    with mock.patch.dict(os.environ, {"VTR_ROOT": "/vtr"}):
        return flow.parse_args([str(DEMO), "--top", "hint_demo", "--out", "o", *extra])


class Options(unittest.TestCase):
    def test_off_by_default(self) -> None:
        args = parse()
        self.assertFalse(args.walls)
        self.assertFalse(args.prov)
        self.assertEqual(args.walls_seeds, 1)

    def test_walls_implies_prov_and_has_defaults(self) -> None:
        args = parse("--walls")
        self.assertTrue(args.walls and args.prov)
        self.assertEqual(args.walls_paths, 200000)

    def test_two_pass_sets_its_own_depth(self) -> None:
        args = parse("--two-pass", "--walls")
        self.assertTrue(args.walls)
        self.assertFalse(args.prov)

    def test_explicit_depth_is_kept(self) -> None:
        args = parse("--walls", "--prov-level", "2")
        self.assertFalse(args.prov)
        self.assertEqual(args.prov_level, "2")

    def test_seed_width_option(self) -> None:
        self.assertEqual(parse("--walls").walls_seed_width, "fixed")
        self.assertEqual(parse("--walls", "--walls-seed-width", "search").walls_seed_width,
                         "search")
        with mock.patch.dict(os.environ, {"VTR_ROOT": "/vtr"}), self.assertRaises(SystemExit), \
                contextlib.redirect_stderr(io.StringIO()):
            flow.parse_args([str(DEMO), "--top", "hint_demo", "--out", "o", "--walls",
                             "--walls-seed-width", "bogus"])

    def test_seed_width_follows_seed_one(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp)
            (run / "vpr.crit_path.out").write_text(
                "Circuit successfully routed with a channel width factor of 52.\n")
            fixed = parse("--walls", "--walls-seeds", "3")
            self.assertEqual(flow.seed_width(fixed, run), 52)
            self.assertIsNone(flow.seed_width(parse("--walls", "--walls-seeds", "3",
                                                    "--walls-seed-width", "search"), run))
            self.assertIsNone(flow.seed_width(parse("--walls"), run))
            (run / "vpr.crit_path.out").write_text("nothing\n")
            with self.assertRaises(walls.WallError):
                flow.seed_width(fixed, run)

    def test_usage_errors(self) -> None:
        for extra in (["--walls", "--no-vpr"], ["--walls", "--walls-seeds", "0"],
                      ["--walls", "--walls-paths", "0"], ["--walls", "--target", "lpm"]):
            with self.subTest(extra=extra), mock.patch.dict(os.environ, {"VTR_ROOT": "/vtr"}):
                try:
                    args = flow.parse_args([str(DEMO), "--top", "hint_demo", "--out", "o", *extra])
                except SystemExit:
                    continue
                except flow.UsageError:
                    continue
                with self.assertRaises(flow.UsageError):
                    flow.run_flow(args)


@unittest.skipUnless(ODIN3 and VTR_ROOT, "ODIN3_CLI and VTR_ROOT needed (VPR runs)")
class Runs(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)

    def go(self, *extra: str) -> tuple[int, str]:
        code, _, err = run_main(flow.main, [str(DEMO), "--top", "hint_demo", "--odin3", ODIN3,
                                            "--out", str(self.tmp / "out"), *extra])
        return code, err

    def test_one_run(self) -> None:
        code, err = self.go("--walls")
        self.assertEqual(code, 0, err)
        summary = json.loads((self.tmp / "out" / "summary.json").read_text())
        wall = summary["walls"]["wall"]
        self.assertGreaterEqual(wall["h5"], 1)
        self.assertLessEqual(wall["h1"], wall["h2"])
        self.assertLessEqual(wall["h5"], wall["h10"])
        self.assertEqual(wall["class"], "short" if wall["h5"] <= 3 else
                         ("medium" if wall["h5"] < 10 else "tall"))
        self.assertEqual(summary["walls"]["provenance"]["mapped5"], 1.0)
        self.assertEqual(summary["walls"]["report"]["truncated"], False)
        out = self.tmp / "out" / "walls"
        self.assertTrue((out / "walls.tsv").is_file())
        self.assertNotIn("/home" + "/", (out / "walls.json").read_text())
        rpt = (self.tmp / "out" / "vpr" / "run" / "report_timing.setup.rpt").read_text()
        self.assertEqual(rpt.splitlines()[0].split()[4], str(wall["endpoints"]))

    def test_two_seeds(self) -> None:
        code, err = self.go("--walls", "--walls-seeds", "2")
        self.assertEqual(code, 0, err)
        rec = json.loads((self.tmp / "out" / "walls" / "walls.json").read_text())
        self.assertEqual(rec["seeds"]["runs"], 2)
        self.assertNotIn("balls", rec["seeds"])
        self.assertTrue((self.tmp / "out" / "vpr-seed2" / "vpr" / "run").is_dir())
        self.assert_same_width(self.tmp / "out", rec, "fixed")

    def test_seeds_search_their_own_width(self) -> None:
        code, err = self.go("--walls", "--walls-seeds", "2", "--walls-seed-width", "search")
        self.assertEqual(code, 0, err)
        rec = json.loads((self.tmp / "out" / "walls" / "walls.json").read_text())
        self.assertEqual(rec["channel_width"]["mode"], "search")
        self.assertTrue(all(isinstance(w, int) for w in rec["channel_width"]["per_seed"]))

    def assert_same_width(self, out: Path, rec: dict[str, object], mode: str) -> None:
        """All seeds share one W (recorded in walls.json and read back from each VPR log)."""
        width = rec["channel_width"]
        assert isinstance(width, dict)
        self.assertEqual(width["mode"], mode)
        per_seed = width["per_seed"]
        self.assertEqual(len(per_seed), 2)
        self.assertIsInstance(per_seed[0], int)
        self.assertEqual(len(set(per_seed)), 1, per_seed)
        for run in (out / "vpr" / "run", out / "vpr-seed2" / "vpr" / "run"):
            self.assertEqual(walls_flow.run_width(run), per_seed[0])
        log = (out / "vpr-seed2" / "vpr" / "run" / "vpr.out").read_text()
        self.assertNotIn("Best routing used a channel width factor", log)  # no search

    def test_two_pass_walls_over_hint_seeds(self) -> None:
        code, err = self.go("--two-pass", "--hint-seeds", "2", "--walls")
        self.assertEqual(code, 0, err)
        rec = json.loads((self.tmp / "out" / "pass1" / "walls" / "walls.json").read_text())
        self.assertEqual(rec["seeds"]["runs"], 2)
        self.assertEqual(rec["channel_width"]["mode"], "fixed")
        self.assertEqual(len(set(rec["channel_width"]["per_seed"])), 1)
        self.assertTrue((self.tmp / "out" / "pass2" / "walls" / "walls.json").is_file())


if __name__ == "__main__":
    unittest.main()
