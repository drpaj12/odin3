"""Tests of tools/flow/walls_seeds.py and walls_flow.py: the wall over N runs, rho, balls,
cruciality, and the files of a flow directory (hand-made runs)."""

from __future__ import annotations

import csv
import json
import math
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools" / "flow"))

import walls  # noqa: E402
import walls_flow  # noqa: E402
import walls_seeds as ws  # noqa: E402

from .test_walls import BLIF, NAME_MAP, PATHS, FixtureCase, report_text  # noqa: E402

LUTS = ["a", "b", "c", "d", "e"]  # LUT indexes 0 to 4 in the fixture netlist


class BetaTest(unittest.TestCase):
    def test_betainc_known_values(self) -> None:
        self.assertAlmostEqual(ws.betainc(1.0, 1.0, 0.3), 0.3, places=9)
        self.assertAlmostEqual(ws.betainc(2.5, 2.5, 0.5), 0.5, places=9)
        self.assertAlmostEqual(ws.betainc(1.0, 3.0, 0.5), 1 - 0.5 ** 3, places=9)  # 1-(1-x)^3

    def test_ppf_inverts(self) -> None:
        for p in (0.05, 0.5, 0.95):
            x = ws.beta_ppf(p, 3.5, 7.5)
            self.assertAlmostEqual(ws.betainc(3.5, 7.5, x), p, places=9)

    def test_rho_is_jeffreys_mean(self) -> None:
        self.assertEqual(ws.rho(0, 9), 0.05)  # 0.5 / 10
        self.assertEqual(ws.rho(10, 10), 10.5 / 11)

    def test_interval_and_class(self) -> None:
        lo, hi = ws.interval90(30, 30)  # near-critical in every run
        self.assertGreater(lo, 0.9)
        self.assertLess(hi, 1.0 + 1e-12)
        self.assertEqual(ws.rho_class(30, 30), "hot")
        self.assertEqual(ws.rho_class(0, 100), "cold")
        self.assertEqual(ws.rho_class(0, 30), "uncertain")
        self.assertEqual(ws.rho_class(15, 30), "uncertain")
        self.assertEqual(ws.rho_class(0, 5), "uncertain")  # 5 runs cannot call it cold


class CorrelationTest(unittest.TestCase):
    def test_ranks_and_spearman(self) -> None:
        self.assertEqual(ws.ranks([10, 20, 20, 30]), [1.0, 2.5, 2.5, 4.0])
        self.assertAlmostEqual(ws.spearman([1, 2, 3, 4], [1, 8, 27, 64]) or 0.0, 1.0)
        self.assertAlmostEqual(ws.spearman([1, 2, 3, 4], [4, 3, 2, 1]) or 0.0, -1.0)

    def test_pearson_undefined(self) -> None:
        self.assertIsNone(ws.pearson([1, 1, 1], [1, 2, 3]))
        self.assertIsNone(ws.pearson([1, 2], [1, 2]))


def seed_run(case: FixtureCase, cpd_scale: float, crit: list[int]) -> ws.SeedRun:
    rpt = case.tmp / "r.rpt"
    rpt.write_text(report_text(PATHS))
    wall = walls.measure(walls.read_setup_report(rpt, case.net.index), 10.0 * cpd_scale,
                         walls.Namer(None))
    return ws.SeedRun(wall, crit)


