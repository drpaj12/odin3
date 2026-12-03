"""walls: the slack wall of one routed VPR run (docs/user/slack-walls.md).

Input: the setup timing report of a routed run (``report_timing.setup.rpt``, many paths), the
routed critical path delay, the mapped BLIF and its version 2 name map. Output: a ``RunWall``,
the numbers of one run:

* wall height h(x) = endpoints within x % of the critical path delay (CPD) of the least slack,
  x = 1, 2, 5, 10, the wall shape d10 and the class (tall, medium, short);
* the HDL words of the wall endpoints and how many bits each word has;
* the ties inside the wall: the trunk share and the exact break size, the fewest LUTs whose
  removal cuts every wall path (maximum flow, Menger's theorem);
* the headroom sentence and the connection wall.

The seed statistics (balls, criticality index, cruciality index) are in ``walls_seeds``; the
files and the flow hook are in ``walls_flow``. Standard library only.
"""

from __future__ import annotations

import csv
import gzip
import math
import re
import statistics
from collections import Counter, deque
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO, Any

import name_map_v2

XS = (1, 2, 5, 10)  # the wall margins, per cent of CPD
TIE_XS = (2, 5)  # the margins the ties and the headroom are computed for
WORD_XS = (2, 5, 10)  # the margins the words are counted for
WINDOW = 10.0  # the widest margin, per cent
EPS = 1e-9  # slack tolerance, per cent of CPD
TALL, MEDIUM = 10, 4  # h(5) at or above: tall, medium
D_RANK = 10  # d10: the rank of the endpoint whose distance is the shape number
TOP_WORDS = 5
VPR_DEFAULT_PATHS = 100  # the paths VPR reports when --timing_report_npaths is not given
ORIGIN_SEARCH_LIMIT = 4000  # records visited when looking for a source location
INF = 10 ** 9

_NODE = re.compile(r"^(\S+) \((\S+?)\)(?: \[[^\]]*\])?\s+(-?[\d.]+)\s+(-?[\d.]+)\s*$")
_SLACK = re.compile(r"^slack \((?:MET|VIOLATED)\)\s+(-?[\d.]+)")
_HEAD = re.compile(r"^#Timing report of worst (\d+) path")
_CLOCKED = re.compile(r"clocked by ([^\s)]+)")
REMOVAL_TIE_NOTE = ("0.0: a path with the same slack as the worst one shares no LUT with it, or "
                    "the worst path has no LUT; fixing the worst path alone gains nothing")
MULTI_CLOCK_NOTE = ("the wall is over all clock domains together: slack is relative to the "
                    "least slack of any domain")
_BIT = re.compile(r"^(.*)\[(\d+)\]$")


class WallError(Exception):
    """An input the wall measure cannot use."""


def wall_class(h5: float) -> str:
    """tall (h(5) >= 10), medium (4 to 9) or short (3 or less)."""
    return "tall" if h5 >= TALL else ("medium" if h5 >= MEDIUM else "short")


# ---------------------------------------------------------------- the netlist


@dataclass
class Netlist:
    """The LUTs of a mapped BLIF: a LUT is a ``.names`` with two or more inputs."""

    luts: list[str] = field(default_factory=list)  # output names, sorted
    index: dict[str, int] = field(default_factory=dict)
    inputs: dict[str, list[str]] = field(default_factory=dict)  # LUT output -> input nets
    fanout: dict[str, int] = field(default_factory=dict)  # LUT output -> lines that read the net


def read_netlist(blif: Path) -> Netlist:
    text = blif.read_text(errors="replace").replace("\\\n", " ")
    gates: dict[str, list[str]] = {}
    reads: Counter[str] = Counter()  # nets read per line (a net read twice by a line counts once)
    for line in text.splitlines():
        words = line.split()
        if not words:
            continue
        if words[0] == ".names" and len(words) >= 2:
            if len(words) >= 4:
                gates[words[-1]] = words[1:-1]
            reads.update(set(words[1:-1]))
        elif words[0] == ".latch" and len(words) >= 2:
            reads[words[1]] += 1
        elif words[0] in (".subckt", ".gate"):
            reads.update({w.partition("=")[2] for w in words[2:] if "=" in w})
        elif words[0] == ".outputs":
            reads.update(set(words[1:]))
    net = Netlist(luts=sorted(gates), inputs=gates, fanout={o: reads[o] for o in gates})
    net.index = {name: i for i, name in enumerate(net.luts)}
    return net


