"""Tests of tools/flow/walls.py: the slack wall of one routed run, from hand-made reports."""

from __future__ import annotations

import csv
import gzip
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools" / "flow"))

import name_map_v2  # noqa: E402
import walls  # noqa: E402

BLIF = """.model top
.inputs i0 i1 i2
.outputs o
.names i0 i1 a
11 1
.names a i2 b
11 1
.names i0 i2 c
11 1
.names i1 i2 d
11 1
.names i0 i1 e
11 1
.names i0 buf
1 1
.end
"""

# endpoint, startpoint, slack (ns), LUT atoms in path order. CPD is 10 ns, the least slack 0.5.
PATHS = [
    ("reg[0].D[0]", "s0", 0.5, ["a", "b"]),
    ("reg[1].D[0]", "s1", 0.7, ["a", "c"]),
    ("reg[2].D[0]", "s2", 1.0, ["d"]),
    ("x1.D[0]", "s3", 1.2, ["e", "b"]),
    ("x2.D[0]", "s4", 3.0, ["e"]),
]


def report_text(paths: list[tuple[str, str, float, list[str]]], header: int | None = None) -> str:
    out = []
    if header is not None:
        out.append(f"#Timing report of worst {header} path(s)\n")
    for n, (end, start, slack, luts) in enumerate(paths, 1):
        out += [f"#Path {n}", f"Startpoint: {start}.Q[0] (.latch)", f"Endpoint  : {end} (.latch)",
                "Point                                  Incr      Path"]
        out.append("clock clk (rise edge)                  0.000     0.000")
        for atom in luts:
            out.append(f"{atom}.in[0] (.names)                 0.100     0.100")
            out.append(f"{atom}.out[0] (.names)                0.200     0.300")
        out += ["buf.in[0] (.names)                     0.100     0.400",
                "data arrival time                                0.400", "",
                f"slack (MET)                                   {slack:.3f}", ""]
    return "\n".join(out) + "\n"


NAME_MAP = (
    "# odin3-names 2 hash=sha256 width=11 prov=1 ast=refs\n"
    "F\t1\tfoo.v\n"
    "O\ttop\tnet\tha\ttop/a\ttop\tfoo.v\t12\tr1\tstatement\n"
    "O\ttop\tnet\thb\ttop/b\ttop\tfoo.v\t12\tr1\tstatement\n"
    "R\tr1\tS\tstatement\torigin\tt0.x\t\tf1:12.1-12.9\t\thier=top\n"
)


def write_gz(path: Path, text: str) -> None:
    with gzip.open(path, "wt") as fh:
        fh.write(text)


class FixtureCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.blif = self.tmp / "top.blif"
        self.blif.write_text(BLIF)
        self.net = walls.read_netlist(self.blif)

    def run_of(self, paths: list[tuple[str, str, float, list[str]]] = PATHS,
               header: int | None = None, namer: walls.Namer | None = None,
               text: str | None = None) -> walls.RunWall:
        rpt = self.tmp / "report_timing.setup.rpt"
        rpt.write_text(text if text is not None else report_text(paths, header))
        return walls.measure(walls.read_setup_report(rpt, self.net.index), 10.0,
                             namer or walls.Namer(None), 200000)


class NetlistTest(FixtureCase):
    def test_luts_are_names_with_two_inputs(self) -> None:
        self.assertEqual(self.net.luts, ["a", "b", "c", "d", "e"])  # buf has one input

    def test_adjacency(self) -> None:
        adj = walls.lut_adjacency(self.net)
        ia, ib = self.net.index["a"], self.net.index["b"]
        self.assertEqual(adj[ia], {ib})
        self.assertEqual(adj[ib], {ia})
        self.assertEqual(adj[self.net.index["e"]], set())


