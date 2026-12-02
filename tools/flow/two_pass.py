"""two_pass: ``odin3-flow --two-pass`` (docs/user/timing-hints.md).

Pass 1 is the whole flow to routing, with a provenance depth that gives exact LUT cuts and
``ODIN3_PROV_UID=1`` (the record IDs are the hint keys); VPR runs for seed 1, or for seeds 1..N with
``--hint-seeds N``, and writes its routed net timing. ``timing_hints`` turns that into
``hints.tsv``; pass 2 is the same flow again with ``read_hints`` before the abc pass. The result
is ``two-pass.json`` (pass 1 and pass 2 side by side). Standard library only.
"""

from __future__ import annotations

import dataclasses
import json
import os
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import timing_hints
import walls
import walls_flow

PROV_DEPTH_FOR_HINTS = "3"  # the lowest provenance depth with an exact cut for each LUT
NET_TIMING = "report_net_timing.csv"
KEYS = ("crit_path_ns", "luts", "wirelength", "min_chan_width", "clbs")


def pick(summary: dict[str, Any]) -> dict[str, Any]:
    return {key: summary.get(key) for key in KEYS}


def warn(text: str) -> None:
    print(f"odin3_flow: WARNING: {text}", file=sys.stderr)


def pass_one_reports(args: Any, top: str, result: Any, seed_run: Callable[..., Any],
                     failed: list[dict[str, Any]] | None = None
                     ) -> tuple[list[Path], list[float]]:
    """The net timing reports and routed CPDs of pass 1: seed 1 from the flow's own VPR run, the
    others from extra VPR runs of the same BLIF. With ``--walls`` a seed that does not route
    (typically at the fixed channel width of seed 1) is skipped with a WARNING and appended to
    ``failed`` (``seed``, ``W``, ``reason``): the walls are optional, the hint flow goes on.
    Without ``--walls`` it is an error."""
    out: Path = args.out
    run_dir = result.vpr_run_dir
    cpd = result.summary.get("crit_path_ns")
    if run_dir is None or cpd is None or not (run_dir / NET_TIMING).is_file():
        raise timing_hints.HintError(f"pass 1 left no {NET_TIMING} (VPR did not route, or "
                                     f"--generate_net_timing_report was not applied)")
    csvs, cpds = [run_dir / NET_TIMING], [float(cpd)]
    blif = out / "odin3" / f"{top}.blif"
    width = None
    if args.walls and args.walls_seed_width == "fixed" and args.hint_seeds >= 2:
        # the wall over the seeds: seeds 2..N at the channel width seed 1 routed at
        width = walls_flow.run_width(run_dir)
        if width is None:
            warn(f"cannot read the channel width of seed 1 from {run_dir}: the seeds search "
                 f"their own width (--walls-seed-width search)")
    for seed in range(2, args.hint_seeds + 1):
        extra = dataclasses.replace(args, vpr_seed=seed, net_timing=True)
        seed_dir, seed_cpd = (seed_run(extra, blif, out / f"vpr-seed{seed}") if width is None
                              else seed_run(extra, blif, out / f"vpr-seed{seed}", width))
        if seed_dir is None or seed_cpd is None or not (seed_dir / NET_TIMING).is_file():
            if args.walls:
                reason = "did not route" + (f" at W={width}" if width is not None else "")
                warn(f"VPR seed {seed} of pass 1 {reason}: skipped (hints and walls use the "
                     f"seeds that routed)")
                if failed is not None:
                    failed.append({"seed": seed, "W": width, "reason": reason})
                continue
            raise timing_hints.HintError(f"VPR seed {seed} of pass 1 did not give a net timing "
                                         f"report")
        csvs.append(seed_dir / NET_TIMING)
        cpds.append(seed_cpd)
    return csvs, cpds


def wall_seeds(args: Any, pass_dir: Path, blif: Path, run_dirs: list[Path],
               failed: list[dict[str, Any]] | None = None) -> None:
    """``--walls`` with ``--hint-seeds N``: the wall over the N runs of pass 1 (it replaces the
    walls/ of the single run of seed 1). A failure is a warning: the hints do not need it."""
    try:
        walls_flow.run_walls(pass_dir, blif, blif.with_name(blif.name + ".names"), run_dirs,
                             args.walls_paths, args.walls_seed_width, failed or ())
    except (walls.WallError, OSError, ValueError) as exc:
        print(f"odin3_flow: --walls over the seeds of pass 1 failed: {exc}", file=sys.stderr)


def run(args: Any, top: str, run_flow: Callable[[Any], Any], seed_run: Callable[..., Any]) -> Any:
    """Pass 1, the hint file, pass 2. Returns pass 2's FlowResult with the comparison in its
    summary; ``ok`` only when both passes and the hint file succeeded."""
    out: Path = args.out
    level = args.prov_level or PROV_DEPTH_FOR_HINTS
    base = dataclasses.replace(args, two_pass=False, prov_level=level, walls_seeds=1)
    old = os.environ.get("ODIN3_PROV_UID")
    os.environ["ODIN3_PROV_UID"] = "1"
    try:
        one = run_flow(dataclasses.replace(base, out=out / "pass1", net_timing=True))
        if not one.ok:
            one.summary["two_pass"] = "pass 1 failed"
            return one
        blif = out / "pass1" / "odin3" / f"{top}.blif"
        seeds_args = dataclasses.replace(base, out=out / "pass1")
        try:
            failed: list[dict[str, Any]] = []
            csvs, cpds = pass_one_reports(seeds_args, top, one, seed_run, failed)
            if args.walls and (len(csvs) >= 2 or failed):
                wall_seeds(args, out / "pass1", blif, [c.parent for c in csvs], failed)
            meta = {"design": top, "vpr_seeds": ",".join(str(i + 1) for i in range(len(csvs)))}
            text, stats, _ = timing_hints.build(blif, blif.with_name(blif.name + ".names"), csvs,
                                                cpds, args.hint_cut, args.hint_max_cells,
                                                timing_hints.DEFAULT_TIE_SEED, meta)
        except (timing_hints.HintError, OSError, ValueError) as exc:
            print(f"odin3_flow: --two-pass: {exc}", file=sys.stderr)
            one.ok = False
            one.summary["two_pass"] = f"hint file failed: {exc}"
            return one
        hints = out / "hints.tsv"
        hints.write_text(text)
        two = run_flow(dataclasses.replace(base, out=out / "pass2", hints=hints))
    finally:
        if old is None:
            os.environ.pop("ODIN3_PROV_UID", None)
        else:
            os.environ["ODIN3_PROV_UID"] = old
    summary = {"pass1": pick(one.summary), "pass2": pick(two.summary), "hints": "hints.tsv",
               "hint_cells": stats.cells, "hint_seeds": len(cpds), "hint_cut": args.hint_cut}
    if failed:
        summary["hint_seeds_failed"] = failed
    c1, c2 = summary["pass1"]["crit_path_ns"], summary["pass2"]["crit_path_ns"]
    if c1 and c2:
        summary["cpd_change_percent"] = round((c2 - c1) / c1 * 100.0, 3)
    (out / "two-pass.json").write_text(json.dumps(summary, indent=2) + "\n")
    two.summary["two_pass"] = summary
    return two
