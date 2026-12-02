"""walls_seeds: the slack wall over N routed VPR runs (seeds 1..N, one channel width), and what
only N runs can say (docs/user/slack-walls.md, "From N seeds").

* the wall over seeds: median, min and max of h(x), d10, the break size and the word counts, the
  class of the median wall, how often each word is in the 5 % wall;
* with N >= 10 (``MIN_SEEDS_BALLS``): the criticality indexes rho_N and rho_C of each LUT
  (Beta(0.5, 0.5) prior), the critical balls, the cruciality index, and how the wall and the
  balls lie on each other.

Standard library only.
"""

from __future__ import annotations

import functools
import math
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import timing_hints
import walls

MIN_SEEDS_BALLS = 10  # fewer runs: no rho, balls or cruciality
RECOMMENDED_SEEDS = 20  # cruciality and the main ball are steady from here
NEAR_CRITICAL = 800  # permille: a LUT is near-critical at criticality 0.80 or more
BALL_RHO = 0.20  # a ball is made of LUTs with rho_N at or above this
HOT_LOW, COLD_HIGH = 0.50, 0.05  # hot: 90 % lower bound above; cold: upper bound below
CORE_SHARE = 0.30  # the core: LUTs on the 5 % wall in at least this share of the runs
MIN_CRUC = 10  # runs a LUT needs a value in for a cruciality index
MIN_SPEARMAN = 5
BALL_SIZES = 8
WALL_METRICS = ("h1", "h2", "h5", "h10", "d10_pct", "break2", "break5", "words2", "words5",
                "bits_per_word5", "max_bits5", "trunk5")
SEEDS_NEEDED = {
    "wall_class_and_rank": "1 run gives the class as a flag; 5 runs for the number; 10 for the "
                           "balls; 20 for cruciality",
    "break_size": "5 runs for the number",
    "balls": "10 runs for the ball count, 20 for the main ball",
    "cruciality": "20 runs (10 is the least the index is defined for)",
    "hot_set": "10 to 25 runs",
}


@dataclass
class SeedRun:
    """One routed run: its wall, the criticality of each LUT in permille (-1: no slack) and
    where its worst path runs."""

    wall: walls.RunWall
    crit: list[int]


def crit_permille(csv_path: Path, cpd_ns: float, net: walls.Netlist) -> list[int]:
    """Criticality of each LUT, permille: 1 - (slack - worst slack) / CPD, clamped to [0, 1],
    slack the least over the pins of the LUT in ``report_net_timing.csv``; -1 for a LUT the
    report does not give."""
    seed = timing_hints.read_net_timing(csv_path, cpd_ns)
    scale = cpd_ns * timing_hints.PS_PER_NS
    out = [-1] * len(net.luts)
    for name, i in net.index.items():
        rel = seed.rel_ps.get(name)
        if rel is not None:
            out[i] = int(round(1000 * max(0.0, min(1.0, 1.0 - rel / scale))))
    return out


# ---------------------------------------------------------------- Beta distribution


def _betacf(a: float, b: float, x: float) -> float:
    """Continued fraction of the incomplete beta function (Lentz's method)."""
    tiny = 1e-300
    qab, qap, qam = a + b, a + 1.0, a - 1.0
    c, d = 1.0, 1.0 - qab * x / qap
    d = 1.0 / (d if abs(d) > tiny else tiny)
    h = d
    for m in range(1, 400):
        m2 = 2 * m
        for aa in (m * (b - m) * x / ((qam + m2) * (a + m2)),
                   -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2))):
            d = 1.0 + aa * d
            d = d if abs(d) > tiny else tiny
            c = 1.0 + aa / c
            c = c if abs(c) > tiny else tiny
            d = 1.0 / d
            delta = d * c
            h *= delta
        if abs(delta - 1.0) < 3e-14:
            break
    return h


def betainc(a: float, b: float, x: float) -> float:
    """The regularised incomplete beta function I_x(a, b)."""
    if x <= 0:
        return 0.0
    if x >= 1:
        return 1.0
    lead = (math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b) + a * math.log(x)
            + b * math.log1p(-x))
    if x < (a + 1) / (a + b + 2):
        return math.exp(lead) * _betacf(a, b, x) / a
    return 1.0 - math.exp(lead) * _betacf(b, a, 1 - x) / b