def lut_adjacency(net: Netlist) -> list[set[int]]:
    """For each LUT the LUTs joined to it by a net (either direction)."""
    adj: list[set[int]] = [set() for _ in net.luts]
    for out, ins in net.inputs.items():
        o = net.index[out]
        for name in ins:
            i = net.index.get(name)
            if i is not None:
                adj[o].add(i)
                adj[i].add(o)
    return adj


# ---------------------------------------------------------------- the setup report


@dataclass(frozen=True)
class PathRec:
    """One path of the setup report: slack (ns), the end points and the LUTs in path order."""

    slack: float
    start: str
    end: str
    luts: tuple[int, ...]


@dataclass
class SetupReport:
    paths: list[PathRec]
    header_n: int | None  # the "worst N paths" of the report header
    clocks: frozenset[str] = frozenset()  # clock names in the "clocked by" of the path ends


def _open_text(path: Path) -> IO[str]:
    if str(path).endswith(".gz"):
        return gzip.open(path, "rt", errors="replace")
    return path.open(errors="replace")


class _PathBuilder:
    """The lines of one ``#Path`` section."""

    def __init__(self, luts: dict[str, int]) -> None:
        self.luts = luts
        self.slack: float | None = None
        self.start = ""
        self.end = ""
        self.chain: list[int] = []
        self.arrival = True
        self.clocks: set[str] = set()

    def feed(self, line: str) -> None:
        if line.startswith(("Startpoint:", "Endpoint")):
            self.clocks.update(_CLOCKED.findall(line))
        if line.startswith("Startpoint:"):
            self.start = line.split()[1] if len(line.split()) > 1 else ""
        elif line.startswith("Endpoint"):
            parts = line.split()
            self.end = parts[2] if len(parts) > 2 else ""
        elif line.startswith("slack ("):
            m = _SLACK.match(line)
            self.slack = float(m.group(1)) if m else None
        elif self.arrival:
            if line.startswith("data arrival time"):
                self.arrival = False
            elif "(.names)" in line:
                self._lut(line)

    def _lut(self, line: str) -> None:
        m = _NODE.match(line.rstrip("\n"))
        if m is None or m.group(2) != ".names":
            return
        atom = m.group(1).rpartition(".")[0]
        idx = self.luts.get(atom)
        if idx is not None and (not self.chain or self.chain[-1] != idx):
            self.chain.append(idx)

    def done(self) -> PathRec | None:
        if self.slack is None:
            return None
        return PathRec(self.slack, self.start, self.end, tuple(self.chain))


def read_setup_report(path: Path, luts: dict[str, int]) -> SetupReport:
    """The paths of a setup report (plain or ``.gz``). ``luts`` maps LUT atom names to indexes;
    a ``.names`` atom not in it (a constant or a buffer) is not a LUT and is left out of the
    path. A path with no slack line (a cut-off report) is dropped."""
    paths: list[PathRec] = []
    header: int | None = None
    cur: _PathBuilder | None = None
    clocks: set[str] = set()
    with _open_text(path) as fh:
        for line in fh:
            if line.startswith("#Timing report"):
                m = _HEAD.match(line)
                header = int(m.group(1)) if m else header
            elif line.startswith("#Path "):
                rec = cur.done() if cur else None
                if rec is not None:
                    paths.append(rec)
                if cur is not None:
                    clocks |= cur.clocks
                cur = _PathBuilder(luts)
            elif cur is not None:
                cur.feed(line)
    rec = cur.done() if cur else None
    if rec is not None:
        paths.append(rec)
    if cur is not None:
        clocks |= cur.clocks
    if not paths:
        raise WallError(f"{path}: no path with a slack line (not a VPR setup timing report?)")
    return SetupReport(paths, header, frozenset(clocks))


