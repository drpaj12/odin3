"""Tests for tools/flow/odin3_flow.py (7.3 Tasks 1 to 3, spec 7 section 2.1): the vtr target without
VPR, the lpm target, the step and exit-code contract, the VPR summary and --analysis.

The tests that run odin3 need ODIN3_CLI (CTest python_tools); none needs VTR."""

from __future__ import annotations

import dataclasses
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import lpm_check

import odin3_flow as flow
import odin3_graph
import qor_legs
import qor_parse

from .helpers import run_main

ROOT = Path(__file__).resolve().parents[2]
ODIN3 = os.environ.get("ODIN3_CLI", "")
DFF = ROOT / "tests" / "micro" / "verilog" / "micro" / "bm_DL_logic_w_Dff.v"
LPM_MICRO = ROOT / "tests" / "lpm" / "lpm_add_sub.v"
VPR_FIXTURE = Path(__file__).resolve().parent / "fixtures" / "vtr_qor" / "blink_P"
needs_odin3 = unittest.skipUnless(ODIN3, "ODIN3_CLI not set (CTest python_tools)")


def env_without_vtr() -> dict[str, str]:
    return {k: v for k, v in os.environ.items() if k != "VTR_ROOT"}


class FlowCase(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)

    def run_flow(self, *argv: str) -> tuple[int, str, str]:
        with mock.patch.dict(os.environ, env_without_vtr(), clear=True):
            return run_main(flow.main, [*argv, "--odin3", ODIN3, "--out", str(self.tmp / "out")])


@needs_odin3
class VtrTarget(FlowCase):
    def test_vtr_no_vpr_writes_blif(self) -> None:
        code, out, err = self.run_flow(str(DFF), "--top", "bm_DL_logic_w_Dff", "--no-vpr")
        self.assertEqual(code, 0, out + err)
        blif = self.tmp / "out" / "odin3" / "bm_DL_logic_w_Dff.blif"
        self.assertTrue(blif.is_file() and blif.stat().st_size > 0)

    def test_failing_step_names_step_and_log(self) -> None:
        bad = self.tmp / "bad.v"
        bad.write_text("module bad(input a, output y);\n  assign y = (a;\nendmodule\n")
        code, out, err = self.run_flow(str(bad), "--top", "bad", "--no-vpr")
        self.assertEqual(code, 1)
        self.assertIn("step odin3", out + err)
        log = re.search(r"(\S+odin3\.log)", out + err)
        self.assertIsNotNone(log)
        assert log is not None
        self.assertTrue(Path(log.group(1)).is_file())

    def test_flow_requires_top_when_ambiguous(self) -> None:
        two = self.tmp / "two.v"
        two.write_text("module alpha(input a, output y); assign y = a; endmodule\n"
                       "module beta(input a, output y); assign y = ~a; endmodule\n")
        code, out, err = self.run_flow(str(two), "--no-vpr")
        self.assertEqual(code, 2)
        self.assertIn("alpha", out + err)
        self.assertIn("beta", out + err)

    def test_no_vpr_without_vtr_root(self) -> None:
        code, out, err = self.run_flow(str(DFF), "--top", "bm_DL_logic_w_Dff")
        self.assertEqual(code, 0, out + err)
        self.assertIn("NOTE", out + err)
        self.assertFalse((self.tmp / "out" / "vpr").exists())