def beta_ppf(p: float, a: float, b: float) -> float:
    """The p quantile of Beta(a, b), by bisection."""
    lo, hi = 0.0, 1.0
    for _ in range(70):
        mid = (lo + hi) / 2
        if betainc(a, b, mid) < p:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2


def rho(successes: int, runs: int) -> float:
    """The posterior mean of a probability seen ``successes`` times in ``runs`` runs, Beta(0.5, 0.5)
    prior (Jeffreys)."""
    return (0.5 + successes) / (1 + runs)


@functools.lru_cache(maxsize=4096)
def interval90(successes: int, runs: int) -> tuple[float, float]:
    """The 90 % credible interval (5 % and 95 % quantiles) of the same posterior."""
    a, b = 0.5 + successes, 0.5 + runs - successes
    return beta_ppf(0.05, a, b), beta_ppf(0.95, a, b)


def rho_class(successes: int, runs: int) -> str:
    low, high = interval90(successes, runs)
    return "cold" if high < COLD_HIGH else ("hot" if low > HOT_LOW else "uncertain")


# ---------------------------------------------------------------- correlations


def ranks(values: Sequence[float]) -> list[float]:
    """Average ranks (1-based), ties share the mean rank."""
    order = sorted(range(len(values)), key=lambda i: values[i])
    out = [0.0] * len(values)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and values[order[j + 1]] == values[order[i]]:
            j += 1
        for t in range(i, j + 1):
            out[order[t]] = (i + j) / 2.0 + 1.0
        i = j + 1
    return out


def pearson(a: Sequence[float], b: Sequence[float]) -> float | None:
    """Pearson correlation; None when fewer than 3 points or one series does not vary."""
    n = len(a)
    if n < 3:
        return None
    ma, mb = sum(a) / n, sum(b) / n
    sa = sum((x - ma) ** 2 for x in a)
    sb = sum((y - mb) ** 2 for y in b)
    if sa <= 0 or sb <= 0:
        return None
    return sum((x - ma) * (y - mb) for x, y in zip(a, b, strict=True)) / math.sqrt(sa * sb)


def spearman(a: Sequence[float], b: Sequence[float]) -> float | None:
    return pearson(ranks(a), ranks(b)) if len(a) >= 3 else None


def cruciality(runs: Sequence[SeedRun], n_luts: int) -> list[float | None]:
    """The cruciality index of each LUT: the Pearson correlation over the runs of the delay of
    the longest path through the LUT (criticality x CPD) with the CPD, defined when at least
    ``MIN_CRUC`` runs give the LUT a value and both series vary."""
    out: list[float | None] = [None] * n_luts
    for i in range(n_luts):
        delay: list[float] = []
        cpd: list[float] = []
        for run in runs:
            c = run.crit[i]
            if c >= 0:
                delay.append(c / 1000.0 * run.wall.cpd_ns)
                cpd.append(run.wall.cpd_ns)
        if len(delay) >= MIN_CRUC:
            out[i] = pearson(delay, cpd)
    return out


# ---------------------------------------------------------------- balls


def components(members: set[int], adj: Sequence[set[int]]) -> list[list[int]]:
    """Connected components of ``members``, largest first (ties in order of the lowest LUT)."""
    seen: set[int] = set()
    comps: list[list[int]] = []
    for start in sorted(members):
        if start in seen:
            continue
        comp, stack = [], [start]
        seen.add(start)
        while stack:
            x = stack.pop()
            comp.append(x)
            for y in adj[x]:
                if y in members and y not in seen:
                    seen.add(y)
                    stack.append(y)
        comps.append(comp)
    comps.sort(key=len, reverse=True)
    return comps


# ---------------------------------------------------------------- the wall over seeds


