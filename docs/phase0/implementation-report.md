# Phase 0A implementation report

Branch: `phase0a/foundations`, based on `main` at `96517b5`.
Nothing here is merged or deployed. No paid resource was used: no GPU, no paid
API, no hosted runner beyond the repository's free public CI.

## Scope actually delivered

| Part | Delivered | Not delivered |
| --- | --- | --- |
| A. Foundations | Catalogue snapshots and availability states, period-boundary diagnostic, engine version, immutable-evidence manifest, corrected documentation, terminology note | Retro-editing of archived verdicts, which is deliberately excluded |
| B. Second detector | `ltd/detectors/folded.py`, independent at every step, with failure states and covariance | A third detector, or any claim that it is better than the reference |
| C. Benchmark contract | `ltd/benchmark.py` plus `scripts/phase0_smoke.py` | The 800-target evaluation cohort |
| D. Registry foundation | Interface contract and JSON schema | Any implementation |

## A. Foundations

### Catalogue snapshots

`archive.catalogs` now returns each source labelled `matched`, `no_match` or
`unavailable`, with the exact bytes pinned in a versioned snapshot block
(`CATALOGUE_SNAPSHOT_VERSION = catalogue-snapshot-v1`). `archive.coverage`
summarises which of the catalogues that could identify a signal answered.

The defect this closes: a failed query and a successful query returning nothing
both arrived as an empty row list, so a network failure was indistinguishable
from novelty. The verdict now becomes `catalogue_unavailable` when a
novelty-relevant catalogue did not answer, and that state is published as
evidence but never as an unexplained signal. A positive catalogue match still
wins, because a confirmed identification does not need the other catalogues.

### Period-grid boundary

`science.period_boundary` records the searched range, the position of the
selected period inside it, whether it is at an edge, and whether the duration is
at the maximum of the grid. It is recorded and not acted on: a boundary peak is
a candidate whose true period may lie outside the search, which is a statement
for a reader, not a rule for a classifier.

### Historical evidence

`ltd/data/control-study/manifest.sha256.json` pins the digest of all fourteen
published control-study artifacts, and a test fails if any of them changes. This
is the mechanism, not a promise: a later engine change cannot silently rewrite a
published result, because the test runs on every commit.

The engine version is recorded in each new report (`engine.version`), so a
stored verdict can be read against the code that produced it. Archived reports
keep the shape they were written with.

### Terminology

`docs/verification-terms.md` separates three things that are commonly conflated:
computational recomputation, independent implementation, and astrophysical
validation. The worker's second pass is the first. `ltd/detectors/folded.py` is
the second. This repository does not perform the third, and the note says so.

## B. The independent detector

Established detector families were compared before choosing:

| Family | Why it was or was not chosen |
| --- | --- |
| BLS (reference) | Already present. Re-implementing it with different names would prove nothing. |
| TLS | A matched filter over the same box-like template family. Closer to the reference than a reader would expect, and the same failure modes. |
| PDM | Genuinely distinct and classical, but tuned for periodic variability, not shallow transit dips; it would disagree so often that disagreement would carry no information. |
| Folded chi-square template fit | Chosen. Different statistic (likelihood-ratio reduction, not depth S/N), different grid, different detrending, different parameter estimation. |

`ltd/detectors/folded.py` differs from the reference at every step that could
hide an error: quality mask, detrending (iteratively clipped spline rather than
a running median), period grid (derived from the transit duty cycle rather than
from the shortest duration and baseline), statistic (binned folded chi-square
reduction with the constant term fitted out, evaluated at every phase shift at
once), and parameter estimation (weighted least-squares trapezoid on the fold,
with a covariance, falling back to a box estimate with an analytic error).

Failure states are explicit: `insufficient_cadence`, `unsorted_times`,
`invalid_flux`, `insufficient_baseline`, `no_candidate`, `degenerate_fit`.

**Shared dependencies and correlated failure modes.** The two detectors share
numpy and scipy, the same archive photometry, and the same physical hypothesis:
a periodic, flat-bottomed dip. They will therefore both miss a grazing transit,
both be fooled by a blended eclipsing binary, both inherit any error in the
FITS product, and both lose depth to their own filters. A test enforces that the
detector imports no `ltd` module, so code independence is checked rather than
asserted; physical independence is not available, and the report says so instead
of implying otherwise.

## C. The benchmark contract

`ltd/benchmark.py` implements the contract described in its module docstring:
versioned manifests with a digest, sealed labels whose digest is in the manifest,
split by target with observation splits required to agree, injections applied to
raw photometry before any detrending, thresholds fixed from the noise controls
alone, Wilson intervals, and cost measurement.

Design decisions worth review:

- **An independent observation-level split was rejected.** A target's label
  applies to all its observations, so splitting one target's sectors across
  cohorts would let the same answer be tuned on and then scored on. The
  guarantee that matters — no observation in both — is enforced by requiring the
  splits to agree, and the reasoning is in the code.
- **The threshold comes from the nulls.** Choosing it from the injections would
  let recall be raised by moving the goalposts after seeing the answer.
- **A negative depth is not a detection**, whatever the statistic says.

## Measured resources

From `docs/phase0/cost.json` and `docs/phase0/smoke.json`, on Windows 11, Python
3.12, with two sectors of two-minute photometry:

| Case | Cadences | Reference BLS | Folded chi-square |
| --- | ---: | ---: | ---: |
| Noise-only curve, 2 sectors | 38,880 | 2.0 s, 131 MB | 14.8 s, 205 MB |
| Real TIC 118327550, 1 sector | 19,737 | 0.9 s | 6.3 s |
| Real TIC 147131974, 1 sector | 20,076 | 1.0 s | 6.2 s |