class MeasureTest(FixtureCase):
    def test_heights_shape_class(self) -> None:
        run = self.run_of()
        self.assertEqual((run.h[1], run.h[2], run.h[5], run.h[10]), (1, 2, 3, 4))
        self.assertEqual(run.endpoints, 5)
        self.assertEqual(run.pw[5], 3)
        self.assertEqual(run.d10, 10.0)  # fewer than 10 endpoints inside 10 %
        self.assertEqual(run.klass, "short")
        rec = run.record()
        self.assertEqual(rec["wall"]["share5"], 3 / 5)
        self.assertEqual(rec["label"], "single run")

    def test_d10_is_distance_of_tenth_endpoint(self) -> None:
        paths = [(f"r[{i}].D[0]", "s", 1.0 + 0.1 * i, ["a"]) for i in range(12)]
        run = self.run_of(paths)  # relative slack of endpoint i: i %, the tenth is index 9
        self.assertAlmostEqual(run.d10, 9.0)
        self.assertEqual(run.h[10], 11)

    def test_words(self) -> None:
        run = self.run_of()
        self.assertEqual(len(run.words[5]), 1)  # reg[0..2] are one word "reg"
        self.assertEqual(run.bits_per_word(5), 3.0)
        self.assertEqual(run.max_bits(5), 3)
        self.assertEqual(run.bit_symmetric(5), 1.0)
        self.assertEqual(run.worst_word, "reg:reg")
        self.assertEqual(len(run.words[10]), 2)  # x1 is an unmapped word of its own
        self.assertIsNone(run.mapped[5])  # no name map: nothing was looked up
        self.assertIsNone(run.record()["provenance"]["mapped5"])
        with_map = self.run_of(namer=walls.Namer(name_map_v2.parse_name_map(NAME_MAP.encode())))
        self.assertEqual(with_map.mapped[5], 1.0)  # a kept name base[idx] is mapped
        self.assertEqual(with_map.mapped[10], 0.75)

    def test_trunk_and_break(self) -> None:
        run = self.run_of()
        self.assertEqual(run.trunk[2], 1.0)  # both 2 % paths run through a
        self.assertEqual(run.brk[2], 1)
        self.assertAlmostEqual(run.trunk[5] or 0.0, 2 / 3)
        self.assertEqual(run.brk[5], 2)  # a, and d
        self.assertEqual(run.nolut[5], 0)
        self.assertEqual(run.record()["ties"]["break_ratio5"], 2 / 3)

    def test_removal_gain(self) -> None:
        run = self.run_of()  # worst path has a, b; the first path with neither is d at 5 %
        self.assertAlmostEqual(run.removal_gain_pct or 0.0, 5.0)

    def test_removal_gain_tie_reads_zero_with_a_note(self) -> None:
        tie = self.run_of([("reg[0].D[0]", "s0", 0.5, ["a"]), ("reg[1].D[0]", "s1", 0.5, ["d"]),
                           ("reg[2].D[0]", "s2", 2.0, ["c"])])
        head = tie.record()["headroom"]
        self.assertEqual(head["removal_gain_pct"], 0.0)
        self.assertIn("same slack", head["removal_gain_note"])
        self.assertNotIn("removal_gain_note", self.run_of().record()["headroom"])
        nolut = self.run_of([("reg[0].D[0]", "s0", 0.5, []), ("reg[1].D[0]", "s1", 2.0, ["a"])])
        self.assertEqual(nolut.record()["headroom"]["removal_gain_pct"], 0.0)

    def test_clocks_are_counted(self) -> None:
        one = self.run_of()
        self.assertEqual(one.clocks, None)  # the plain fixture names no clock
        text = report_text(PATHS).replace("(.latch)", "(.latch clocked by clk)")
        rep = self.run_of(text=text).record()["report"]
        self.assertEqual((rep["clocks"], rep["multi_clock"]), (1, False))
        two = text.replace("Startpoint: s0.Q[0] (.latch clocked by clk)",
                           "Startpoint: s0.Q[0] (.latch clocked by clk2)")
        rep = self.run_of(text=two).record()["report"]
        self.assertEqual((rep["clocks"], rep["multi_clock"]), (2, True))
        self.assertIn("all clock domains", rep["multi_clock_note"])

    def test_headroom_record(self) -> None:
        head = self.run_of().record()["headroom"]
        self.assertEqual(head["gain2"], {"E": 2, "W": 1, "B": 1})
        self.assertEqual(head["gain5"], {"E": 3, "W": 1, "B": 2})

    def test_path_without_lut_is_counted_not_cut(self) -> None:
        paths = [*PATHS[:2], ("reg[3].D[0]", "s", 0.8, [])]
        run = self.run_of(paths)
        self.assertEqual(run.nolut[5], 1)
        self.assertEqual(run.brk[5], 1)

    def test_truncated_report(self) -> None:
        run = self.run_of()  # 5 paths, 200000 requested
        self.assertFalse(run.truncated)
        rpt = self.tmp / "report_timing.setup.rpt"
        rpt.write_text(report_text(PATHS, 5))
        cut = walls.measure(walls.read_setup_report(rpt, self.net.index), 10.0,
                            walls.Namer(None), 5)
        self.assertTrue(cut.truncated)
        self.assertEqual(cut.saturated, [])  # the last path is 25 % behind
        near = walls.measure(walls.read_setup_report(rpt, self.net.index), 100.0,
                             walls.Namer(None), 5)
        self.assertEqual(near.saturated, [5, 10])  # the last path is 2.5 % behind
        self.assertFalse(walls.measure(walls.read_setup_report(rpt, self.net.index), 10.0,
                                       walls.Namer(None), 50).truncated)

    def test_several_paths_to_one_endpoint(self) -> None:
        paths = [*PATHS[:2], ("reg[0].D[0]", "s9", 0.9, ["c"])]
        run = self.run_of(paths)
        self.assertEqual(run.h[5], 2)  # endpoints, not paths
        self.assertEqual(run.pw[5], 3)

    def test_empty_report_is_an_error(self) -> None:
        rpt = self.tmp / "empty.rpt"
        rpt.write_text("nothing here\n")
        with self.assertRaises(walls.WallError):
            walls.read_setup_report(rpt, self.net.index)

    def test_gz_report(self) -> None:
        rpt = self.tmp / "r.rpt.gz"
        write_gz(rpt, report_text(PATHS))
        self.assertEqual(len(walls.read_setup_report(rpt, self.net.index).paths), 5)