# ---------------------------------------------------------------- the HDL words


@dataclass(frozen=True)
class Word:
    """The HDL word of an endpoint. ``key`` is the statement level (primary), ``cell`` the
    Odin III cell level (secondary), ``mapped`` whether the name map knew the endpoint."""

    key: str
    cell: str
    label: str
    mapped: bool


def endpoint_atom(end: str) -> tuple[str, bool]:
    """The atom name of a report endpoint and whether it is an output pad."""
    if end.startswith("out:"):
        atom = end[4:]
        return (atom.rpartition(".")[0] if ".outpad" in atom else atom), True
    return end.rpartition(".")[0] or end, False


class Namer:
    """Words of endpoints from a name map (None: every endpoint is its own unmapped word)."""

    def __init__(self, nm: name_map_v2.NameMap | None) -> None:
        self.nm = nm
        self._memo: dict[str, Word] = {}

    def word(self, end: str) -> Word:
        found = self._memo.get(end)
        if found is None:
            found = self._memo[end] = self._make(end)
        return found

    def _make(self, end: str) -> Word:
        atom, pad = endpoint_atom(end)
        bit = _BIT.match(atom)
        if bit:
            key = ("out:" if pad else "reg:") + bit.group(1)
            return Word(key, key, ("output " if pad else "register ") + bit.group(1), True)
        obj = self.nm.atom(atom) if self.nm is not None else None
        if obj is None or not obj.records:
            return Word("u:" + atom, "u:" + atom, "unmapped " + atom, False)
        assert self.nm is not None
        where = f"{obj.file}:{obj.line}" if obj.file else self._leaf(obj)
        pre = "pad" if pad else ""
        key = f"{pre}stmt:{where}" if where else f"{pre}stmt:rec{obj.records[0]}"
        label = ("pad " if pad else "") + (where or f"record {obj.records[0]}")
        return Word(key, f"{pre}rec:{obj.records[0]}", label, True)

    def _leaf(self, obj: name_map_v2.MapObject) -> str:
        """``file:line`` of the first record (breadth first through the parents, starting at
        the object's own record) that has an origin; empty when there is none."""
        assert self.nm is not None
        records = self.nm.records
        queue = deque(obj.records[:1])
        seen: set[int] = set()
        while queue and len(seen) < ORIGIN_SEARCH_LIMIT:
            number = queue.popleft()
            if number in seen or not 1 <= number <= len(records):
                continue
            seen.add(number)
            rec = records[number - 1]
            span = name_map_v2.span_of(rec.origins[0], self.nm.files) if rec.origins else None
            if span is not None:
                return span.short
            queue.extend(rec.parents)
        return ""

    def lut_name(self, atom: str) -> tuple[str, str]:
        """(provenance name, ``file:line``) of a LUT atom; empty strings when unmapped."""
        obj = self.nm.atom(atom) if self.nm is not None else None
        if obj is None:
            return "", ""
        where = f"{obj.file}:{obj.line}" if obj.file else self._leaf(obj)
        return obj.full or obj.name, where


# ---------------------------------------------------------------- ties: trunk and break size