class SeedsTest(FixtureCase):
    def runs(self, n: int) -> list[ws.SeedRun]:
        """n runs; LUT 0 (a) follows the CPD, LUT 1 (b) is flat, LUT 4 (e) never has slack."""
        out = []
        for k in range(n):
            scale = 1.0 + 0.01 * k
            # delay of a = crit x CPD must move with the CPD: crit constant 900
            out.append(seed_run(self, scale, [900, 500, 100 + 10 * k, 850 if k % 2 else 100, -1]))
        return out

    def test_cruciality_known(self) -> None:
        runs = self.runs(12)
        cruc = ws.cruciality(runs, 5)
        self.assertAlmostEqual(cruc[0] or 0.0, 1.0)  # crit constant, delay = 0.9 CPD
        self.assertAlmostEqual(cruc[1] or 0.0, 1.0)
        self.assertIsNotNone(cruc[2])
        self.assertIsNone(cruc[4])  # no value in any run

    def test_cruciality_needs_ten_runs(self) -> None:
        self.assertEqual(ws.cruciality(self.runs(9), 5), [None] * 5)

    def test_lut_stats(self) -> None:
        runs = self.runs(12)
        st = ws.lut_stats(runs, self.net, walls.lut_adjacency(self.net))
        self.assertEqual(st.s_n, [12, 0, 0, 6, 0])  # crit >= 800: a always, d in odd runs
        self.assertEqual(st.s_c, [12, 12, 0, 0, 0])  # the worst path of every run is a, b
        self.assertAlmostEqual(st.rho_n[0], 12.5 / 13)
        self.assertAlmostEqual(st.rho_c[2], 0.5 / 13)
        # rho_N >= 0.20 for a (0.96) and d (6.5 / 13 = 0.5): two balls, the nets join a to b, not d
        self.assertEqual(sorted(len(b) for b in st.balls), [1, 1])
        self.assertEqual(st.ball_of.keys(), {0, 3})
        self.assertEqual(st.core, {0, 1, 2, 3})  # on the 5 % wall in every run (a, b, c, d)

    def test_ball_follows_nets(self) -> None:
        runs = [seed_run(self, 1.0, [900, 900, 100, 100, 100]) for _ in range(10)]
        st = ws.lut_stats(runs, self.net, walls.lut_adjacency(self.net))
        self.assertEqual(st.balls, [[0, 1]])  # a feeds b: one ball of two LUTs

    def test_wall_ball_ties(self) -> None:
        runs = [seed_run(self, 1.0, [900, 900, 100, 100, 100]) for _ in range(10)]
        st = ws.lut_stats(runs, self.net, walls.lut_adjacency(self.net))
        ties = ws.wall_ball_ties(runs, st)
        # the 5 % wall holds a, b, c, d; the ball is a, b
        self.assertEqual(ties["wall_luts_in_ball5"]["median"], 0.5)
        self.assertEqual(ties["ball_luts_on_wall5"]["median"], 1.0)
        self.assertEqual(ties["wall_balls5"]["median"], 1)
        self.assertEqual(ties["wall_paths_in_ball5"]["median"], 2 / 3)  # d is outside the ball
        self.assertEqual(ties["core5"], {"luts": 4, "in_ball": 2, "balls": 1,
                                         "share_of_ball_luts": 1.0})

    def test_wall_over_seeds(self) -> None:
        wall = ws.wall_over_seeds(self.runs(4))
        self.assertEqual(wall["h5"], {"median": 3, "min": 3, "max": 3})
        self.assertEqual(wall["class"], "short")
        self.assertEqual(wall["words5"], {"median": 1, "min": 1, "max": 1})  # a spread, not a list
        self.assertEqual(wall["word_freq5"][0]["runs"], 4)
        self.assertEqual(wall["word_freq5"][0]["share"], 1.0)
        self.assertEqual(wall["word_freq5"][0]["endpoints_median"], 3)
        self.assertEqual(wall["worst_word"]["share"], 1.0)
        self.assertEqual(wall["cpd_ns"]["min"], 10.0)

    def test_seeds_needed_has_no_study_figures(self) -> None:
        self.assertNotIn("%", " ".join(ws.SEEDS_NEEDED.values()))
        self.assertNotIn("of 4", " ".join(ws.SEEDS_NEEDED.values()))

    def test_all_nolut_wall_through_the_seeds_code(self) -> None:
        paths: list[tuple[str, str, float, list[str]]] = [
            (f"r[{i}].D[0]", "s", 1.0 + 0.1 * i, []) for i in range(4)]
        rpt = self.tmp / "nolut.rpt"
        rpt.write_text(report_text(paths))
        runs = []
        for _ in range(12):
            wall = walls.measure(walls.read_setup_report(rpt, self.net.index), 10.0,
                                 walls.Namer(None))
            runs.append(ws.SeedRun(wall, [-1] * 5))
        rec, st = ws.seeds_record(runs, self.net, walls.lut_adjacency(self.net))
        assert st is not None
        self.assertEqual(rec["wall"]["break5"], {"median": 0, "min": 0, "max": 0})
        self.assertEqual(rec["balls"]["count"], 0)
        rows = ws.lut_rows(self.net, st, walls.Namer(None), 12)
        self.assertEqual(len(rows), 5)
        self.assertEqual({r[-1] for r in rows}, {"0"})  # no core

    def test_seeds_record_few_runs(self) -> None:
        rec, st = ws.seeds_record(self.runs(4), self.net, walls.lut_adjacency(self.net))
        self.assertIsNone(st)
        self.assertNotIn("balls", rec)
        self.assertIn("at least 10", rec["notes"][0])
        self.assertIn("balls", rec["seeds_needed"])

    def test_seeds_record_many_runs(self) -> None:
        rec, st = ws.seeds_record(self.runs(12), self.net, walls.lut_adjacency(self.net))
        self.assertIsNotNone(st)
        self.assertEqual(rec["balls"]["count"], 2)
        self.assertIn("20 runs", rec["notes"][0])
        self.assertEqual(rec["cruciality"]["defined"], 4)

    def test_lut_rows(self) -> None:
        runs = self.runs(12)
        st = ws.lut_stats(runs, self.net, walls.lut_adjacency(self.net))
        rows = ws.lut_rows(self.net, st, walls.Namer(None), 12)
        self.assertEqual(len(rows), 5)
        self.assertEqual(len(rows[0]), len(ws.LUT_HEADER))
        self.assertEqual(rows[0][0], "a")
        self.assertEqual(rows[0][-1], "1")  # core


