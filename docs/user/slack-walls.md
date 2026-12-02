# Slack walls and critical balls

How many paths must get faster before a design can run faster? The **slack wall** answers that for one
routed run: it counts the timing endpoints that are almost as slow as the slowest one, names the HDL
statements they come from, and says how many LUTs the paths to them share. With several runs of the same
netlist (several VPR seeds) the **critical balls** say which groups of LUTs are near-critical again and
again, and how the wall lies on them. Both are measured by `odin3-flow --walls` and are circuit
characteristics, like the LUT count or the critical path delay, that a benchmark set can be sorted by.

This page has the definitions, the formulas, the files and the limits. It holds no results for any design.
The files and options are in [Use](#use); the words are in [Definitions](#definitions).

## Use

```
odin3-flow design.v --top top --walls --out run                       # one routed run
odin3-flow design.v --top top --walls --walls-seeds 20 --out run      # runs for seeds 1 to 20
odin3-flow design.v --top top --two-pass --hint-seeds 10 --walls --out run
```

| option | meaning |
|---|---|
| `--walls`, `--no-walls` | measure the slack wall of the routed run (needs VPR and `VTR_ROOT`). Default: off |
| `--walls-paths N` | setup paths VPR reports (`--timing_report_npaths`; default 200000, more than the endpoints of any design the tool has met, so the report holds the worst path of every endpoint) |
| `--walls-seeds N` | VPR runs for seeds 1 to N of the same BLIF (default 1). Seeds 2 to N are extra VPR runs in `vpr-seed<k>/` (the same way `--hint-seeds` makes them). With `--two-pass` the seeds are those of `--hint-seeds` (`--walls-seeds` is ignored with a WARNING), the seeds are in `pass1/vpr-seed<k>/`, and the result is in `pass1/walls/walls.json`: read that file, because the top-level `summary.json` key `walls` then shows pass 2's single run, not the seeds block |
| `--walls-seed-width fixed\|search` | channel width of seeds 2 to N. `fixed` (default): seed 1 does the minimum channel width search and routes at the relaxed width (1.3 times the minimum, or the wider width of a route retry), and seeds 2 to N pack, place and route once at that same W (`--route_chan_width W`, no search). `search`: each seed runs the whole procedure and gets its own W. With `--two-pass` and `--walls`, the extra `--hint-seeds` runs of pass 1 follow the same rule, so the hints of a walls run come from seeds at one W (without `--walls` they search as before) |

`--walls` implies `--prov` (the BLIF VPR reads has hash names and a name map next to it), as `--timing-attr`
does, so the net names in VPR's own files are hash names. It also asks VPR for `report_net_timing.csv`.
`odin3-flow` does not delete anything it writes: the seed directories stay.

**Why off by default.** The wall itself costs little (the walls step reads a text report, and the cost is small
relative to the VPR run). What `--walls` costs is disk and a changed output: the implied `--prov` writes the
provenance step files, the report holds one path per endpoint instead of 100 (a large design with a 200000-path
report can reach hundreds of MB), the net timing report is written, and every extra seed is a whole VPR run with its
own directory (about 4 MB per seed on a design of a few hundred LUTs; more on a large one). A flow that does not
ask for walls should not pay that, and should not see hash names in VPR's files. A sweep that wants the
characteristic sets `--walls` on every run. `--walls-seeds` costs one VPR run per seed: use 5 for the number, 10
or more for balls, 20 where the ball or the cruciality index matters (see [Seeds needed](#seeds-needed)).

Options that do nothing are reported with a WARNING: `--walls-seeds` or `--walls-paths` without `--walls`,
`--walls-seeds` with `--two-pass`, and `--walls` with `--timing-legacy` or `--prov-level 0` (no name map: every
endpoint counts as its own unmapped word, so the word figures mean little and `mapped5` is `null`).

**Files.** All in `<out>/walls/`:

| file | holds |
|---|---|
| `walls.json` | everything below, for run 1, and under `seeds` for N runs |
| `walls.tsv` | one row per wall word of run 1: `word`, `label`, `endpoints_2pct`, `endpoints_5pct`, `endpoints_10pct`, `luts_5pct` (distinct LUTs on the paths to the word's endpoints within 5 %) |
| `endpoints.tsv` | one row per wall endpoint of run 1 (relative slack at most 10 % of CPD), worst first: `endpoint` (atom name), `pad` (1 for an output pad), `rel_slack_pct`, `slack_ns` (of its worst path), `word` and `label` (the same word as in `walls.tsv`), `prov_name` and `file_line` (HDL provenance of the endpoint atom, empty when unknown), `in1`, `in2`, `in5`, `in10` (1 when the endpoint is inside that margin), `worst_path` (0-based position of its worst path in `report_timing.setup.rpt`) |
| `trunk.tsv` | run 1, for x = 2 and 5: the 20 LUTs on most wall paths, `x`, `rank`, `atom`, `prov_name`, `file_line`, `paths_through`, `share` (paths through the LUT over wall paths that have a LUT; rank 1 is the trunk share T(x)), `fanout` (lines of the mapped BLIF that read the LUT output), `in_min_cut` (1 when the LUT is in the exact minimum cut of the break size) |
| `words-seeds.tsv` | N >= 2: per word, the runs in which it is in the 5 % wall, their share and the median endpoint count |
| `luts.tsv` | N >= 10: one row per LUT: atom name, HDL provenance name and `file:line`, `s_N`, `s_C`, `rho_N` with its 90 % interval, `rho_C`, `class_N` (hot, cold, uncertain), `ball` (number, empty outside a ball), `cruciality`, `wall5_runs` (runs in which the LUT is on a 5 % wall path) and `core` |
| `walls.log` | `ok` (after any WARNING lines), or why the step failed |

`summary.json` gets the key `walls` with `label` (`single run`), `wall`, `provenance`, `ties`, `headroom`,
`report`, `connection_wall`, `channel_width`, `name_map` (false when the run had no name map), `failed_seeds`, `files`, and a short `seeds` block. `wall` has `cpd_ns`, `endpoints`, `h1`,
`h2`, `h5`, `h10`, `share5`, `d10_pct`, `class`, `pw5`, `pw10`. `provenance` has `words2`, `words5`,
`bits_per_word5`, `max_bits5`, `bit_symmetric5`, `mapped5`, `cell_words5`, `worst_word`,
`worst_word_label`, `top_words5`. `ties` has `trunk2`, `trunk5`, `break2`, `break5`, `break_ratio5`,
`nolut2`, `nolut5`, `trunk2_luts` and `trunk5_luts` (the three LUTs of `trunk.tsv` with the most wall paths: `atom`, `name`, `file_line`, `share`). `headroom` has `gain2` and `gain5` (each `E`, `W`, `B`) and `removal_gain_pct`; a value of 0.0 means that
fixing the worst path alone gains nothing (a path with equal slack shares no LUT with it, or it has no LUT) and
`removal_gain_note` says so. `report` says how many paths the report holds, how many VPR was asked for (at
least 100, VPR's default), whether it was cut (`truncated`), for which margins a count may be a lower bound
(`saturated_at`), and the number of clocks (`clocks`, `multi_clock`).

`endpoints.tsv` and `trunk.tsv` come from the one routed run, so the words and the trunk are named exactly
with no extra seeds (`luts.tsv` still needs N >= 10 and adds the ball view). Both use the same word rule as
`walls.tsv`, so the endpoint counts per word at 2, 5 and 10 % add up to its columns. Several minimum cuts can
exist; `in_min_cut` marks the cut nearest the path starts, and it is always the same cut for the same input.
The files hold LUTs of the first run only; a design with fewer than 20 wall LUTs has fewer rows.

`walls_flow.py --blif top.blif --map top.blif.names --run-dir vpr/run [--run-dir ...] --out DIR` makes the same
files from VPR runs that exist already (seed 1 first).

## Definitions

The terms with a name of ours are marked (ours); the ideas they borrow are credited in
[Where the ideas come from](#where-the-ideas-come-from).

**Critical path delay (CPD).** The clock period VPR reports after routing, in ns (the line `Final critical
path delay (least slack)`).

**Endpoint.** The sink of a timing path: a flip-flop data pin, a memory or hard-block input pin, or an
output pad. **Slack** of a path: required time minus arrival time (VPR's `slack` line). The **least slack**
is the slack of the worst path. The **relative slack** of an endpoint is its slack (the worst path to it)
minus the least slack, as a percentage of CPD. The worst endpoint has relative slack 0.

**LUT.** A mapped `.names` with two or more inputs. One-input buffers and constants are not LUTs.

**Slack wall (ours).** The pile of endpoints, and the paths to them, whose relative slack is small. If the
pile is tall, the clock cannot get faster unless many paths get faster together.

**Wall height h(x).** The number of endpoints with relative slack at most x % of CPD, for x = 1, 2, 5, 10.
The worst endpoint counts, so h(x) is at least 1. The **share** H(x) is h(x) divided by E, the number of
endpoints in the report. The **path wall** pw(x) counts paths instead of endpoints. One endpoint can have
several paths in the report; heights count endpoints (each by its worst path).

**Wall shape d10.** The relative slack of the 10th worst endpoint, at most 10 (it is 10 when fewer than 10
endpoints are within 10 %). Read it as "the 10th worst endpoint is d10 % of CPD behind the worst one". A
small d10 is a tall, steep wall; 10 is a short one.

**Class.** From h(5): **tall** at 10 or more endpoints, **medium** at 4 to 9, **short** at 3 or fewer. The
class of one run is labelled `single run`: it is a flag, and the class of the median over seeds is the
better statement.

**HDL word and wall words.** The word of an endpoint says which piece of source it comes from:

* an endpoint whose atom the netlist kept as `base[idx]` (a register or an output pad) has the word `base`
  (a register or output name);
* any other endpoint (a hashed name) has the word `file:line`, the source statement the name map gives the
  object (its own file and line, else the first source location found by walking the provenance records
  upwards).

A statement can make many bits, and several registers assigned on one line share a word. The **wall words**
are the words of the endpoints inside the wall. W(x) is how many there are; **bits per word** is h(x) / W(x);
**max bits** is the most endpoints in one word. The **bit-symmetric share** is the share of wall endpoints
whose word has at least two endpoints in the same wall (the wall is bits of the same statement). The
**mapping coverage** (`mapped5`) is the share of wall endpoints the name map knows. The **worst word** is
the word of the least-slack endpoint. `cell_words5` counts the words again with the Odin III provenance
record of the object in place of `file:line` (one RTL cell), as a second view.

**Trunk (ours).** The stretch of logic that many wall paths share. The **trunk share** T(x) is the largest
share of the wall paths (those with at least one LUT) that run through one LUT.

**Break size (ours).** The fewest LUTs whose removal cuts every wall path. To lower CPD by x % every path in
the wall must get faster, so at least this many LUTs, or the wires between them, must change. It is
computed exactly. The union of the wall paths is a directed graph over LUTs (an edge for each pair of
consecutive LUTs on a path); a super source feeds the first LUT of every path, and the last LUT of every path
feeds a super sink. Every LUT is split into an in node and an out node joined by an edge of capacity 1;
the other edges have unlimited capacity. The maximum flow from source to sink equals the fewest LUTs whose
removal disconnects them (Menger's theorem), found with Dinic's algorithm. Because the union graph can
contain paths the report does not list (two listed paths can cross), the break size cuts every connection of
the union graph, so it is at least the fewest LUTs that hit every listed path; it is the number to quote
for "through how many shared LUTs". The greedy hitting set (take the LUT on most paths, remove its paths,
repeat) is a different bound and can be smaller or larger. A path with no LUT (flip-flop to flip-flop, or
through a hard block only) cannot be cut by removing a LUT: `nolut(x)` counts them and they are left out
of the break size. The **break ratio** B(x) / h(x) is near 1 when every endpoint needs its own fix and near
0 when one trunk serves all.

**Headroom sentence.** "To gain x % of CPD speed up h(x) endpoints in W(x) HDL words through at least B(x)
shared LUTs", for x = 2 and 5. `removal_gain_pct` is how much CPD would fall if the worst path alone were
fixed: the least relative slack, as a percentage of CPD, among the paths that share no LUT with the worst
path.

**Connection wall (optional).** c(x) is the number of net sink pins whose slack is within x % of CPD of the
least sink slack in `report_net_timing.csv`. It counts wires, so it is larger than the endpoint wall.

**Critical ball (ours).** A connected group of LUTs, joined by the nets between them, that is near-critical
in many of the runs. The wall counts paths; the ball says how the counted paths are tied together. The same
wall height can be thirty independent bit paths (many balls, no single fix) or thirty paths through one
trunk (one ball, one fix point). Formally, with N runs:

* **Criticality of a LUT in one run** = 1 minus (the LUT's least pin slack minus the least slack of the run)
  divided by CPD, clamped to 0 to 1. This is VPR's criticality in the sense of Marquardt, Betz and Rose
  (their Equation 6), taken from the routed net timing; it is a number from slack, not a probability.
  **Near-critical** means 0.80 or more (stored in permille). The **critical set** of a run is the LUTs on
  the single worst path.
* **Criticality index rho_N** of a LUT = (0.5 + s_N) / (1 + N), where s_N is the number of runs in which the
  LUT is near-critical: the posterior mean of the probability of being near-critical with a Beta(0.5, 0.5)
  prior. **rho_C** is the same with s_C, the runs in which the LUT is on the worst path. The 90 % interval is
  the 5 % and 95 % quantiles of Beta(0.5 + s, 0.5 + N - s). A LUT is **hot** when the lower end is above
  0.5, **cold** when the upper end is below 0.05, otherwise uncertain.
* A **ball** is a connected component, over the nets between two LUTs, of the LUTs with rho_N at least 0.20.
  Reported: the number of balls, the largest (LUTs and its share of the design), and all ball LUTs.
* **Wall and ball together**, per run for the 5 % wall: the share of wall LUTs that are in a ball, the share
  of ball LUTs that are on the wall, the share of wall paths that touch a ball, and the number of distinct
  balls the wall touches (medians over the runs). The **core** of the wall is the LUTs on a 5 % wall path in
  at least 30 % of the runs.

**Cruciality index.** For a LUT, the Pearson correlation over the runs between the delay of the longest path
through it (its criticality times CPD) and CPD: how much the total moves when the LUT's path moves. It is
defined when at least 10 runs give the LUT a value and both series vary. Williams argues that the criticality
index alone is too narrow and brings in cruciality (see below). Who first gave the correlation form is not
settled here, so the definition above is ours for placement as the source of randomness. It is a different
ranking from rho_N and rho_C, not a stand-in for them.

## From N seeds

With `--walls-seeds N` (or `--hint-seeds N` with `--two-pass`) the wall of each run is measured, then:

* `seeds.wall`: for h(1), h(2), h(5), h(10), d10, the break sizes, the word counts (`words2`, `words5`:
  median, min, max), bits per word, max bits, trunk share and CPD, the median, minimum and maximum over the
  runs; the class of the median wall and the class counts; `word_freq5`: for each word the share of runs in
  which it is in the 5 % wall; the share of runs whose worst word is the most common one.
* Only the seeds that routed count. A fixed-W seed that does not route is listed in `failed_seeds` (`seed`,
  `W`, `reason`), `seeds.runs` is the number that routed, and `seeds_requested` and `seeds_routed` in
  `walls.json` give both numbers. The step fails only when seed 1 itself has no wall.
* with N at least 10: `seeds.balls`, `seeds.wall_ball`, `seeds.cruciality` and `luts.tsv`.
* `seeds.seeds_needed` and `seeds.notes` repeat the guidance below and say when N is too small for a part.

### Seeds needed

* One run gives a flag: the class and the order of designs by wall, not the exact count.
  Quote the median of 5 runs for the number, and 10 runs to be confident of the class.
* The break size is steadier than the height: 5 runs for the number.
* Balls: 10 runs for the ball count and which LUTs are hot, 20 runs for the size of the largest ball.
* Cruciality: 20 runs (10 is the least the index is defined for).

Below 10 runs the tool writes the wall over seeds and no balls, rho or cruciality, and says so in
`seeds.notes`.

## Limits

* **Window.** The setup report holds the worst path of each endpoint, and the wall is measured out to 10 %.
  If the report is cut (`report.truncated`) a count whose margin the last path still lies inside
  (`saturated_at`) may be a lower bound. Raise `--walls-paths` then.
* **Seeds.** By default (`--walls-seed-width fixed`) seeds 2 to N are separate runs on the same BLIF at the
  channel width seed 1 routed at, so the wall over seeds is run-to-run variation of pack, place and route
  at one W, as in a fixed-W placement-seed study. If a seed does not route at that W it is skipped, recorded in
  `failed_seeds` and left out of the statistics (with `--two-pass` it is also skipped with a WARNING and the
  hints use the seeds that routed); try `search` if many fail.
  With `--walls-seed-width search` each seed runs the whole VPR procedure (minimum channel width search,
  route at 1.3 times it, retries) and the W can differ between seeds. The W of every seed is in
  `channel_width.per_seed` of `walls.json` (`channel_width.mode` is `fixed`, `search` or `single run`).
* **One clock.** Slack is relative to the least slack of the run (VPR's unconstrained-clock report). A
  statement about "within x % of CPD" is about the critical path delay, not about a target period.
  A multi-clock design is flagged (`report.clocks` is the number of clocks named in the report,
  `report.multi_clock` is true): its wall is over all clock domains together. Hold slack and power are out of
  scope.
* **Words are statements.** Odin III hashes net names, so most words are `file:line`. Several registers
  assigned on one line, and replicas of one module, count as one word. The provenance depth changes which
  statement a hashed name maps to for some endpoints (the numbers of the wall do not change); the default
  `--prov` depth is the one the definitions were fixed on.
* **Break size.** It counts LUTs. Wall paths that run only through hard blocks or wires (`nolut`) are not
  cut by it; read `nolut` next to it.
* **Cruciality** is undefined for a LUT whose criticality or the CPD does not vary, and for fewer than 10
  values. The ball threshold (rho_N at least 0.20) is a choice; the ball count depends on it.
* **Single run.** One run is a single placement and a single route. Its class is a flag.

## Where the ideas come from

* **The wall.** Bai, Visweswariah, Strenski and Hathaway, "Uncertainty-aware circuit optimization", DAC 2002
  (DOI 10.1109/DAC.2002.1012594) write that well-tuned circuits have many equally critical paths that form a
  "wall" in the slack histogram, and speak of the height of the wall. They use it as a figure of speech. The
  measured height in endpoints at fixed percentages, d10, the class, the HDL words and the use as a
  characteristic of a benchmark circuit are ours.
* **Criticality index.** Van Slyke, "Monte Carlo methods and the PERT problem", Operations Research 1963
  (DOI 10.1287/opre.11.5.839) defines the probability that an activity is on the critical path. Dodin and
  Elmaghraby, "Approximating the criticality indices of the activities in PERT networks", Management Science
  1985 (DOI 10.1287/mnsc.31.2.207) define the index of an activity through the paths that contain it.
  Visweswariah, Ravindran, Kalafala, Walker and Narayan, "First-order incremental block-based statistical
  timing analysis", DAC 2004 (DOI 10.1145/996566.996663) compute the criticality probability of each edge or
  node of a timing graph. Here the randomness is the VPR seed.
* **Cruciality.** Williams, "Criticality in stochastic networks", Journal of the Operational Research
  Society 1992 (DOI 10.1057/jors.1992.50) argues the criticality index is too narrow and proposes
  cruciality. The correlation form used here follows secondary sources; the first definer of the
  correlation form is not verified.
* **VPR criticality.** Marquardt, Betz and Rose, "Timing-driven placement for FPGAs", FPGA 2000
  (DOI 10.1145/329166.329208): slack, and criticality as 1 minus slack over the critical path delay.
* **Shifting bottleneck.** Adams, Balas and Zawack, "The shifting bottleneck procedure for job shop
  scheduling", Management Science 1988 (DOI 10.1287/mnsc.34.3.391): fix the bottleneck and another appears;
  the same shape as a wall moving after its trunk is fixed.
* **Ours.** The slack wall as a measured characteristic, the critical ball, the trunk and the break size as
  defined above. No earlier use of "critical ball" was found; a search is not proof that there is none.
