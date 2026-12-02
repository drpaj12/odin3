"""walls_flow: read the routed VPR runs of a flow, write ``<out>/walls/`` and return the summary.

Used by ``odin3-flow --walls`` (and by ``--two-pass`` with ``--walls``); also a command of its
own for runs that exist already:

    walls_flow.py --blif top.blif --map top.blif.names --run-dir vpr/run [--run-dir ...] --out DIR

The first run directory is seed 1; more directories (seeds 2..N) give the wall over seeds and,
from 10 runs, the balls. Files: ``walls.json`` (everything), ``walls.tsv`` (one row per wall word
of run 1), ``endpoints.tsv`` (one row per wall endpoint of run 1), ``trunk.tsv`` (the trunk LUTs
of run 1), ``words-seeds.tsv`` (N >= 2), ``luts.tsv`` (N >= 10). Standard library only.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import name_map_v2
import timing_report
import walls
import walls_seeds

DIR_NAME = "walls"
REPORT = "report_timing.setup.rpt"
NET_TIMING = "report_net_timing.csv"
DEFAULT_PATHS = 200000  # --timing_report_npaths when walls are on (VPR stops at the endpoints)
LOGS = ("vpr.crit_path.out", "vpr.out")


def run_cpd(run_dir: Path) -> float:
    """The routed critical path delay of a VPR run directory (its last ``Final critical path
    delay`` line)."""
    texts = [(run_dir / n).read_text(errors="replace") for n in LOGS if (run_dir / n).is_file()]
    found = timing_report.final_cpd(texts)
    if found is None:
        raise walls.WallError(
            f"{run_dir}: no 'Final critical path delay' line in {', '.join(LOGS)}")
    return found[0]


_ROUTED_W = re.compile(r"^Circuit successfully routed with a channel width factor of (\d+)\.", re.M)


def run_width(run_dir: Path) -> int | None:
    """The channel width a VPR run routed at: the last "Circuit successfully routed with a channel
    width factor of W." of ``vpr.crit_path.out`` (a run with the width search; its final route) or
    of ``vpr.out`` (a run at a fixed ``--route_chan_width`` has no crit-path file). None when
    neither file has the line."""
    for name in ("vpr.crit_path.out", "vpr.out"):
        path = run_dir / name
        if path.is_file():
            found = _ROUTED_W.findall(path.read_text(errors="replace"))
            if found:
                return int(found[-1])
    return None


def write_tsv(path: Path, header: Sequence[str], rows: Sequence[Sequence[str]]) -> None:
    lines = ["\t".join(header)] + ["\t".join(r) for r in rows]
    path.write_text("\n".join(lines) + "\n")


def read_run(run_dir: Path, net: walls.Netlist, namer: walls.Namer, paths_requested: int,
             crit: bool, conn: bool) -> walls_seeds.SeedRun:
    report = run_dir / REPORT
    if not report.is_file():
        raise walls.WallError(f"no setup timing report at {report}")
    cpd = run_cpd(run_dir)
    run = walls.measure(walls.read_setup_report(report, net.index), cpd, namer, paths_requested)
    csv_path = run_dir / NET_TIMING
    if (crit or conn) and not csv_path.is_file():
        raise walls.WallError(f"no net timing report at {csv_path} (VPR needs "
                              f"--generate_net_timing_report on)")
    if conn:
        run.connections = walls.connection_wall_cpd(csv_path, cpd)
    levels = walls_seeds.crit_permille(csv_path, cpd, net) if crit else []
    return walls_seeds.SeedRun(run, levels)


def run_walls(out: Path, blif: Path, name_map: Path | None, run_dirs: Sequence[Path],
              paths_requested: int = DEFAULT_PATHS, width_mode: str = "fixed",
              failed_seeds: Sequence[dict[str, Any]] = ()) -> dict[str, Any]:
    """Measure the wall of each run directory, write ``out/walls/*`` and return the summary
    record (the wall of run 1 and, with more runs, the key ``seeds``). ``channel_width`` records
    the width each run routed at (read from its VPR log, None where not found) and
    ``width_mode`` (``fixed``: seeds 2..N at the width of seed 1; ``search``: each seed searched
    its own). ``failed_seeds`` are the seeds that did not route (``seed``, ``W``, ``reason``): they
    are recorded under ``failed_seeds`` and left out of the statistics over the seeds, whose
    ``runs`` counts the routed seeds only. ``paths_requested`` is raised to what VPR reports at
    least (``walls.VPR_DEFAULT_PATHS``): a smaller request still gets that many paths."""
    paths_requested = max(paths_requested, walls.VPR_DEFAULT_PATHS)
    if not run_dirs:
        raise walls.WallError("no VPR run directory")
    net = walls.read_netlist(blif)
    nm = name_map_v2.read_name_map(name_map) if name_map is not None and name_map.is_file() \
        else None
    namer = walls.Namer(nm)
    many = len(run_dirs)
    need_crit = many >= walls_seeds.MIN_SEEDS_BALLS
    runs = [read_run(d, net, namer, paths_requested, need_crit, i == 0)
            for i, d in enumerate(run_dirs)]
    first = runs[0].wall
    record = first.record()
    record["name_map"] = nm is not None
    record["channel_width"] = {"mode": width_mode if many >= 2 or failed_seeds else "single run",
                               "per_seed": [run_width(d) for d in run_dirs]}
    wdir = out / DIR_NAME
    wdir.mkdir(parents=True, exist_ok=True)
    files = ["walls.json", "walls.tsv", "endpoints.tsv", "trunk.tsv"]
    write_tsv(wdir / "walls.tsv", walls.WORDS_HEADER, walls.words_rows(first))
    write_tsv(wdir / "endpoints.tsv", walls.ENDPOINTS_HEADER, walls.endpoints_rows(first))
    trunk = walls.trunk_rows(first, net, namer)
    write_tsv(wdir / "trunk.tsv", walls.TRUNK_HEADER, [r for x in walls.TIE_XS for r in trunk[x]])
    record["ties"].update(walls.trunk_summary(trunk))
    if many >= 2:
        seeds, stats = walls_seeds.seeds_record(runs, net, walls.lut_adjacency(net))
        record["seeds"] = seeds
        if failed_seeds:
            seeds["notes"].insert(0, f"statistics over the {many} seeds that routed, of "
                                  f"{many + len(failed_seeds)} requested")
        write_tsv(wdir / "words-seeds.tsv", walls_seeds.SEED_WORDS_HEADER,
                  walls_seeds.seed_words_rows(seeds["wall"]))
        files.append("words-seeds.tsv")
        if stats is not None:
            write_tsv(wdir / "luts.tsv", walls_seeds.LUT_HEADER,
                      walls_seeds.lut_rows(net, stats, namer, many))
            files.append("luts.tsv")
    if failed_seeds:
        record["failed_seeds"] = [dict(f) for f in failed_seeds]
    if many >= 2 or failed_seeds:
        record["seeds_requested"] = many + len(failed_seeds)
        record["seeds_routed"] = many
    record["files"] = [f"{DIR_NAME}/{f}" for f in files]
    (wdir / "walls.json").write_text(json.dumps(record, indent=1) + "\n")
    return record


def summary_of(record: dict[str, Any]) -> dict[str, Any]:
    """The part of the record that goes into ``summary.json`` (the rest is in walls/walls.json)."""
    keys = ("label", "wall", "provenance", "ties", "headroom", "report", "connection_wall",
            "channel_width", "failed_seeds", "seeds_requested", "seeds_routed",
            "name_map", "files")
    out = {k: record[k] for k in keys if k in record}
    seeds = record.get("seeds")
    if seeds is not None:
        wall = seeds["wall"]
        out["seeds"] = {"runs": seeds["runs"], "class": wall["class"], "h5": wall["h5"],
                        "d10_pct": wall["d10_pct"], "break5": wall["break5"],
                        "notes": seeds["notes"]}
        if "balls" in seeds:
            out["seeds"]["balls"] = seeds["balls"]["count"]
    return out


def parse_args(argv: Sequence[str]) -> argparse.Namespace:
    ap = argparse.ArgumentParser(prog="walls_flow", description="the slack wall of routed VPR "
                                 "runs (docs/user/slack-walls.md)")
    ap.add_argument("--blif", type=Path, required=True, help="the mapped BLIF VPR read")
    ap.add_argument("--map", type=Path, help="its version 2 name map (default: <blif>.names)")
    ap.add_argument("--run-dir", type=Path, action="append", required=True,
                    help="a VPR run directory; repeat for seeds 1..N, seed 1 first")
    ap.add_argument("--out", type=Path, required=True, help="writes <out>/walls/")
    ap.add_argument("--paths", type=int, default=DEFAULT_PATHS,
                    help="the --timing_report_npaths the runs were made with")
    return ap.parse_args(list(argv))


def main(argv: Sequence[str] | None = None) -> int:
    ns = parse_args(sys.argv[1:] if argv is None else argv)
    name_map = ns.map or ns.blif.with_name(ns.blif.name + ".names")
    try:
        record = run_walls(ns.out, ns.blif, name_map, ns.run_dir, ns.paths)
    except (walls.WallError, OSError, ValueError) as exc:
        print(f"walls_flow: {exc}", file=sys.stderr)
        return 1
    wall = record["wall"]
    print(f"walls: h(5) = {wall['h5']} endpoints, d10 = {wall['d10_pct']:.2f} %, class "
          f"{wall['class']} (single run); written to {ns.out / DIR_NAME}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