class ProjectTest(unittest.TestCase):
    """--project: files, include directories, defines and top from an .o3proj."""

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        (self.tmp / "src").mkdir()
        body = "(input x, output y); assign y = {}x; endmodule\n"
        (self.tmp / "src" / "a.v").write_text("module a" + body.format(""))
        (self.tmp / "src" / "b.v").write_text("module b" + body.format("~"))

    def project(self, text: str) -> Path:
        path = self.tmp / "p.o3proj"
        path.write_text(text)
        return path

    def test_reads_files_defines_incdirs_top(self) -> None:
        proj = self.project("# c\nfile verilog src/a.v\nfile verilog src/b.v library lib\n"
                            "incdir src\ndefine N=4\ntop work.a\narch k6.xml\n")
        files, inc, dfn, top = flow.expand_project(proj)
        want = [(self.tmp / "src/a.v").resolve(), (self.tmp / "src/b.v").resolve()]
        self.assertEqual(files, want)
        self.assertEqual(inc, [str((self.tmp / "src").resolve())])
        self.assertEqual((dfn, top), (["N=4"], "a"))

    def test_top_conflict_is_an_error(self) -> None:
        proj = self.project("file verilog src/a.v\nfile verilog src/b.v\ntop a\n")
        with self.assertRaises(flow.UsageError):
            flow.parse_args(["--project", str(proj), "--top", "b"])
        args = flow.parse_args(["--project", str(proj), "--no-vpr", "--odin3", sys.executable])
        self.assertEqual(args.top, "a")
        self.assertEqual(len(args.designs), 2)

    def test_key_the_flow_cannot_carry_is_refused(self) -> None:
        proj = self.project("file verilog src/a.v\nlibdir src\n")
        with self.assertRaises(flow.UsageError):
            flow.expand_project(proj)
        proj = self.project("file vhdl src/a.v\n")
        with self.assertRaises(flow.UsageError):
            flow.expand_project(proj)


@needs_odin3
class LpmTarget(FlowCase):
    def test_lpm_writes_verilog_and_lints(self) -> None:
        code, out, err = self.run_flow(str(LPM_MICRO), "--top", "lpm_add_sub_micro",
                                       "--target", "lpm")
        self.assertEqual(code, 0, out + err)
        written = self.tmp / "out" / "odin3" / "lpm_add_sub_micro.v"
        self.assertIn("lpm_add_sub", written.read_text())
        self.assertTrue((self.tmp / "out" / "readback" / "readback.log").is_file())

    def test_lpm_flow_matches_5_1(self) -> None:
        cmake = (ROOT / "CMakeLists.txt").read_text()
        self.assertRegex(cmake, r"foreach\(_lpm_micro IN ITEMS lpm_add_sub\b")
        self.assertIn("tools/lpm-check/lpm-check", cmake)
        out = self.tmp / "gen.v"
        lib = ROOT / "lib" / "lpm.o3lib"
        for family in (None, "Stratix IV"):
            want = lpm_check.script_text(lpm_check.DEFAULT_SCRIPT, lib, LPM_MICRO, out, family)
            got = flow.lpm_script([LPM_MICRO], out, family or "")
            self.assertEqual(got.replace('"', ""), want.replace('"', ""))  # paths are quoted


class SummaryFromLogs(unittest.TestCase):
    def results(self, patch: dict[str, str] | None = None) -> tuple[dict[str, str], dict[str, str]]:
        parse = qor_parse.read_parse_results(VPR_FIXTURE / "parse_results.txt",
                                             not_before=0.0, label="t")
        qor = qor_parse.read_parse_results(VPR_FIXTURE / "qor_results.txt",
                                           not_before=0.0, label="t")
        return {**parse, **(patch or {})}, qor

    def test_summary_from_vpr_logs(self) -> None:
        parse, qor = self.results({"min_chan_width": "34", "critical_path_delay": "2.5",
                                   "crit_path_routed_wirelength": "77"})
        text = (VPR_FIXTURE / "vpr.out").read_text()
        got = flow.summary_from_vpr(parse, qor, text, luts=3)
        self.assertEqual(got["luts"], 3)
        self.assertEqual(got["clbs"], 1)
        self.assertEqual(got["hard_blocks"], {"mult_36": 0, "memory": 0})
        self.assertEqual(got["min_chan_width"], 34)
        self.assertEqual(got["crit_path_ns"], 2.5)
        self.assertEqual(got["wirelength"], 77)

    def test_summary_missing_values_are_null(self) -> None:
        parse, qor = self.results()
        got = flow.summary_from_vpr(parse, qor, (VPR_FIXTURE / "vpr.out").read_text(), luts=0)
        self.assertIsNone(got["min_chan_width"])
        self.assertIsNone(got["crit_path_ns"])
        json.dumps(got)