def wall_over_seeds(runs: Sequence[SeedRun]) -> dict[str, Any]:
    """Median, min and max over the runs of each wall metric; the class of the median wall;
    the share of runs in which each word is in the 5 % wall. ``words5`` is the spread of the
    word count at 5 %; the per-word list is ``word_freq5``."""
    n = len(runs)
    records = [r.wall.record() for r in runs]
    out: dict[str, Any] = {"runs": n}
    for name in WALL_METRICS:
        values: list[float | None] = []
        for rec in records:
            for part in ("wall", "provenance", "ties"):
                if name in rec[part]:
                    values.append(rec[part][name])
        out[name] = walls.spread(values)
    out["cpd_ns"] = walls.spread([r.wall.cpd_ns for r in runs])
    h5 = out["h5"]["median"]
    out["class"] = walls.wall_class(h5) if h5 is not None else None
    out["class_runs"] = dict(Counter(r.wall.klass for r in runs))
    labels: dict[str, str] = {}
    for r in runs:
        labels.update(r.wall.labels)
    in_wall = Counter(k for r in runs for k in r.wall.words[5])
    out["word_freq5"] = [
        {"word": k, "label": labels.get(k, k), "runs": c, "share": c / n,
         "endpoints_median": walls.median(r.wall.words[5][k] for r in runs
                                          if k in r.wall.words[5])}
        for k, c in sorted(in_wall.items(), key=lambda kv: (-kv[1], kv[0]))]
    worst = Counter(r.wall.worst_word for r in runs)
    top, count = worst.most_common(1)[0]
    out["worst_word"] = {"word": top, "label": labels.get(top, top), "share": count / n,
                         "distinct": len(worst)}
    return out


# ---------------------------------------------------------------- criticality, balls, ties


@dataclass
class LutStats:
    s_n: list[int]
    s_c: list[int]
    rho_n: list[float]
    rho_c: list[float]
    cruc: list[float | None]
    ball_of: dict[int, int]
    balls: list[list[int]]
    wall_runs: list[int]
    core: set[int]


def lut_stats(runs: Sequence[SeedRun], net: walls.Netlist, adj: Sequence[set[int]]) -> LutStats:
    """The per-LUT numbers over the runs (needs at least ``MIN_SEEDS_BALLS`` runs to mean much)."""
    n, n_luts = len(runs), len(net.luts)
    s_n, s_c = [0] * n_luts, [0] * n_luts
    wall_runs = [0] * n_luts
    for run in runs:
        for i, c in enumerate(run.crit):
            s_n[i] += c >= NEAR_CRITICAL
        for i in set(run.wall.worst_luts):
            s_c[i] += 1
        for i in {i for p in run.wall.wall_paths[5] for i in p}:
            wall_runs[i] += 1
    rho_n = [rho(s, n) for s in s_n]
    members = {i for i, r in enumerate(rho_n) if r >= BALL_RHO}
    balls = components(members, adj)
    ball_of = {i: b for b, comp in enumerate(balls) for i in comp}
    core = {i for i, c in enumerate(wall_runs) if c >= CORE_SHARE * n and c > 0}
    return LutStats(s_n, s_c, rho_n, [rho(s, n) for s in s_c], cruciality(runs, n_luts),
                    ball_of, balls, wall_runs, core)


def wall_ball_ties(runs: Sequence[SeedRun], st: LutStats) -> dict[str, Any]:
    """How the 5 % wall lies on the balls: medians over the runs, and the core of the wall."""
    members = set(st.ball_of)
    in_ball: list[float | None] = []
    on_wall: list[float | None] = []
    path_share: list[float | None] = []
    wall_balls: list[float | None] = []
    for run in runs:
        sets = [set(p) for p in run.wall.wall_paths[5] if p]
        on = set().union(*sets) if sets else set()
        both = on & members
        in_ball.append(len(both) / len(on) if on else None)
        on_wall.append(len(both) / len(members) if members else None)
        path_share.append(sum(1 for s in sets if s & members) / len(sets) if sets else None)
        wall_balls.append(len({st.ball_of[i] for i in both}))
    core_in = st.core & members
    return {
        "wall_luts_in_ball5": walls.spread(in_ball), "ball_luts_on_wall5": walls.spread(on_wall),
        "wall_paths_in_ball5": walls.spread(path_share), "wall_balls5": walls.spread(wall_balls),
        "core5": {"luts": len(st.core), "in_ball": len(core_in),
                  "balls": len({st.ball_of[i] for i in core_in}),
                  "share_of_ball_luts": len(core_in) / len(members) if members else None}}


