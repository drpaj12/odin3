# odin3_flow.py

`tools/flow/odin3-flow` (a wrapper for `tools/flow/odin3_flow.py`) takes a design through Odin III
and, when VTR is available, VPR. It uses only the Python standard library.

```text
odin3-flow design.v [more.v ...] [-f LIST] [--project X.o3proj] [-I DIR] [-D NAME[=VAL]] [--read-opt=OPT] [--top TOP] [--target vtr|lpm] [--arch ARCH.xml]
           [--family NAME] [--vpr | --no-vpr] [--analysis] [--prov] [--prov-cut] [--timing-attr]
           [--timing-paths N] [--timing-legacy] [--walls [--walls-paths N] [--walls-seeds N] [--walls-seed-width fixed|search]] [--odin3 PATH] [--out DIR]
           [--target silicon --tools DIR --pdk DIR --steps a,b --clock PORT]
```

| Option | Meaning |
|---|---|
| `designs` | Verilog files (or give `-f`) |
| `-I DIR`, `-D NAME[=VALUE]` | include directory (also searched for `$readmemh/b` files, after the source file's directory and the working directory) and preprocessor define; repeatable. Carried to `read_verilog` by a generated `odin3/flow.o3proj`. `vtr` and `lpm` targets |
| `--project X.o3proj` | read the design from a project file: its `file` lines (Verilog and SystemVerilog; paths relative to the project), `incdir`, `define` and `top [<library>.]<module>`. The project is then the single source of the top: `--top` is not needed, and a `--top` that differs is exit code 2. Files and options given as well are added. `libfile`, `libdir`, `libext` and `param` lines are refused (the flow does not carry them); other keys (`arch`, `flow`, `tool`, ...) are not used |
| `-f LIST` | a Verilog file list: files, `+incdir+a+b`, `+define+X=1`, `-I`, `-D`, `-f` (paths relative to the working directory), `-F` (relative to the list); `//` and `#` comments; `$VAR` expanded; any other option is refused. Repeatable; its files follow the files on the command line |
| `--strict-tristate` | the `tristate` pass runs after `flatten` in the `vtr` flow and the silicon flow: an internal tri-state becomes logic and a top-level `inout` is split into `p_i`/`p_o`/`p_oe`, one WARNING per conversion in the `odin3` log. This flag makes any conversion an error (the behaviour before the pass). A design with no tri-state is unchanged |
| `--read-opt=OPT` | an extra `read_verilog` option such as `--read-opt=--auto-blackbox` or `--read-opt=--nomem2reg`; repeatable. The equals sign is needed |
| `--top TOP` | top module; default is the one uninstantiated module. If the files hold more than one candidate the script stops with exit code 2 and names them |
| `--target` | `vtr` (BLIF for VPR, default) or `lpm` (Verilog with LPM cells plus a read-back lint) |
| `--arch ARCH` | VTR architecture XML (default `k6`); needs `VTR_ROOT`, without it K = 6 is assumed with a warning |
| `--family FAMILY` | LPM device family for `--target lpm` |
| (`--target lpm` files) | `odin3/<top>.v` is the netlist for Quartus Prime (plain Verilog-2001: LPM instances, `always` blocks for flip-flops and latches, `reg` arrays for memories lpmmap leaves soft). `odin3/<top>_lpm_sim.v` holds the empty stubs of the LPM and black-box modules for the read-back and iverilog; add only the netlist to the Quartus project. A megafunction the source instantiates without a model (`scfifo`) passes through as an instance with its parameters when the design is read with `--read-opt=--auto-blackbox`. `summary.json` lists `lpm_netlist`, `lpm_sim_file` and `lpm_cells` (instances per LPM type, `always` blocks, `reg` arrays) |
| `--vpr`, `--no-vpr` | run VPR after Odin III; default on when `VTR_ROOT` is set; `vtr` target only |
| `--analysis` | also write the dot, JSON, levelize and locations files; `vtr` target only |
| `--prov` | also writes the provenance step files `prov/` ({doc}`provenance-files`); write the BLIF with hash names and the version 2 name map `odin3/<top>.blif.names` next to it (`read_verilog --prov-ast refs`, `write_blif --name-style hash --prov-map`): every net's records, full source spans and construct chain (the format and what the records mean: {doc}`provenance`). VPR reads that BLIF. A step `prov` checks the map; `vtr` target only |
| `--prov-cut` | with `--prov`: `abc --prov-cut on`, so each LUT's record lists the gates (and through them the word-level cells) its function covers, flagged `cut=exact` or `cut=approx` ({doc}`provenance`). The netlist is the same. `vtr` target only |
| `--timing-attr` | attribute the critical path to HDL statements, modules and words: writes `timing/attribution.json` and `timing/summary.txt` (see {doc}`timing-attribution`); needs `--target vtr` and VPR. It uses the name map, so it implies `--prov`: no second BLIF is written. **Behaviour change since version 1.1.1:** VPR now reads the hash-name BLIF, so the net names in VPR's own files (`.net`, `.place`, `.route`, its reports and logs) are hash names (`h3k9...`) where they were the short names (`$n12`). The CPD, LUT count, channel width and wirelength do not change (the tests check the CPD and LUTs on both routes); only the names do. A script that reads net names out of VPR's files of a `--timing-attr` run must use `--timing-legacy` (the way back to the old names and the old second BLIF), or look the hash up in `<top>.blif.names` |
| `--timing-paths N` | setup paths VPR reports and the attribution uses (default 100); implies `--timing-attr`. VPR gets `--timing_report_npaths N` only when N is not 100 |
| `--timing-legacy` | with `--timing-attr`: the version 1.1.1 route (a short-name BLIF for VPR plus a second BLIF with provenance names, line-level spans, no chain) instead of the name map |
| `--walls`, `--no-walls` | the slack wall of the routed run: endpoints within 1, 2, 5 and 10 % of the critical path delay, their HDL words, the exact break size; writes `walls/` and the key `walls` of `summary.json` ({doc}`slack-walls`). Default off (it implies `--prov`, asks VPR for a report with a path per endpoint and for the net timing report); needs VPR |
| `--walls-paths N` | with `--walls`: setup paths VPR reports (default 200000) |
| `--walls-seeds N` | with `--walls`: VPR runs for seeds 1 to N (extra runs in `vpr-seed<k>/`); from N = 10 also critical balls, rho and cruciality (20 recommended). With `--two-pass` the seeds are `--hint-seeds` |
| `--walls-seed-width fixed\|search` | with `--walls-seeds N`: seeds 2 to N route at the channel width seed 1 routed at (`fixed`, default; no width search) or each search their own (`search`); the W of each seed is in `walls/walls.json` (`channel_width`) |
| `--target silicon` | Odin III to a routed SKY130 layout and back with provenance step files; see {doc}`silicon-flow`. With `--tools DIR` (user-space tools), `--pdk DIR` (the `sky130A` directory), `--steps a,b` (a subset of `read,elab,map,equiv,netlist,place,route,gds,extract,lvs,recover`) and `--clock PORT` (switches clock-tree synthesis on). Exactly one design file |
| `--odin3 PATH` | the `odin3` binary; default `odin3` on `PATH`, else `build/release/odin3` |
| `--out DIR` | output directory; default `odin3_out/<top>` |

Every step runs in its own subdirectory of `--out` with its own log, and the first line of the
`odin3` log is the exact command. `summary.json` holds the LUT count and the step times (and the VPR
summary when VPR ran).

VTR routes once at 1.3 x the minimum channel width, and on a tiny device that width can be
unroutable while its neighbours route. When the minimum-width search finished and only that final
route failed, `odin3_flow` retries the route at fixed widths (relaxed + 2, relaxed + 4, then 2 x
minimum), each in `vpr/retry-<W>/`, and stops at the first success. It prints `NOTE: route at
W=<relaxed> failed (VPR); routed at W=<W>` and adds `route_retry` (`min_chan_width`,
`failed_width`, `used_width`) to `summary.json`; `min_chan_width` stays the true minimum. If every
width fails, the VPR step fails and its log lists the widths tried.

With `--keep-results` after a retry, `vpr/run` is the routed run (the retry's run directory moves there), and the failed first
attempt, whose `.net`, `.place` and `.route` are not one routed result, is kept as `vpr/run-failed-W<failed width>`. So
`vpr --analysis` and `odin3-prov-post` find exactly one usable run directory, at `vpr/run`; `route_retry.used_width` is the
channel width to give `--route_chan_width`. Before version 1.6.2 the files stayed in `vpr/retry-<W>/run` while `vpr/run` held
the failed attempt.

**Run record.** Every run writes `mimir-run.json` (`record_version` 1, kind `odin3-flow-run`) into
`--out`: the how-obtained data that Mimir III imports as a `full` flow configuration without
reconstruction. It holds the tool commits (Odin III, VPR from `VTR_ROOT`, and the ABC commit the
Odin III binary states) with how each was found and whether the tree was clean, the sha256 and
`--version` text of each binary, the exact command line of every step (paths as placeholders such as
`<out>`, `<vtr>` and `<top>`, so one setup has one command text for every design), every parameter as
`{value, conf, source}` (the Odin III pass options given in the script, the initial value of each
pass's other options cited `file:line` at the source tree's commit, VPR's own echo of its effective
options, the VPR default seed cited from `read_options.cpp`), the time and peak RSS of each step, and
the sha256 of the design files, the architecture and the artifacts. The host is the alias from
`$MIMIR_HOST_MAP` (`unknown` without the map; the real name is never written). A commit that the
binary cannot be shown to come from (the Odin III `--version` text names no commit) is recorded
`unknown`, so Mimir marks the configuration `partial` and names that parameter. A record that would hold an
absolute path, a home path, the user name or the host name is not written (a line on stderr names the
rule and the key). The format is the run-record spec of Mimir III (`docs/specs/2026-10-28-mimir-run-record.md` in <https://github.com/drpaj12/mimirIII>); the flow does
not import Mimir.

Exit codes: 0 all steps passed, 1 a step failed (the `timing` step too), 2 usage error.

`--keep-results` keeps VPR's `.net`, `.place` and `.route` in `vpr/run` (the flow deletes them by
default). `odin3-prov-post FLOW_DIR [--map FILE] [--blif FILE] [--run-dir DIR] [--net FILE] [--place
FILE] [--top NAME] [--census FILE [--census-net-sha256 HEX]] [--words FILE] [--arch FILE] [--attribution FILE] [--pack-objective TEXT]` then extends the version 2 name map of a `--prov --vpr --keep-results` run with
the BLE, CLB and site records of VPR's packing and placement, one `A` line per atom and the `Q` and `K` lines of
the logic CLBs (why they were joined, how critical; {doc}`outputs`; exit codes: 0
ok, 1 refused or failed, 2 usage error); see {doc}`outputs` and {doc}`provenance`. Give `--run-dir` when a route retry left
two `vpr/` directories with a `.net`.

`odin3-timing FLOW_DIR [--paths N] [--out DIR]` attributes a flow output directory that was made
with `--timing-attr` without rerunning anything (same exit codes); {doc}`timing-attribution` has the
outputs and the JSON schema.

**Names do not depend on where the design lives.** `odin3` runs with its working directory set to the
common parent directory of the design files, and each design is passed relative to it. The file names in hash
names and in the name map are therefore relative to that directory: one design in two different
directories gives byte-identical BLIF and name map. The line `name_root=. designs=...` in
`odin3/odin3.log` records the relative names. Output, architecture and log paths stay absolute.
If the designs sit under unrelated directories the common parent is `/`: the names then carry the
path minus its leading slash, so they depend on where the files live, and the flow prints a
`WARNING` (put the designs under one directory to avoid it).

The `vtr` target reuses the Odin III script of the QoR flow (`tools/vtr-qor/qor_legs.py`), so the
script here and the benchmark runs are one definition. The module can be imported as well:
`odin3_flow.run_flow(FlowArgs) -> FlowResult`, with `tools/vtr-qor` on `PYTHONPATH` (the wrapper
sets it).