class Dinic:
    """Maximum flow with unit and infinite capacities (iterative, no recursion)."""

    def __init__(self, n: int) -> None:
        self.n = n
        self.graph: list[list[int]] = [[] for _ in range(n)]
        self.to: list[int] = []
        self.cap: list[int] = []

    def add(self, u: int, v: int, cap: int) -> None:
        self.graph[u].append(len(self.to))
        self.to.append(v)
        self.cap.append(cap)
        self.graph[v].append(len(self.to))
        self.to.append(u)
        self.cap.append(0)

    def _levels(self, s: int) -> list[int]:
        level = [-1] * self.n
        level[s] = 0
        queue = deque([s])
        while queue:
            u = queue.popleft()
            for e in self.graph[u]:
                if self.cap[e] > 0 and level[self.to[e]] < 0:
                    level[self.to[e]] = level[u] + 1
                    queue.append(self.to[e])
        return level

    def _augment(self, s: int, t: int, level: list[int], it: list[int]) -> int:
        """One augmenting path of the level graph (0 when there is none)."""
        path: list[int] = []
        u = s
        while u != t:
            advanced = False
            while it[u] < len(self.graph[u]):
                e = self.graph[u][it[u]]
                v = self.to[e]
                if self.cap[e] > 0 and level[v] == level[u] + 1:
                    path.append(e)
                    u = v
                    advanced = True
                    break
                it[u] += 1
            if not advanced:
                if not path:
                    return 0
                level[u] = -1  # dead end
                e = path.pop()
                u = self.to[e ^ 1]
                it[u] += 1
        flow = min(self.cap[e] for e in path)
        for e in path:
            self.cap[e] -= flow
            self.cap[e ^ 1] += flow
        return flow

    def maxflow(self, s: int, t: int) -> int:
        total = 0
        while True:
            level = self._levels(s)
            if level[t] < 0:
                return total
            it = [0] * self.n
            while True:
                got = self._augment(s, t, level, it)
                if got == 0:
                    break
                total += got


def min_vertex_cut(paths: Sequence[Sequence[int]]) -> tuple[int, int, int]:
    """(break size, paths with no LUT, LUT nodes) of the wall paths ``paths`` (LUT indexes in
    path order). The union of the paths is a directed graph over LUTs (an edge for each pair of
    consecutive LUTs); a super source feeds the first LUT of every path and the last LUT feeds a
    super sink; every LUT is split into in and out with capacity 1. The maximum flow is the
    fewest LUTs whose removal cuts every start-to-end connection (Menger). Paths with no LUT
    cannot be cut by a LUT: they are counted, not cut."""
    size, nolut, n, _ = min_vertex_cut_members(paths)
    return size, nolut, n


def min_vertex_cut_members(paths: Sequence[Sequence[int]]
                           ) -> tuple[int, int, int, frozenset[int]]:
    """``min_vertex_cut`` plus the LUTs of one minimum cut: the cut nearest the sources (a LUT
    whose in node the source reaches in the residual graph and whose out node it does not).
    Several minimum cuts can exist; this one is fixed by the rule, not by chance."""
    nolut = sum(1 for p in paths if not p)
    kept = [p for p in paths if p]
    if not kept:
        return 0, nolut, 0, frozenset()
    ids: dict[int, int] = {}
    for p in kept:
        for lut in p:
            ids.setdefault(lut, len(ids))
    n = len(ids)
    source, sink = 2 * n, 2 * n + 1
    graph = Dinic(2 * n + 2)
    for j in range(n):
        graph.add(2 * j, 2 * j + 1, 1)
    edges: set[tuple[int, int]] = set()
    starts = {ids[p[0]] for p in kept}
    ends = {ids[p[-1]] for p in kept}
    for p in kept:
        edges.update((ids[a], ids[b]) for a, b in zip(p, p[1:], strict=False))
    for a, b in sorted(edges):
        graph.add(2 * a + 1, 2 * b, INF)
    for j in sorted(starts):
        graph.add(source, 2 * j, INF)
    for j in sorted(ends):
        graph.add(2 * j + 1, sink, INF)
    size = graph.maxflow(source, sink)
    reach = graph._levels(source)
    by_id = {j: lut for lut, j in ids.items()}
    cut = frozenset(by_id[j] for j in range(n) if reach[2 * j] >= 0 > reach[2 * j + 1])
    return size, nolut, n, cut


def greedy_cut(paths: Iterable[Sequence[int]]) -> int:
    """The greedy hitting set of the paths (the LUT on most paths first). It is only a bound:
    the break size is ``min_vertex_cut``."""
    left = [set(p) for p in paths if p]
    count = 0
    while left:
        best = Counter(i for s in left for i in s).most_common(1)[0][0]
        left = [s for s in left if best not in s]
        count += 1
    return count


