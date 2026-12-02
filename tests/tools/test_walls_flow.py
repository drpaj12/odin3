"""`odin3-flow --walls`: the options, and runs on one micro design. The runs need ODIN3_CLI and
VTR_ROOT (CTest python_tools); the option tests need neither."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import odin3_flow as flow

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

    def test_two_pass_walls_over_hint_seeds(self) -> None:
        code, err = self.go("--two-pass", "--hint-seeds", "2", "--walls")
        self.assertEqual(code, 0, err)
        rec = json.loads((self.tmp / "out" / "pass1" / "walls" / "walls.json").read_text())
        self.assertEqual(rec["seeds"]["runs"], 2)
        self.assertTrue((self.tmp / "out" / "pass2" / "walls" / "walls.json").is_file())


if __name__ == "__main__":
    unittest.main()