class CutTest(unittest.TestCase):
    def test_chain_and_parallel(self) -> None:
        self.assertEqual(walls.min_vertex_cut([(0, 1, 2)])[0], 1)
        self.assertEqual(walls.min_vertex_cut([(0,), (1,), (2,)])[0], 3)
        self.assertEqual(walls.min_vertex_cut([(0, 3), (1, 3), (2, 3)])[0], 1)

    def test_empty(self) -> None:
        self.assertEqual(walls.min_vertex_cut([]), (0, 0, 0))
        self.assertEqual(walls.min_vertex_cut([(), ()]), (0, 2, 0))

    def test_exact_cut_and_greedy_differ(self) -> None:
        # The union graph has the cycle 2 -> 0 -> 1 -> 2, so it connects paths the report never
        # lists; the fewest LUTs that cut it is 2, while the greedy hitting set of the three
        # listed paths is 1 (the LUT 0 is on all of them).
        paths = [(2, 0, 1), (1, 2, 0), (2, 0)]
        self.assertEqual(walls.min_vertex_cut(paths)[0], 2)
        self.assertEqual(walls.greedy_cut(paths), 1)

    def test_greedy_can_be_worse_than_the_cut_bound_here_too(self) -> None:
        paths = [(1, 4, 0), (0, 5), (5,), (0, 3, 1)]
        self.assertEqual(walls.min_vertex_cut(paths)[0], 3)
        self.assertEqual(walls.greedy_cut(paths), 2)

    def test_trunk(self) -> None:
        self.assertEqual(walls.trunk_share([(0, 1), (0, 2), (3,), ()]), 2 / 3)
        self.assertIsNone(walls.trunk_share([(), ()]))


class NamerTest(unittest.TestCase):
    def test_statement_word_from_the_map(self) -> None:
        nm = name_map_v2.parse_name_map(NAME_MAP.encode())
        namer = walls.Namer(nm)
        word = namer.word("ha.D[0]")
        self.assertEqual((word.key, word.label, word.mapped), ("stmt:foo.v:12", "foo.v:12", True))
        self.assertEqual(namer.word("hb.D[0]").key, word.key)  # same statement, one word
        self.assertEqual(namer.word("out:q[3].outpad[0]").key, "out:q")
        self.assertFalse(namer.word("zz.D[0]").mapped)
        self.assertEqual(namer.lut_name("ha"), ("top/a", "foo.v:12"))


class ConnectionTest(unittest.TestCase):
    def test_connection_wall(self) -> None:
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "net.csv"
            with path.open("w", newline="") as fh:
                out = csv.writer(fh)
                out.writerow(["net_name", "src_pin_name", "src_pin_slack", "sinks"])
                out.writerow(["n1", "a.out[0]", "1.0e-9",
                              "p.in[0],5.0e-10,1e-10;q.in[0],6.0e-10,1e-10"])
            # sinks: p.in[0] at 0.5 ns, q.in[0] at 0.6 ns; CPD 10 ns: 1 % is 0.1 ns
            wall = walls.connection_wall_cpd(path, 10.0)
            self.assertEqual(wall[1], 2)
            self.assertEqual(wall[10], 2)


class StatsTest(unittest.TestCase):
    def test_class(self) -> None:
        self.assertEqual([walls.wall_class(h) for h in (2, 3, 3.5, 4, 9.5, 10)],
                         ["short", "short", "short", "medium", "medium", "tall"])

    def test_spread(self) -> None:
        self.assertEqual(walls.spread([1, 3, None, 2]), {"median": 2, "min": 1, "max": 3})
        self.assertEqual(walls.spread([None]), {"median": None, "min": None, "max": None})


class WordsFileTest(FixtureCase):
    def test_rows(self) -> None:
        rows = walls.words_rows(self.run_of())
        self.assertEqual(rows[0][0], "reg:reg")
        self.assertEqual(rows[0][2:5], ("2", "3", "3"))
        self.assertEqual(rows[0][5], "4")  # a, b, c, d
        self.assertEqual(rows[1][0], "u:x1")


if __name__ == "__main__":
    unittest.main()