@needs_odin3
class Analysis(FlowCase):
    def test_analysis_outputs(self) -> None:
        code, out, err = self.run_flow(str(DFF), "--top", "bm_DL_logic_w_Dff", "--no-vpr",
                                       "--analysis")
        self.assertEqual(code, 0, out + err)
        names = ("bm_DL_logic_w_Dff.dot", "bm_DL_logic_w_Dff.odin3.json", "levelize.txt",
                 "locs.txt")
        for name in names:
            path = self.tmp / "out" / "analysis" / name
            self.assertTrue(path.is_file() and path.stat().st_size > 0, name)
        nodes, edges = odin3_graph.parse_graph(self.tmp / "out" / "analysis" / names[1])
        self.assertGreater(len(nodes), 0)
        self.assertGreater(len(edges), 0)

    def test_analysis_with_lpm_is_usage_error(self) -> None:
        code, out, err = self.run_flow(str(LPM_MICRO), "--top", "lpm_add_sub_micro",
                                       "--target", "lpm", "--analysis")
        self.assertEqual(code, 2, out + err)


SHARE_FILES = ("lib/lpm.o3lib", "lib/vtr.o3lib", "lib/abc/vtr.abc", "tools/flow/lpm.script",
               "tools/flow/odin3_flow.py", "tools/flow/timing_attr.py",
               "tools/flow/timing_report.py", "tools/flow/name_map_v2.py",
               "tools/flow/runrecord.py", "tools/flow/flow_record.py",
               "tools/flow/prov_steps.py", "tools/flow/timing_hints.py", "tools/flow/two_pass.py",
               "tools/flow/walls.py", "tools/flow/walls_seeds.py", "tools/flow/walls_flow.py")