def trunk_share(paths: Iterable[Sequence[int]]) -> float | None:
    """The largest share of the paths (those with a LUT) that run through one LUT."""
    sets = [set(p) for p in paths if p]
    if not sets:
        return None
    return Counter(i for s in sets for i in s).most_common(1)[0][1] / len(sets)


# ---------------------------------------------------------------- one run


@dataclass(frozen=True)
class EndpointRec:
    """One wall endpoint (relative slack at most ``WINDOW`` % of CPD): its worst path."""

    atom: str
    pad: bool
    rel_pct: float
    slack_ns: float
    word: str
    label: str
    prov: str
    where: str
    path_index: int  # position of the worst path in the report (0 is the first path printed)


@dataclass
class RunWall:
    """The measures of one routed run. ``record()`` is the JSON form."""

    cpd_ns: float
    endpoints: int
    n_paths: int
    paths_requested: int | None
    truncated: bool
    saturated: list[int]
    h: dict[int, int]
    pw: dict[int, int]
    d10: float
    words: dict[int, Counter[str]]  # x -> endpoints per statement word
    cell_words: dict[int, int]
    mapped: dict[int, float | None]
    labels: dict[str, str]
    worst_word: str
    luts_of_word5: dict[str, set[int]]
    trunk: dict[int, float | None]
    brk: dict[int, int]
    nolut: dict[int, int]
    wall_paths: dict[int, list[tuple[int, ...]]]
    removal_gain_pct: float | None
    clocks: int | None
    rel_of_end: dict[str, float]
    connections: dict[int, int] | None = None
    worst_luts: tuple[int, ...] = ()  # the LUTs of the least-slack path
    endpoint_recs: list[EndpointRec] = field(default_factory=list)  # worst first
    cut_luts: dict[int, frozenset[int]] = field(default_factory=dict)  # x -> LUTs of the cut

    @property
    def klass(self) -> str:
        return wall_class(self.h[5])

    def bits_per_word(self, x: int) -> float | None:
        n = len(self.words[x])
        return self.h[x] / n if n else None

    def max_bits(self, x: int) -> int:
        return max(self.words[x].values(), default=0)

    def bit_symmetric(self, x: int) -> float | None:
        total = sum(self.words[x].values())
        if not total:
            return None
        return sum(c for c in self.words[x].values() if c >= 2) / total

    def top_words(self, x: int = 5) -> list[dict[str, Any]]:
        top = self.words[x].most_common(TOP_WORDS)
        return [{"word": w, "label": self.labels.get(w, w), "endpoints": c} for w, c in top]

    def record(self) -> dict[str, Any]:
        """The ``wall``, ``provenance``, ``ties``, ``headroom`` and ``report`` keys of the
        summary (docs/user/slack-walls.md)."""
        wall: dict[str, Any] = {"cpd_ns": self.cpd_ns, "endpoints": self.endpoints}
        wall.update({f"h{x}": self.h[x] for x in XS})
        wall.update({"share5": self.h[5] / self.endpoints, "d10_pct": self.d10,
                     "class": self.klass, "pw5": self.pw[5], "pw10": self.pw[10]})
        prov = {"words2": len(self.words[2]), "words5": len(self.words[5]),
                "bits_per_word5": self.bits_per_word(5), "max_bits5": self.max_bits(5),
                "bit_symmetric5": self.bit_symmetric(5), "mapped5": self.mapped[5],
                "cell_words5": self.cell_words[5], "worst_word": self.worst_word,
                "worst_word_label": self.labels.get(self.worst_word, self.worst_word),
                "top_words5": self.top_words(5)}
        ties = {"trunk2": self.trunk[2], "trunk5": self.trunk[5], "break2": self.brk[2],
                "break5": self.brk[5], "break_ratio5": self.brk[5] / self.h[5],
                "nolut2": self.nolut[2], "nolut5": self.nolut[5]}
        head: dict[str, Any] = {
            f"gain{x}": {"E": self.h[x], "W": len(self.words[x]), "B": self.brk[x]}
            for x in TIE_XS}
        head["removal_gain_pct"] = self.removal_gain_pct
        if self.removal_gain_pct == 0.0:
            head["removal_gain_note"] = REMOVAL_TIE_NOTE
        report: dict[str, Any] = {
            "paths": self.n_paths, "paths_requested": self.paths_requested,
            "truncated": self.truncated, "saturated_at": self.saturated,
            "clocks": self.clocks, "multi_clock": bool(self.clocks and self.clocks > 1)}
        if report["multi_clock"]:
            report["multi_clock_note"] = MULTI_CLOCK_NOTE
        out: dict[str, Any] = {"label": "single run", "wall": wall, "provenance": prov,
                               "ties": ties, "headroom": head, "report": report}
        if self.connections is not None:
            out["connection_wall"] = {f"c{x}": v for x, v in self.connections.items()}
        return out