Peak memory is the process peak, so it is an upper bound that includes the
interpreter, numpy, scipy and astropy.

The memory figure is a measured result, not an estimate, and it changed the
code. The first version of the detector binned in blocks of 256 trial periods
and peaked at 437 MB, because the binned arrays scale with `chunk * bins` and
the weights were tiled per row. Reducing the chunk to 64 and hoisting the
weighted flux out of the loop halved the peak to 205 MB with no measurable cost
in time. That change is in the branch.

The reproducibility check found a second defect. Two runs of the same smoke
produced different manifest digests, because `created_at` was inside the digest.
A digest that changes with the clock cannot identify an input: two runs would
look like two versions of the same benchmark, and a result could not be checked
against the data it was scored on. Wall-clock fields are now excluded from
`manifest_digest`, the stored digest is the recomputed one, and two consecutive
runs of the smoke produce the same digest (`512ff9dc…`) with identical
scientific content. Only the timing fields differ, which is what a timing
measurement is for.

A single pass is not a study. At 14.8 seconds per two-sector target, a
500-injection study over 63 targets is about 31,500 passes, roughly 130
core-hours for the independent detector alone, before any overhead. That number
is why the full benchmark is a Phase 0B decision.

## Smoke test result

Four targets from the frozen control study, 16 noise controls and 8 injections
per detector, all declared development. The manifest digest is
`512ff9dc68c4e9456c38af27572a1eec369e28229b6590dbfa3bfd54bc121be6`, and it is
reproducible across runs.

| Detector | Threshold at 10% null | Nulls crossing | Recovery | 95% interval |
| --- | ---: | ---: | ---: | --- |
| Reference BLS | 7.76 | 2 / 16 | 0.75 | 0.41 to 0.93 |
| Folded chi-square | 5.49 | 2 / 16 | 0.875 | 0.53 to 0.98 |

**The two recovery intervals overlap almost completely.** With eight trials
neither number separates the detectors, and this branch does not claim that it
does. The honest reading is that both find a 700 to 1500 ppm transit in white
noise at this precision, and that the measurement is too small to rank them.

Both detectors recovered the same three of four known signals, and both missed
the same one: TIC 155540827, a catalogued binary whose catalogued period is
3.65 days, was reported by both at 1.825 days. That is the half-period harmonic,
and it is agreement on a real feature rather than evidence of independence.

### A confound found and removed

The first version of the smoke injected transits into the real light curves. The
recovery came out at zero for both detectors, and the cause was not the
detectors: the statistic was identical before and after injection (7572.61 for
TIC 147131974 at every depth), because the search returned the planet or binary
that was already in the curve. The recovery fraction was measuring the
pre-existing signal.

Injections are now applied to noise-only curves at the scatter measured on the
real targets. The cost of that choice is stated in the record: real correlated
variability is absent, so the recovery is optimistic in the same way the null
rate is. Injecting into residual-subtracted real photometry is the better design
and belongs in Phase 0B.

## What remains scientifically uncertain

- The null controls are white noise at the scatter measured on real light
  curves. Correlated stellar variability raises the false-alarm rate, as
  `docs/calibration.md` already measured. The smoke's false-alarm numbers are
  therefore optimistic, and the 16-null calibration has a resolution of one part
  in sixteen.
- The development cohort is four targets drawn from a published control study of
  twelve, and all four are now burned for evaluation purposes. It is enough to
  show that both detectors execute and can agree; it is not enough to rank them.
- The independent detector's grid is capped at 3000 trial periods, which is
  coarser than the ideal step by a factor recorded in every result
  (`grid.step_per_day` against `grid.ideal_step_per_day`). Its sensitivity to
  long-duration transits at long periods is therefore lower than the reference
  engine's, and the smoke cannot separate that loss from a genuine disagreement.
- Both detectors reported TIC 155540827 at half its catalogued period. Neither
  result is wrong in a photometric sense, and neither is resolved here.
- No evaluation cohort exists yet, so nothing in this branch can produce a
  held-out number.
- Neither detector has been validated astrophysically. A recovered period is a
  lead.

## Resource requirements measured before scaling

| Quantity | Measured | Consequence |
| --- | --- | --- |
| Wall time, reference engine | 0.9 to 2.0 s per target | A 63-target survey pass is about two minutes. |
| Wall time, independent detector | 6.2 to 14.8 s per target | 8 to 16 times the reference cost. |
| Peak memory, both | 131 to 205 MB | Fits a 1 GiB sandbox with room for the data. |
| FITS storage | about 2 MB per target-sector | The four-target smoke used about 8 MB. |
| Result file | 8 KB | A full study's record stays small; the evidence is the FITS. |

## Recommendation for Phase 0B

1. Build the evaluation cohort properly: a target list frozen before
   measurement, stratified by brightness, precision, variability class and
   period range, with the injections generated from a seed committed in the
   manifest.
2. Measure the permutation null's resolution and its block-exchangeability
   assumption, then decide whether it should gate the verdict. Do not add a
   trials correction.
3. Run the independent detector at a grid cap chosen from a measured
   sensitivity-versus-cost curve, not from a guess.
4. Only then consider the registry implementation, using the contract in
   `docs/phase0/method-registry.md`.

## Reproducing this work

```console
python -m pytest -q tests/test_benchmark.py tests/test_foundations.py tests/test_detector_folded.py
python scripts/phase0_smoke.py --cache .phase0-cache --targets 4 --nulls 16 --injections 8 \
    --output docs/phase0/smoke.json
```

The smoke downloads four targets, two sectors each, which is a few megabytes. It
does not download a survey.
