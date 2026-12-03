"""`odin3-flow --walls`: the options, and runs on one micro design. The runs need ODIN3_CLI and
VTR_ROOT (CTest python_tools); the option tests need neither."""

from __future__ import annotations

import contextlib
import dataclasses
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
from .test_walls import BLIF, NAME_MAP
from .test_walls_seeds import make_run_dir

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

    def test_warnings_for_options_that_do_nothing(self) -> None:
        def warned(*extra: str) -> list[str]:
            return flow.walls_warnings(parse(*extra))

        self.assertEqual(warned("--walls"), [])
        self.assertIn("--walls-seeds is ignored without --walls", warned("--walls-seeds", "3")[0])
        self.assertIn("--walls-paths is ignored without --walls", warned("--walls-paths", "9")[0])
        two = warned("--walls", "--walls-seeds", "3", "--two-pass", "--hint-seeds", "4")
        self.assertIn("--hint-seeds (4)", two[0])
        legacy = warned("--walls", "--timing-attr", "--timing-legacy")
        self.assertIn("--timing-legacy has no name map", legacy[0])
        self.assertIn("--prov-level 0 has no name map", warned("--walls", "--prov-level", "0")[0])

    def test_walls_step_skips_a_seed_that_does_not_route(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            blif = root / "top.blif"
            blif.write_text(BLIF)
            blif.with_name("top.blif.names").write_text(NAME_MAP)
            run1 = make_run_dir(root, "run1", 10.0, 1.0)
            (run1 / "vpr.crit_path.out").write_text(
                "Circuit successfully routed with a channel width factor of 40.\n")
            run3 = make_run_dir(root, "run3", 10.0, 1.0)
            args = dataclasses.replace(parse("--walls", "--walls-seeds", "3"),
                                            out=root / "out")
            seen: list[int | None] = []

            def seed_run(a: flow.FlowArgs, b: Path, job: Path, width: int | None = None
                         ) -> tuple[Path | None, float | None]:
                seen.append(width)
                return (None, None) if a.vpr_seed == 2 else (run3, 10.0)

            result = flow.FlowResult(True, vpr_run_dir=run1)
            err = io.StringIO()
            with mock.patch.object(flow, "vpr_seed_run", seed_run), \
                    contextlib.redirect_stderr(err):
                flow.walls_step(args, blif, result)
            self.assertTrue(result.steps[-1].ok, result.steps[-1].log.read_text())
            self.assertEqual(seen, [40, 40])
            walls_summary = result.summary["walls"]
            assert isinstance(walls_summary, dict)
            self.assertEqual(walls_summary["failed_seeds"],
                             [{"seed": 2, "W": 40, "reason": "did not route at W=40"}])
            self.assertEqual(walls_summary["seeds"]["runs"], 2)
            self.assertEqual(walls_summary["seeds_requested"], 3)
            self.assertIn("WARNING", err.getvalue())

    def test_walls_step_fails_only_without_seed_one(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            blif = root / "top.blif"
            blif.write_text(BLIF)
            args = dataclasses.replace(parse("--walls"), out=root / "out")
            result = flow.FlowResult(True, vpr_run_dir=None)
            flow.walls_step(args, blif, result)
            self.assertFalse(result.steps[-1].ok)

    def test_walls_step_warns_without_a_name_map(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            blif = root / "top.blif"
            blif.write_text(BLIF)
            run1 = make_run_dir(root, "run1", 10.0, 1.0)
            args = dataclasses.replace(parse("--walls"), out=root / "out")
            result = flow.FlowResult(True, vpr_run_dir=run1)
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                flow.walls_step(args, blif, result)
            self.assertTrue(result.steps[-1].ok)
            self.assertIn("no name map", err.getvalue())
            walls_summary = result.summary["walls"]
            assert isinstance(walls_summary, dict)
            self.assertFalse(walls_summary["name_map"])
            self.assertIsNone(walls_summary["provenance"]["mapped5"])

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
        self.assert_endpoints_and_trunk(out, summary["walls"])
        self.assertNotIn("/home" + "/", (out / "walls.json").read_text())
        rpt = (self.tmp / "out" / "vpr" / "run" / "report_timing.setup.rpt").read_text()
        self.assertEqual(rpt.splitlines()[0].split()[4], str(wall["endpoints"]))

    def assert_endpoints_and_trunk(self, out: Path, rec: dict[str, object]) -> None:
        """endpoints.tsv and trunk.tsv exist and agree with walls.tsv and the summary."""
        rows = [ln.split("\t") for ln in (out / "endpoints.tsv").read_text().splitlines()]
        col = {h: i for i, h in enumerate(rows[0])}
        wall, ties = rec["wall"], rec["ties"]
        assert isinstance(wall, dict) and isinstance(ties, dict)
        self.assertEqual(len(rows) - 1, wall["h10"])
        for x in (1, 2, 5, 10):
            self.assertEqual(sum(r[col[f"in{x}"]] == "1" for r in rows[1:]), wall[f"h{x}"])
        count: dict[str, int] = {}
        for r in rows[1:]:
            if r[col["in5"]] == "1":
                count[r[col["word"]]] = count.get(r[col["word"]], 0) + 1
        tsv = [ln.split("\t") for ln in (out / "walls.tsv").read_text().splitlines()[1:]]
        self.assertEqual(count, {r[0]: int(r[3]) for r in tsv if int(r[3])})
        trunk = [ln.split("\t") for ln in (out / "trunk.tsv").read_text().splitlines()]
        self.assertEqual(trunk[0], list(walls.TRUNK_HEADER))
        first = next(r for r in trunk[1:] if r[0] == "5" and r[1] == "1")
        self.assertAlmostEqual(float(first[6]), ties["trunk5"], places=3)
        self.assertEqual(ties["trunk5_luts"][0]["atom"], first[2])
        cut = sum(r[8] == "1" for r in trunk[1:] if r[0] == "5")
        self.assertLessEqual(cut, ties["break5"])  # the file keeps the top 20 LUTs only

    def test_two_seeds(self) -> None:
        code, err = self.go("--walls", "--walls-seeds", "2")
        self.assertEqual(code, 0, err)
        rec = json.loads((self.tmp / "out" / "walls" / "walls.json").read_text())
        self.assertEqual(rec["seeds"]["runs"], 2)
        self.assertNotIn("balls", rec["seeds"])
        self.assertTrue((self.tmp / "out" / "vpr-seed2" / "vpr" / "run").is_dir())
        self.assert_same_width(self.tmp / "out", rec, "fixed")

    def test_ten_seeds_give_balls_and_the_word_spread(self) -> None:
        code, err = self.go("--walls", "--walls-seeds", "10")
        self.assertEqual(code, 0, err)
        rec = json.loads((self.tmp / "out" / "walls" / "walls.json").read_text())
        wall = rec["seeds"]["wall"]
        self.assertEqual(rec["seeds"]["runs"], 10)
        self.assertEqual(set(wall["words5"]), {"median", "min", "max"})
        self.assertIsInstance(wall["word_freq5"], list)
        self.assertIn("balls", rec["seeds"])
        self.assertTrue((self.tmp / "out" / "walls" / "luts.tsv").is_file())
        self.assertNotIn("failed_seeds", rec)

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