def _distinct_endpoints(paths: Sequence[PathRec], rel: Sequence[float]) -> list[int]:
    """Indexes of the worst path of each endpoint, worst first. ``paths`` is sorted by ``rel``."""
    seen: set[str] = set()
    keep: list[int] = []
    for i, p in enumerate(paths):
        if p.end not in seen:
            seen.add(p.end)
            keep.append(i)
    return keep


def _removal_gain(paths: Sequence[PathRec], rel_ns: Sequence[float], cpd: float) -> float | None:
    """Per cent of CPD the design gains if the worst path alone were fixed: the least slack
    (relative to the worst) of the paths that share no LUT with the worst path. A path tied with
    the worst one (equal slack) that shares no LUT gives 0.0, as does a worst path with no LUT
    (it shares nothing with any path): 0.0 reads "fixing the worst path alone gains nothing",
    and ``RunWall.record`` adds ``removal_gain_note`` then."""
    worst = set(paths[0].luts)
    rest = [r for p, r in zip(paths, rel_ns, strict=True) if not worst & set(p.luts)]
    return 100.0 * min(rest) / cpd if rest else None


def measure(report: SetupReport, cpd_ns: float, namer: Namer,
            paths_requested: int | None = None) -> RunWall:
    """The wall of one run (formulas 1 to 6 of docs/user/slack-walls.md)."""
    if cpd_ns <= 0:
        raise WallError("the critical path delay must be positive")
    smin = min(p.slack for p in report.paths)
    order = sorted(range(len(report.paths)), key=lambda i: report.paths[i].slack - smin)
    paths = [report.paths[i] for i in order]
    rel_ns = [p.slack - smin for p in paths]
    rel = [r / cpd_ns * 100.0 for r in rel_ns]
    ends = _distinct_endpoints(paths, rel)
    end_rel = [rel[i] for i in ends]
    h = {x: sum(1 for r in end_rel if r <= x + EPS) for x in XS}
    pw = {x: sum(1 for r in rel if r <= x + EPS) for x in XS}
    d10 = min(WINDOW, end_rel[D_RANK - 1]) if len(end_rel) >= D_RANK else WINDOW
    truncated = len(paths) >= paths_requested if paths_requested else \
        (report.header_n == VPR_DEFAULT_PATHS and len(paths) >= VPR_DEFAULT_PATHS)
    saturated = [x for x in XS if truncated and rel[-1] <= x + EPS]
    run = RunWall(cpd_ns, len(ends), len(paths), paths_requested, truncated, saturated, h, pw,
                  d10, {}, {}, {}, {}, "", {}, {}, {}, {}, {}, None, len(report.clocks) or None,
                  {})
    run.rel_of_end = {paths[i].end: rel[i] for i in ends}
    _words(run, paths, rel, ends, namer)
    for x in TIE_XS:
        wall = [p.luts for p, r in zip(paths, rel, strict=True) if r <= x + EPS]
        run.wall_paths[x] = wall
        run.trunk[x] = trunk_share(wall)
        run.brk[x], run.nolut[x], _, run.cut_luts[x] = min_vertex_cut_members(wall)
    run.removal_gain_pct = _removal_gain(paths, rel_ns, cpd_ns)
    run.worst_luts = paths[0].luts
    run.endpoint_recs = _endpoint_recs(paths, rel, ends, order, namer)
    return run