def make_run_dir(root: Path, name: str, cpd: float, scale: float) -> Path:
    """A VPR run directory: the setup report, the final CPD line and a net timing report in which
    every LUT has slack 1 ns (in the worst-slack sense) except a, which is the worst pin."""
    d = root / name
    d.mkdir()
    (d / "report_timing.setup.rpt").write_text(report_text(PATHS))
    (d / "vpr.out").write_text(f"Final critical path delay (least slack): {cpd} ns, Fmax: 1 MHz\n")
    with (d / "report_net_timing.csv").open("w", newline="") as fh:
        out = csv.writer(fh)
        out.writerow(["net_name", "src_pin_name", "src_pin_slack", "sinks"])
        out.writerow(["n", "a.out[0]", "0", f"b.in[0],{1e-9 * scale},0;c.in[0],2e-9,0"])
    return d


class FlowFilesTest(FixtureCase):
    def test_one_run(self) -> None:
        run = make_run_dir(self.tmp, "run", 10.0, 1.0)
        nmap = self.tmp / "top.blif.names"
        nmap.write_text(NAME_MAP)
        rec = walls_flow.run_walls(self.tmp / "out", self.blif, nmap, [run])
        self.assertEqual(rec["wall"]["h5"], 3)
        self.assertEqual(rec["label"], "single run")
        self.assertEqual(rec["connection_wall"]["c10"], 2)  # sink slacks 1 and 2 ns; 10 % = 1 ns
        self.assertEqual(rec["connection_wall"]["c1"], 1)
        self.assertNotIn("seeds", rec)
        wdir = self.tmp / "out" / "walls"
        self.assertEqual(json.loads((wdir / "walls.json").read_text())["wall"]["h10"], 4)
        lines = (wdir / "walls.tsv").read_text().splitlines()
        self.assertEqual(lines[0].split("\t"), list(walls.WORDS_HEADER))
        self.assertEqual(lines[1].split("\t")[0], "reg:reg")
        self.assertFalse((wdir / "luts.tsv").exists())
        self.assertIn("walls/endpoints.tsv", rec["files"])
        self.assertIn("walls/trunk.tsv", rec["files"])
        ends = [ln.split("\t") for ln in (wdir / "endpoints.tsv").read_text().splitlines()]
        self.assertEqual(ends[0], list(walls.ENDPOINTS_HEADER))
        self.assertEqual(len(ends) - 1, rec["wall"]["h10"])
        col = {h: i for i, h in enumerate(ends[0])}
        self.assertEqual(sum(r[col["in5"]] == "1" for r in ends[1:]), rec["wall"]["h5"])
        by_word: dict[str, int] = {}
        for r in ends[1:]:
            if r[col["in5"]] == "1":
                by_word[r[col["word"]]] = by_word.get(r[col["word"]], 0) + 1
        tsv = [ln.split("\t") for ln in (wdir / "walls.tsv").read_text().splitlines()[1:]]
        self.assertEqual(by_word, {r[0]: int(r[3]) for r in tsv if int(r[3])})
        trunk = [ln.split("\t") for ln in (wdir / "trunk.tsv").read_text().splitlines()]
        self.assertEqual(trunk[0], list(walls.TRUNK_HEADER))
        top5 = next(r for r in trunk[1:] if r[0] == "5" and r[1] == "1")
        self.assertAlmostEqual(float(top5[6]), rec["ties"]["trunk5"], places=3)
        self.assertEqual(sum(r[8] == "1" for r in trunk[1:] if r[0] == "5"), rec["ties"]["break5"])
        self.assertEqual(rec["ties"]["trunk5_luts"][0]["atom"], top5[2])
        self.assertEqual(len(rec["ties"]["trunk2_luts"]), 3)
        self.assertEqual(json.loads((wdir / "walls.json").read_text())["ties"]["trunk5_luts"],
                         rec["ties"]["trunk5_luts"])
        self.assertEqual(walls_flow.summary_of(rec)["ties"]["trunk2_luts"],
                         rec["ties"]["trunk2_luts"])

    def test_twelve_runs_write_the_lut_file(self) -> None:
        runs = [make_run_dir(self.tmp, f"s{k}", 10.0 + 0.1 * k, 1.0 + k) for k in range(12)]
        nmap = self.tmp / "top.blif.names"
        nmap.write_text(NAME_MAP)
        rec = walls_flow.run_walls(self.tmp / "out", self.blif, nmap, runs)
        self.assertEqual(rec["seeds"]["runs"], 12)
        wdir = self.tmp / "out" / "walls"
        rows = [ln.split("\t") for ln in (wdir / "luts.tsv").read_text().splitlines()]
        self.assertEqual(rows[0], list(ws.LUT_HEADER))
        self.assertEqual(len(rows), 6)
        self.assertTrue((wdir / "words-seeds.tsv").is_file())
        self.assertIn("walls/luts.tsv", rec["files"])

    def test_failed_seeds_are_recorded_and_left_out(self) -> None:
        runs = [make_run_dir(self.tmp, f"s{k}", 10.0, 1.0) for k in range(3)]
        failed = [{"seed": 4, "W": 40, "reason": "did not route at W=40"}]
        rec = walls_flow.run_walls(self.tmp / "out", self.blif, None, runs, 200000, "fixed",
                                   failed)
        self.assertEqual(rec["seeds"]["runs"], 3)  # routed seeds only
        self.assertEqual((rec["seeds_requested"], rec["seeds_routed"]), (4, 3))
        self.assertEqual(rec["failed_seeds"], failed)
        self.assertIn("3 seeds that routed, of 4 requested", rec["seeds"]["notes"][0])
        self.assertEqual(walls_flow.summary_of(rec)["failed_seeds"], failed)
        # seed 1 alone routed: a single wall, the failures recorded, no seeds block
        one = walls_flow.run_walls(self.tmp / "out1", self.blif, None, runs[:1], 200000, "fixed",
                                   failed)
        self.assertNotIn("seeds", one)
        self.assertEqual(one["failed_seeds"], failed)
        self.assertEqual(one["channel_width"]["mode"], "fixed")

    def test_paths_requested_is_what_vpr_gets(self) -> None:
        run = make_run_dir(self.tmp, "run", 10.0, 1.0)
        rec = walls_flow.run_walls(self.tmp / "out", self.blif, None, [run], 5)
        self.assertEqual(rec["report"]["paths_requested"], walls.VPR_DEFAULT_PATHS)
        self.assertFalse(rec["report"]["truncated"])  # 5 paths in the report, 100 asked for
        self.assertIsNone(rec["provenance"]["mapped5"])  # no name map given

    def test_channel_width_per_seed_is_recorded(self) -> None:
        runs = [make_run_dir(self.tmp, f"s{k}", 10.0, 1.0) for k in range(3)]
        for k, run in enumerate(runs):
            (run / "vpr.crit_path.out").write_text(
                "Circuit successfully routed with a channel width factor of 40.\n"
                if k < 2 else "no route line\n")
        rec = walls_flow.run_walls(self.tmp / "out", self.blif, None, runs, width_mode="fixed")
        self.assertEqual(rec["channel_width"], {"mode": "fixed", "per_seed": [40, 40, None]})
        stored = json.loads((self.tmp / "out" / "walls" / "walls.json").read_text())
        self.assertEqual(stored["channel_width"]["per_seed"], [40, 40, None])
        one = walls_flow.run_walls(self.tmp / "out1", self.blif, None, runs[:1])
        self.assertEqual(one["channel_width"], {"mode": "single run", "per_seed": [40]})
        self.assertEqual(walls_flow.summary_of(rec)["channel_width"]["mode"], "fixed")

    def test_run_width_reads_the_last_routed_line(self) -> None:
        run = self.tmp / "w"
        run.mkdir()
        self.assertIsNone(walls_flow.run_width(run))
        (run / "vpr.crit_path.out").write_text(
            "Circuit successfully routed with a channel width factor of 106.\n"
            "Circuit successfully routed with a channel width factor of 82.\n")
        self.assertEqual(walls_flow.run_width(run), 82)
        (run / "vpr.crit_path.out").write_text("none\n")  # fixed-width run: line is in vpr.out
        (run / "vpr.out").write_text(
            "Circuit successfully routed with a channel width factor of 50.\n")
        self.assertEqual(walls_flow.run_width(run), 50)

    def test_missing_report_is_an_error(self) -> None:
        empty = self.tmp / "empty"
        empty.mkdir()
        with self.assertRaises(walls.WallError):
            walls_flow.run_walls(self.tmp / "out", self.blif, None, [empty])

    def test_missing_cpd_is_an_error(self) -> None:
        run = make_run_dir(self.tmp, "run", 10.0, 1.0)
        (run / "vpr.out").write_text("nothing\n")
        with self.assertRaises(walls.WallError):
            walls_flow.run_walls(self.tmp / "out", self.blif, None, [run])

    def test_crit_from_net_timing(self) -> None:
        run = make_run_dir(self.tmp, "run", 10.0, 1.0)
        levels = ws.crit_permille(run / "report_net_timing.csv", 10.0, self.net)
        # worst pin slack 0 (a); b at 1 ns -> 1 - 1/10 = 0.9; c at 2 ns -> 0.8; the rest -1
        self.assertEqual(levels, [1000, 900, 800, -1, -1])
        self.assertTrue(math.isfinite(sum(levels)))
        self.assertEqual(BLIF.count(".names"), 6)


if __name__ == "__main__":
    unittest.main()