def over_seeds_balls(runs: Sequence[SeedRun], st: LutStats, n_luts: int) -> dict[str, Any]:
    sizes = [len(b) for b in st.balls]
    return {"rho_n_threshold": BALL_RHO, "count": len(st.balls),
            "main_luts": sizes[0] if sizes else 0,
            "main_share_of_design": sizes[0] / n_luts if sizes and n_luts else 0.0,
            "ball_luts": sum(sizes), "sizes": sizes[:BALL_SIZES],
            "hot": sum(1 for i in range(n_luts) if rho_class(st.s_n[i], len(runs)) == "hot")}


def cruciality_summary(st: LutStats) -> dict[str, Any]:
    ever = [i for i, c in enumerate(st.cruc) if c is not None and st.s_n[i] > 0]
    out: dict[str, Any] = {"defined": sum(1 for c in st.cruc if c is not None),
                           "ever_near_critical": len(ever)}
    if len(ever) >= MIN_SPEARMAN:
        values = [st.cruc[i] or 0.0 for i in ever]
        out["spearman_vs_rho_n"] = spearman(values, [st.rho_n[i] for i in ever])
        out["spearman_vs_rho_c"] = spearman(values, [st.rho_c[i] for i in ever])
    return out


def seeds_record(runs: Sequence[SeedRun], net: walls.Netlist,
                 adj: Sequence[set[int]]) -> tuple[dict[str, Any], LutStats | None]:
    """The record over N runs (key ``seeds`` of the walls file) and the per-LUT numbers when
    N is large enough for them."""
    n = len(runs)
    notes: list[str] = []
    rec: dict[str, Any] = {"runs": n, "seeds_needed": SEEDS_NEEDED,
                           "wall": wall_over_seeds(runs)}
    st: LutStats | None = None
    if n < MIN_SEEDS_BALLS:
        notes.append(f"{n} runs: balls, rho and cruciality need at least {MIN_SEEDS_BALLS}")
    else:
        st = lut_stats(runs, net, adj)
        rec["balls"] = over_seeds_balls(runs, st, len(net.luts))
        rec["wall_ball"] = wall_ball_ties(runs, st)
        rec["cruciality"] = cruciality_summary(st)
        if n < RECOMMENDED_SEEDS:
            notes.append(f"{n} runs: cruciality and the main ball are steady from "
                         f"{RECOMMENDED_SEEDS} runs")
    rec["notes"] = notes
    return rec, st


# ---------------------------------------------------------------- files


SEED_WORDS_HEADER = ("word", "label", "runs_in_wall5", "share_of_runs", "endpoints_median")
LUT_HEADER = ("lut", "provenance_name", "hdl", "s_N", "s_C", "rho_N", "rho_N_lo90", "rho_N_hi90",
              "rho_C", "class_N", "ball", "cruciality", "wall5_runs", "core")


def seed_words_rows(wall: dict[str, Any]) -> list[tuple[str, ...]]:
    return [(w["word"], w["label"], str(w["runs"]), f"{w['share']:.3f}",
             f"{w['endpoints_median']:g}") for w in wall["word_freq5"]]


def lut_rows(net: walls.Netlist, st: LutStats, namer: walls.Namer,
             n: int) -> list[tuple[str, ...]]:
    """One row per LUT: the HDL provenance name, rho_N, rho_C, class, ball, cruciality."""
    rows: list[tuple[str, ...]] = []
    for i, name in enumerate(net.luts):
        low, high = interval90(st.s_n[i], n)
        prov, where = namer.lut_name(name)
        cruc = st.cruc[i]
        ball = st.ball_of.get(i)
        rows.append((name, prov, where, str(st.s_n[i]), str(st.s_c[i]), f"{st.rho_n[i]:.4f}",
                     f"{low:.4f}", f"{high:.4f}", f"{st.rho_c[i]:.4f}", rho_class(st.s_n[i], n),
                     "" if ball is None else str(ball), "" if cruc is None else f"{cruc:.4f}",
                     str(st.wall_runs[i]), "1" if i in st.core else "0"))
    return rows