def share_tree(dest: Path) -> Path:
    """A copy of what the install puts under share/odin3: lib/, tools/flow, tools/vtr-qor."""
    for rel in SHARE_FILES:
        (dest / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(ROOT / rel, dest / rel)
    shutil.copytree(ROOT / "tools" / "vtr-qor", dest / "tools" / "vtr-qor",
                    ignore=shutil.ignore_patterns("__pycache__", "offload", "systemd"))
    return dest


class InstallList(unittest.TestCase):
    def test_every_flow_module_the_flow_imports_is_installed(self) -> None:
        cmake = (ROOT / "CMakeLists.txt").read_text()
        flow_dir = ROOT / "tools" / "flow"
        for name in ("odin3_flow.py", "two_pass.py", "timing_hints.py"):
            for mod in re.findall(r"^\s*import (\w+)", (flow_dir / name).read_text(), re.M):
                if (flow_dir / f"{mod}.py").is_file():
                    self.assertIn(f"tools/flow/{mod}.py", cmake, mod)


class HelpText(unittest.TestCase):
    def test_help_states_the_contract(self) -> None:
        code, out, err = run_main(flow.main, ["--help"])
        self.assertEqual(code, 0, err)
        flat = " ".join(out.split())
        for text in ("vtr", "lpm", "--family", "default", "--analysis", "--target vtr",
                     "exit", "0", "1", "2"):
            self.assertIn(text, flat)
        for option in ("--top", "--arch", "--vpr", "--odin3", "--out", "designs"):
            self.assertRegex(out, rf"{option}\s+\S")  # every option has a help text


class FileList(unittest.TestCase):
    """-f lists, -I, -D and --read-opt (the OpenCores intake: usbhostslave, pipelined_fft_256)."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        (self.tmp / "inc").mkdir()
        (self.tmp / "src").mkdir()
        (self.tmp / "inc" / "defs.vh").write_text("`define W 4\n")
        (self.tmp / "src" / "top.v").write_text(
            '`include "defs.vh"\nmodule top(input [`W-1:0] a, b, output [`W-1:0] y);\n'
            "`ifdef INVERT\nassign y = ~(a & b);\n`else\nassign y = a & b;\n`endif\nendmodule\n")

    def test_expand_filelist(self) -> None:
        lst = self.tmp / "files.f"
        lst.write_text("// c\n+incdir+inc+inc2\n+define+A=1+B\n-D C -I inc3 -Dd src/top.v # tail\n")
        with mock.patch("pathlib.Path.cwd", return_value=self.tmp):
            files, incs, defs = flow.expand_filelist(lst)
        self.assertEqual(files, [self.tmp / "src" / "top.v"])
        self.assertEqual([Path(i).name for i in incs], ["inc", "inc2", "inc3"])
        self.assertEqual(defs, ["A=1", "B", "C", "d"])

    def test_unsupported_option_is_refused(self) -> None:
        lst = self.tmp / "bad.f"
        lst.write_text("-y libdir\n")
        with self.assertRaises(flow.UsageError):
            flow.expand_filelist(lst)

    def test_nested_filelists(self) -> None:
        (self.tmp / "sub").mkdir()
        (self.tmp / "sub" / "in.f").write_text("x.v\n")
        (self.tmp / "top.f").write_text("-F sub/in.f\n")
        files, _, _ = flow.expand_filelist(self.tmp / "top.f")
        self.assertEqual(files, [(Path.cwd() / "x.v").resolve()])

    def test_parse_args_collects_everything(self) -> None:
        (self.tmp / "files.f").write_text("+incdir+inc\n+define+INVERT=1\n")
        args = flow.parse_args([str(self.tmp / "src" / "top.v"), "-f", str(self.tmp / "files.f"),
                                "-I", str(self.tmp / "inc"), "-D", "X",
                                "--read-opt=--auto-blackbox",
                                "--out", str(self.tmp / "o")])
        self.assertEqual(args.defines, ("X", "INVERT=1"))
        self.assertEqual(args.read_opts, ("--auto-blackbox",))
        self.assertTrue(all(Path(i).is_absolute() for i in args.incdirs))

    def test_no_design_is_a_usage_error(self) -> None:
        with self.assertRaises(SystemExit):
            flow.parse_args(["--out", str(self.tmp / "o")])

    @needs_odin3
    def test_flow_reads_include_and_define(self) -> None:
        (self.tmp / "files.f").write_text("+incdir+inc\n+define+INVERT=1\nsrc/top.v\n")
        with mock.patch.dict(os.environ, env_without_vtr(), clear=True):
            old = Path.cwd()
            os.chdir(self.tmp)
            try:
                code, out, err = run_main(flow.main, ["-f", "files.f", "--no-vpr", "--odin3", ODIN3,
                                                      "--out", str(self.tmp / "out")])
            finally:
                os.chdir(old)
        self.assertEqual(code, 0, out + err)
        blif = (self.tmp / "out" / "odin3" / "top.blif").read_text()
        self.assertIn("11 0", blif)  # INVERT: a NAND, not an AND

    @needs_odin3
    def test_read_opt_reaches_read_verilog(self) -> None:
        with mock.patch.dict(os.environ, env_without_vtr(), clear=True):
            code, out, err = run_main(flow.main, [str(self.tmp / "src" / "top.v"), "-I",
                                                  str(self.tmp / "inc"),
                                                  "--read-opt=--bogus-option",
                                                  "--no-vpr", "--odin3", ODIN3,
                                                  "--out", str(self.tmp / "out")])
        self.assertEqual(code, 1, out + err)
        log = (self.tmp / "out" / "odin3" / "odin3.log").read_text()
        self.assertIn("unknown option '--bogus-option'", log)


class TristateHook(FlowCase):
    """The tristate pass runs after flatten in the default vtr flow (post-1.4, Peter 2026-11-04)."""

    SRC = ("module sub(input d, input en, inout p);\nassign p = en ? d : 1'bz;\nendmodule\n"
           "module top(input d, input en, output y);\nwire w;\n"
           "sub u(.d(d), .en(en), .p(w));\nassign y = w ^ 1'b1;\nendmodule\n")

    def test_script_text(self) -> None:
        self.assertEqual(flow.tristate_script("a; flatten; opt", False),
                         "a; flatten; tristate; opt")
        self.assertEqual(flow.tristate_script("a; flatten; opt", True),
                         "a; flatten; tristate --strict; opt")
        self.assertEqual(flow.tristate_script("a; opt", False), "a; opt")

    @needs_odin3
    def test_internal_tristate_goes_through_with_a_warning(self) -> None:
        src = self.tmp / "t.v"
        src.write_text(self.SRC)
        code, out, err = self.run_flow(str(src), "--no-vpr")
        self.assertEqual(code, 0, out + err)
        log = (self.tmp / "out" / "odin3" / "odin3.log").read_text()
        self.assertIn("warning: tristate: w", log)

    @needs_odin3
    def test_strict_keeps_the_error(self) -> None:
        src = self.tmp / "t.v"
        src.write_text(self.SRC)
        code, out, err = self.run_flow(str(src), "--no-vpr", "--strict-tristate")
        self.assertEqual(code, 1, out + err)


class HardBlockArch(unittest.TestCase):
    """--arch decides where the odin3 step's hard blocks come from (read_arch or lib/vtr.o3lib)."""

    def test_choice(self) -> None:
        cases = {"/a/k6_N10_40nm.xml": True, "/a/k4_N4_90nm.xml": True,
                 "/a/k6_frac_N10_frac_chain_mem32K_40nm.xml": False, "/a/EArch.xml": False}
        for arch, imports in cases.items():
            a = mock.Mock(arch=Path(arch))
            self.assertEqual(flow.hard_block_arch(a), Path(arch) if imports else None, arch)
        self.assertIsNone(flow.hard_block_arch(mock.Mock(arch=None)))


class Luts(unittest.TestCase):
    def test_luts_count_only_nontrivial_names(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            blif = Path(tmp) / "t.blif"
            blif.write_text(".model t\n.names gnd\n.names a b y\n11 1\n.names a buf\n1 1\n"
                            ".names a b c z\n111 1\n.end\n")
            self.assertEqual(flow.count_luts(blif), 2)


class HardBlocks(unittest.TestCase):
    def test_other_hard_types_and_pads(self) -> None:
        text = ("Netlist clb blocks: 4.\nNetlist EArch_multiply blocks: 2.\n"
                "Netlist inpad blocks: 3.\nNetlist outpad blocks: 1.\nNetlist io blocks: 4.\n"
                "Netlist EMPTY blocks: 0.\nNetlist dsp_top blocks: 5.\n")
        parse = {"num_clb": "4"}
        with mock.patch.object(qor_parse, "metrics_from_parse",
                               return_value={"packed": {"num_clb": 4}, "routed": {
                                   "min_chan_width": None, "critical_path_delay_ns": None,
                                   "crit_path_routed_wirelength": None}}):
            got = flow.summary_from_vpr(parse, {}, text, luts=1)
        self.assertEqual(got["hard_blocks"], {"EArch_multiply": 2, "dsp_top": 5})


FAKE_VTR_FLOW = r"""
import os, sys, time
from pathlib import Path
argv = sys.argv[1:]
run = Path(argv[argv.index("-temp_dir") + 1])
run.mkdir(parents=True, exist_ok=True)
mode = os.environ["FAKE_MODE"]
UNROUTABLE = "Circuit is unroutable with a channel width factor of {}.\n"
good = {int(w) for w in os.environ.get("FAKE_GOOD", "").split(",") if w}
if "--route_chan_width" in argv:
    width = int(argv[argv.index("--route_chan_width") + 1])
    time.sleep(float(os.environ.get("FAKE_SLEEP", "0")))
    (run / "vpr.out").write_text(
        f"routed at {width}\n"
        "Placement estimated critical path delay (least slack): 0.5 ns, Fmax: 2000 MHz\n"
        "\tTotal wirelength: 99, average net length: 4.00000\n"
        "Final critical path delay (least slack): 1.55626 ns, Fmax: 642.565 MHz\n"
        "\tTotal wirelength: 28, average net length: 4.00000\n")
    if width in good:
        sys.exit(0)
    (run / "vpr.crit_path.out").write_text(UNROUTABLE.format(width))
    sys.exit(1)
if mode == "search_failed":
    (run / "vpr.out").write_text("Cannot route from clb[0].O[9] -- no possible path\n")
    sys.exit(1)
(run / "vpr.out").write_text("Best routing used a channel width factor of 28.\n")
if mode == "packing":
    (run / "vpr.crit_path.out").write_text("Error 1: packing failed\n")
    sys.exit(1)
(run / "vpr.crit_path.out").write_text("Cannot route\n" + UNROUTABLE.format(36))
sys.exit(1)
"""


class RouteRetry(FlowCase):
    """vpr_step against a fake run_vtr_flow.py that prints VTR's real message texts."""

    def setUp(self) -> None:
        super().setUp()
        self.vtr = self.tmp / "vtr"
        scripts = self.vtr / "vtr_flow" / "scripts"
        scripts.mkdir(parents=True)
        (scripts / "run_vtr_flow.py").write_text(FAKE_VTR_FLOW)
        (self.vtr / ".venv" / "bin").mkdir(parents=True)
        (self.vtr / ".venv" / "bin" / "python").symlink_to(sys.executable)
        arch = self.tmp / "arch.xml"
        arch.write_text("<architecture/>")
        self.blif = self.tmp / "d.blif"
        self.blif.write_text(".model d\n.end\n")
        self.args = flow.FlowArgs([self.blif], "d", "vtr", arch, "", True, False,
                                  Path("/unused"), self.tmp / "out")

    def run_vpr(self, mode: str, good: str = "",
                sleep: str = "0") -> tuple[flow.FlowResult, str]:
        env = {"VTR_ROOT": str(self.vtr), "FAKE_MODE": mode, "FAKE_GOOD": good,
               "FAKE_SLEEP": sleep,
               "PATH": os.environ.get("PATH", "")}
        result = flow.FlowResult(ok=False)
        parsed = {"min_chan_width": None, "clbs": 1}
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(flow, "parse_vpr", return_value=parsed), \
                mock.patch("sys.stdout", new_callable=io.StringIO) as out:
            flow.vpr_step(self.args, self.blif, 6, result)
        return result, out.getvalue()

    def test_retry_succeeds_at_relaxed_plus_two(self) -> None:
        result, out = self.run_vpr("route_failed", "38,40")
        self.assertTrue(result.steps[-1].ok)
        self.assertEqual(len(result.steps), 1)
        self.assertIn("NOTE: route at W=36 failed (VPR); routed at W=38", out)
        self.assertEqual(result.summary["route_retry"],
                         {"min_chan_width": 28, "failed_width": 36, "used_width": 38})
        self.assertEqual(result.summary["min_chan_width"], 28)
        self.assertEqual(result.summary["crit_path_ns"], 1.55626)
        self.assertEqual(result.summary["wirelength"], 28)
        self.assertTrue((self.tmp / "out" / "vpr" / "retry-38" / "vpr.log").is_file())
        self.assertFalse((self.tmp / "out" / "vpr" / "retry-40").exists())

    def test_keep_results_after_retry_leaves_one_usable_run_dir(self) -> None:
        self.args = dataclasses.replace(self.args, keep_results=True)
        result, out = self.run_vpr("route_failed", "38,40")
        vpr = self.tmp / "out" / "vpr"
        self.assertIn("routed at 38", (vpr / "run" / "vpr.out").read_text())
        failed = (vpr / "run-failed-W36" / "vpr.out").read_text()
        self.assertIn("channel width factor of 28", failed)
        self.assertFalse((vpr / "retry-38" / "run").exists())
        self.assertEqual(result.vpr_run_dir, vpr / "run")
        self.assertIn("vpr/run", out)

    def test_retry_later_width(self) -> None:
        result, _ = self.run_vpr("route_failed", "56")
        retry = result.summary["route_retry"]
        assert isinstance(retry, dict)
        self.assertEqual(retry["used_width"], 56)

    def test_all_retries_fail_lists_widths(self) -> None:
        result, out = self.run_vpr("route_failed")
        self.assertFalse(result.steps[-1].ok)
        self.assertNotIn("route_retry", result.summary)
        self.assertNotIn("NOTE", out)
        log = result.steps[-1].log.read_text()
        self.assertIn("36, 38, 40, 56", log)

    def test_search_failed_no_retry(self) -> None:
        result, _ = self.run_vpr("search_failed", "38,40,56")
        self.assertFalse(result.steps[-1].ok)
        self.assertEqual([p.name for p in (self.tmp / "out" / "vpr").glob("retry-*")], [])

    def test_non_route_failure_no_retry(self) -> None:
        result, _ = self.run_vpr("packing", "38,40,56")
        self.assertFalse(result.steps[-1].ok)
        self.assertEqual([p.name for p in (self.tmp / "out" / "vpr").glob("retry-*")], [])

    def test_spent_time_budget_stops_retries(self) -> None:
        # Each fixed-width retry hangs 3 s; the 1 s budget is spent by the first one.
        with mock.patch.object(qor_legs, "stage_timeout", return_value=1):
            result, _ = self.run_vpr("route_failed", "38,40,56", sleep="3")
        self.assertFalse(result.steps[-1].ok)
        self.assertEqual([p.name for p in (self.tmp / "out" / "vpr").glob("retry-*")],
                         ["retry-38"])
        self.assertIn("widths not tried: 40, 56", result.steps[-1].log.read_text())

    def test_retry_widths(self) -> None:
        self.assertEqual(flow.retry_widths(28, 36), [38, 40, 56])
        self.assertEqual(flow.retry_widths(21, 28), [30, 32, 42])
        self.assertEqual(flow.even_up(36.4), 38)
        self.assertEqual(flow.relax_w(28), 36)
        self.assertEqual(flow.relax_w(21), 28)  # 27.3 / 2 = 13.65 -> 14


@unittest.skipUnless(os.environ.get("VTR_ROOT") and ODIN3, "VTR_ROOT and ODIN3_CLI needed")
class RouteRetryReal(FlowCase):
    def test_encoder_routes_through_flow(self) -> None:
        vtr = Path(os.environ["VTR_ROOT"])
        design = ROOT / "tests" / "micro" / "verilog" / "micro" / "bm_DL_2_4_encoder.v"
        if not (vtr / ".venv" / "bin" / "python").is_file():
            self.skipTest("no VTR venv under VTR_ROOT")
        out = self.tmp / "out"
        proc = subprocess.run(
            [sys.executable, str(ROOT / "tools" / "flow" / "odin3_flow.py"), str(design),
             "--top", "bm_DL_2_4_encoder", "--odin3", ODIN3, "--out", str(out)],
            env={**os.environ, "PYTHONPATH": f"{ROOT / 'tools' / 'vtr-qor'}:{ROOT / 'tools'}"},
            capture_output=True, text=True, check=False)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        summary = json.loads((out / "summary.json").read_text())
        retry = summary.get("route_retry")
        if retry is None:
            self.assertNotIn("NOTE: route at W=", proc.stdout)  # no retry was needed
            return
        self.assertLess(retry["failed_width"], retry["used_width"])
        self.assertIn(retry["used_width"],
                      flow.retry_widths(retry["min_chan_width"], retry["failed_width"]))
        self.assertIn(f"NOTE: route at W={retry['failed_width']} failed (VPR)", proc.stdout)


class Robustness(FlowCase):
    def test_missing_odin3_is_usage_error_before_any_step(self) -> None:
        with mock.patch.dict(os.environ, env_without_vtr(), clear=True):
            code, out, err = run_main(flow.main, [str(DFF), "--top", "bm_DL_logic_w_Dff",
                                                  "--no-vpr", "--odin3", str(self.tmp / "nope"),
                                                  "--out", str(self.tmp / "out")])
        self.assertEqual(code, 2, out + err)
        self.assertIn("odin3", err)
        self.assertFalse((self.tmp / "out" / "odin3").exists())

    def test_arch_without_vtr_root_warns(self) -> None:
        arch = self.tmp / "a.xml"
        arch.write_text("<architecture/>")
        with mock.patch.dict(os.environ, env_without_vtr(), clear=True):
            code, out, err = run_main(flow.main, [str(DFF), "--top", "bm_DL_logic_w_Dff",
                                                  "--no-vpr", "--arch", str(arch), "--odin3",
                                                  ODIN3 or "/bin/true",
                                                  "--out", str(self.tmp / "out")])
        self.assertIn("WARNING", err)
        self.assertIn("K = 6", err)


@needs_odin3
class Installed(FlowCase):
    def test_share_layout_run_from_elsewhere(self) -> None:
        share = share_tree(self.tmp / "inst" / "share" / "odin3")
        env = env_without_vtr()
        env["ODIN3_SHARE"] = str(share)
        env["PYTHONPATH"] = str(share / "tools" / "vtr-qor")
        for target, micro, top in (("vtr", DFF, "bm_DL_logic_w_Dff"),
                                   ("lpm", LPM_MICRO, "lpm_add_sub_micro")):
            out = self.tmp / f"out_{target}"
            proc = subprocess.run(
                [sys.executable, str(share / "tools" / "flow" / "odin3_flow.py"), str(micro),
                 "--top", top, "--target", target, "--no-vpr", "--odin3", ODIN3,
                 "--out", str(out)], cwd=self.tmp, env=env, capture_output=True, text=True,
                check=False)
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

    def test_resource_root_env_then_source_tree(self) -> None:
        with mock.patch.dict(os.environ, {"ODIN3_SHARE": str(self.tmp)}):
            self.assertEqual(flow.resource_root(), self.tmp)
        with mock.patch.dict(os.environ, env_without_vtr(), clear=True):
            self.assertEqual(flow.resource_root(), ROOT)

    def test_design_path_with_space(self) -> None:
        spaced = self.tmp / "my designs"
        spaced.mkdir()
        design = spaced / "d ff.v"
        shutil.copy(DFF, design)
        code, out, err = self.run_flow(str(design), "--top", "bm_DL_logic_w_Dff", "--no-vpr")
        self.assertEqual(code, 0, out + err)
        lpm = spaced / "add sub.v"
        shutil.copy(LPM_MICRO, lpm)
        code, out, err = self.run_flow(str(lpm), "--top", "lpm_add_sub_micro", "--target", "lpm")
        self.assertEqual(code, 0, out + err)
        summary = json.loads((self.tmp / "out" / "summary.json").read_text())
        self.assertIn("seconds", summary)

    def test_summary_names_what_luts_counts(self) -> None:
        code, out, err = self.run_flow(str(DFF), "--top", "bm_DL_logic_w_Dff", "--no-vpr")
        self.assertEqual(code, 0, out + err)
        summary = json.loads((self.tmp / "out" / "summary.json").read_text())
        self.assertIn("luts", summary)
        self.assertIn("luts_note", summary)


if __name__ == "__main__":
    unittest.main()