def _endpoint_recs(paths: Sequence[PathRec], rel: Sequence[float], ends: Sequence[int],
                   order: Sequence[int], namer: Namer) -> list[EndpointRec]:
    """The wall endpoints (within ``WINDOW`` % of CPD), worst first, with their word (the same
    ``Namer.word`` the word counts use), provenance name and the position of the worst path in
    the report. ``order`` maps a sorted path index to its position in the report."""
    out: list[EndpointRec] = []
    for i in ends:
        if rel[i] > WINDOW + EPS:
            break
        atom, pad = endpoint_atom(paths[i].end)
        word = namer.word(paths[i].end)
        prov, where = namer.lut_name(atom)
        out.append(EndpointRec(atom, pad, rel[i], paths[i].slack, word.key, word.label, prov,
                               where, order[i]))
    return out


def _words(run: RunWall, paths: Sequence[PathRec], rel: Sequence[float], ends: Sequence[int],
           namer: Namer) -> None:
    """The statement-level words (and cell-level counts) of the wall endpoints at each margin."""
    for x in WORD_XS:
        inside = [i for i in ends if rel[i] <= x + EPS]
        words = [namer.word(paths[i].end) for i in inside]
        run.words[x] = Counter(w.key for w in words)
        run.cell_words[x] = len({w.cell for w in words})
        known = namer.nm is not None and bool(words)
        run.mapped[x] = (sum(1 for w in words if w.mapped) / len(words)) if known else None
        for w in words:
            run.labels.setdefault(w.key, w.label)
    run.worst_word = namer.word(paths[ends[0]].end).key
    run.labels.setdefault(run.worst_word, namer.word(paths[ends[0]].end).label)
    for i in ends:
        if rel[i] > 5 + EPS:
            break
        key = namer.word(paths[i].end).key
        run.luts_of_word5.setdefault(key, set())
    for p, r in zip(paths, rel, strict=True):
        if r <= 5 + EPS:
            key = namer.word(p.end).key
            run.luts_of_word5.setdefault(key, set()).update(p.luts)


# ---------------------------------------------------------------- the connection wall


def sink_slacks_ns(csv_path: Path) -> list[float]:
    """Every net sink pin slack of ``report_net_timing.csv``, in ns (an infinite slack, which
    VPR prints for an unconstrained pin, is left out)."""
    csv.field_size_limit(1 << 30)
    out: list[float] = []
    with _open_text(csv_path) as fh:
        for row in csv.DictReader(fh):
            for item in (row.get("sinks") or "").split(";"):
                parts = item.rsplit(",", 2)
                if len(parts) < 3:
                    continue
                try:
                    value = float(parts[1]) * 1e9
                except ValueError:
                    continue
                if math.isfinite(value):
                    out.append(value)
    return out


def connection_wall_cpd(csv_path: Path, cpd_ns: float) -> dict[int, int]:
    """c(x) for x in 1, 2, 5, 10: sink pins within x % of CPD of the least sink slack."""
    slacks = sink_slacks_ns(csv_path)
    if not slacks:
        return dict.fromkeys(XS, 0)
    low = min(slacks)
    return {x: sum(1 for s in slacks if s - low <= x / 100.0 * cpd_ns + 1e-9) for x in XS}


# ---------------------------------------------------------------- statistics helpers


def median(values: Iterable[float | None]) -> float | None:
    vals = [v for v in values if v is not None]
    return statistics.median(vals) if vals else None


