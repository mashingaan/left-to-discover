# Architecture review: five corrections before implementation

The architecture review that preceded Phase 0A made claims that this work had to
check rather than assume. Each correction below changes what Phase 0A builds.
Two of them were confirmed by reading the shipped code, and one by measurement.

## 1. The permutation test already conditions on the search. Do not add a trials correction.

The claim in the review was that the screen needed a multiple-comparison
correction for searching a period-duration grid. That is wrong in a specific
way, and the specific way matters.

`ltd/science.py:significance` reshuffles half-day residual blocks inside visits,
re-runs the whole BLS search on each draw, and reports the fraction of draws
whose maximum statistic reaches the observed one. The maximum is taken over the
entire scanned grid, so the grid is inside the null, not outside it. Multiplying
that p-value by the number of trials would double-count the search.

What is actually wrong is different, and it has four separate parts:

- **It is computed and never used.** The trusted worker runs the permutation
  with `draws=19` (`ltd/worker.py:201`), records `empirical_p`, and the
  classifier at `ltd/science.py:classify` never reads it. The recorded p-value
  does not influence any verdict. The measured 8.7 to 12% null rate in
  `docs/calibration.md` is therefore not a puzzle: the S/N threshold is the only
  gate that runs.
- **Resolution is 1/20.** With 19 draws the smallest achievable p-value is
  0.048. The test cannot express "very unlikely" and cannot be used as a strict
  gate without more draws.
- **Null-model validity is an assumption, not a result.** The block permutation
  treats half-day blocks inside a visit as exchangeable. Stellar variability
  with a timescale longer than half a day is not exchangeable at that scale, and
  the permutation will then understate the false-alarm probability.
- **Survey multiplicity is a separate question.** A per-target p-value says
  nothing about how many of N targets will produce a false positive. With N
  targets at rate α the expected count is Nα. That is a property of the survey,
  and no per-target correction can answer it.

Phase 0A therefore adds no trials correction. It keeps the permutation as it is,
records the distinction between the two questions, and leaves using it as a gate
to Phase 0B, where the resolution and the null-model assumptions can be measured
together.

## 2. The cost of one search does not generalise.

Phase 0A measured one search at roughly 2 seconds per target for the reference
engine and 14 seconds per target for the independent detector, on two sectors of
two-minute photometry. That number describes a single pass.

It does not describe an injection-recovery study, which multiplies it by the
number of injections; nor heterogeneous verification, which runs several
detectors; nor pixel-level analysis, which downloads and fits cutouts; nor
open-ended method discovery, whose cost is unbounded because the search space
is. Concretely: a 500-injection study over 63 targets is 31,500 single passes,
which at 14 seconds is about 122 core-hours before any overhead. That is a
reason to design the study before running it, not a reason to avoid it.

## 3. The 14-day boundary concentration is a hypothesis, not a finding.

A concentration of recovered periods near the upper edge of the searched range
would be consistent with real long-period signals, and equally consistent with
the search preferring an edge when the truth lies outside it. Phase 0A adds the
diagnostic needed to tell those apart — `science.period_boundary` records where
the selected period sits inside the searched range and whether it is at an edge
— and makes no claim about what the answer will be. The diagnostic is recorded,
not acted on.

## 4. Detector agreement is not the objective.

Two detectors sharing a preprocessing assumption, a noise model and the same
photons will agree on a noise peak as readily as on a planet. Requiring 95%
agreement would therefore reward shared bias and punish a detector that is
correctly disagreeing.

Phase 0A scores each detector separately against ground truth, at a threshold
that each detector's own noise controls fix. Disagreement is preserved as a
record with both measurements, and is treated as the informative case rather
than as an error to be resolved by majority.

## 5. Sensitivity is conditional, and absence is not demonstrated.

A recovery fraction describes the probability that a detector finds a signal of
a given depth, duration and period, in photometry of a given precision, at a
given false-alarm rate. It says nothing about whether a planet is there. A
non-detection is a statement about the detector and the data, never about the
star.

Every score Phase 0A produces carries this limitation in the same record as the
number, so the two cannot be separated by quoting the number alone.