def spread(values: Iterable[float | None]) -> dict[str, float | None]:
    """median, min and max of the values that exist."""
    vals = [v for v in values if v is not None]
    if not vals:
        return {"median": None, "min": None, "max": None}
    return {"median": statistics.median(vals), "min": min(vals), "max": max(vals)}


# ---------------------------------------------------------------- the words file


WORDS_HEADER = ("word", "label", "endpoints_2pct", "endpoints_5pct", "endpoints_10pct",
                "luts_5pct")


def words_rows(run: RunWall) -> list[tuple[str, ...]]:
    """One row per wall word (a word with an endpoint inside 10 %), most endpoints at 5 % first."""
    keys = set(run.words[10]) | set(run.words[5]) | set(run.words[2])
    order = sorted(keys, key=lambda k: (-run.words[5][k], -run.words[10][k], k))
    return [(k, run.labels.get(k, k), str(run.words[2][k]), str(run.words[5][k]),
             str(run.words[10][k]), str(len(run.luts_of_word5.get(k, ())))) for k in order]


# ---------------------------------------------------------------- the endpoints and trunk files


ENDPOINTS_HEADER = ("endpoint", "pad", "rel_slack_pct", "slack_ns", "word", "label", "prov_name",
                    "file_line", "in1", "in2", "in5", "in10", "worst_path")


def endpoints_rows(run: RunWall) -> list[tuple[str, ...]]:
    """One row per wall endpoint (relative slack at most 10 % of CPD), worst first. ``word`` and
    ``label`` are those of ``walls.tsv``; ``in1`` .. ``in10`` say whether the endpoint is inside
    that margin; ``worst_path`` is the 0-based position of its worst path in the setup report."""
    rows: list[tuple[str, ...]] = []
    for e in run.endpoint_recs:
        flags = ["1" if e.rel_pct <= x + EPS else "0" for x in XS]
        rows.append((e.atom, "1" if e.pad else "0", f"{e.rel_pct:.4f}", f"{e.slack_ns:.4f}",
                     e.word, e.label, e.prov, e.where, *flags, str(e.path_index)))
    return rows


TRUNK_HEADER = ("x", "rank", "atom", "prov_name", "file_line", "paths_through", "share",
                "fanout", "in_min_cut")
TRUNK_TOP = 20


def trunk_rows(run: RunWall, net: Netlist, namer: Namer, top: int = TRUNK_TOP
               ) -> dict[int, list[tuple[str, ...]]]:
    """For x in ``TIE_XS`` the LUTs of the wall paths, most paths through them first (ties by
    atom name), at most ``top``. ``share`` is paths through the LUT over the wall paths that have
    a LUT, so the first row's share is the trunk share T(x). ``fanout`` counts the lines of the
    mapped BLIF that read the LUT output; ``in_min_cut`` is 1 for a LUT of the minimum cut of
    ``min_vertex_cut_members``."""
    out: dict[int, list[tuple[str, ...]]] = {}
    for x in TIE_XS:
        sets = [set(p) for p in run.wall_paths[x] if p]
        count = Counter(i for s in sets for i in s)
        ranked = sorted(count, key=lambda i: (-count[i], net.luts[i]))[:top]
        rows: list[tuple[str, ...]] = []
        for rank, i in enumerate(ranked, 1):
            atom = net.luts[i]
            prov, where = namer.lut_name(atom)
            rows.append((str(x), str(rank), atom, prov, where, str(count[i]),
                         f"{count[i] / len(sets):.4f}", str(net.fanout.get(atom, 0)),
                         "1" if i in run.cut_luts[x] else "0"))
        out[x] = rows
    return out


def trunk_summary(rows: dict[int, list[tuple[str, ...]]], top: int = 3
                  ) -> dict[str, list[dict[str, Any]]]:
    """``trunk2_luts`` and ``trunk5_luts`` of the summary: the first ``top`` LUTs of each."""
    return {f"trunk{x}_luts": [{"atom": r[2], "name": r[3], "file_line": r[4],
                                "share": float(r[6])} for r in rows[x][:top]]
            for x in TIE_XS}
