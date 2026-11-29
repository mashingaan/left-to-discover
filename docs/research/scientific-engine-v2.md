# Scientific Engine V2: implementation report

**Branch:** `v2/adaptive-search-and-method-registry`, based on `main` at `6329950`.
**Status:** not merged, not deployed. No paid resource was used: no GPU, no paid API, no hosted runner, no cloud infrastructure.
**Date:** 2026-11-30.

## 0. What this report is, and what it is not

The brief asked for five milestones. This branch delivers **Milestone A and Milestone B**, plus the part of Milestone D that a measurement needs in order to exist: a registry that records a real result, and an experiment that produced one.

| Milestone | State | Evidence |
| --- | --- | --- |
| **A. Scientific integrity** | **Implemented, executed, tested** | Catalogue states already landed before this branch and are now covered by regression tests; adaptive search policy, boundary diagnostics and terminology are new |
| **B. Scientific engine** | **Implemented, executed, measured** | `ltd/searchspace.py`, `ltd/heterogeneous.py`, worker integration |
| **C. Benchmark and atlas** | **Partially implemented, executed at small scale** | `ltd/benchmark.py` (pre-existing) used end-to-end with pre-detrending injection; no atlas |
| **D. Algorithm evolution** | **Registry implemented and executed; open method space not implemented** | `ltd/registry.py`, `scripts/registry_experiment.py` |
| **E. Collective experiment** | **Not implemented** | Depends on C and D; the prerequisites are not met |

This is a deliberate stop, not an accident of time. Milestone E asks whether cumulative agent research improves a detector against matched-budget controls. That question requires a benchmark with enough trials to separate two methods, and the measurement below shows the current development cohort cannot do it: with 9 injection trials the confidence intervals are so wide that the two detectors are not ranked. Building the collective experiment on that foundation would produce a number, and the number would be noise.

**The most important negative result in this report is that a 9-trial benchmark cannot rank two detectors, and the repository's only committed photometry supports at most a 12-target cohort.** Everything downstream of a ranking — method promotion, Pareto fronts, emergence — inherits that limit.

## 1. Method

Everything below was produced by running code in this branch against the three FITS files committed to the repository (`control-fits/`, ~6 MB) and against the twelve archived control-study reports. No survey was downloaded. The environment was the review host's Python 3.12.6 with numpy 2.3.4, scipy 1.16.3, astropy 7.1.1, which match the pinned versions in `pyproject.toml`.

Reproduction commands are in §8. Every number in §4–§6 comes from a JSON file in this branch.

## 2. Milestone A: scientific integrity

### 2.1 Catalogue snapshots (pre-existing, now regression-tested)

`archive.snapshot` labels each source `matched`, `no_match` or `unavailable`, pins its bytes, and `archive.coverage` turns an unanswered novelty-relevant catalogue into `catalogue_unavailable` rather than an unexplained signal. This landed before this branch. I verified it, did not duplicate it, and added tests for the cases the existing suite did not cover:

- a source that answers with rows, without rows, and not at all, in one snapshot;
- a positive catalogue match winning over incomplete coverage (a confirmed identification does not need the other catalogues);
- the same evidence classifying identically from the same pinned snapshot.

**Still open, and this branch does not close it:** the snapshot is created at analysis time and embedded in the report, but the *assignment* does not pin a snapshot at import time. A contributor and a verifier can therefore still query different catalogue states, and `worker.compare` can reject a submission because a catalogue changed. Fixing that requires a schema change to the assignment and a new task state, which is Milestone A work I did not attempt because it touches the production lease path. It is the highest-priority remaining item in §9.

### 2.2 Adaptive search range (`ltd/searchspace.py`)

The fixed 14-day ceiling is gone. The range now comes from the observations:

| Quantity | Rule | Consequence |
| --- | --- | --- |
| Event gate | `baseline / min_events` | A 27-day baseline searches to 9 d, because 14 d yields two transits and the gate needs three |
| Cycle minimum | `baseline / 2.2` | A period needs at least two cycles to be a period rather than an event |
| Trial budget | 18,000 frequencies, same as before | Cost is unchanged; the realized spacing is reported against the ideal |

Measured behaviour, from `tests/test_searchspace.py`:

| Baseline | Old ceiling | New ceiling | Why |
| --- | ---: | ---: | --- |
| 27 d (1 sector) | 14 d | **9.0 d** | Event gate binds; 14 d was never actually confirmable |
| 60 d | 14 d | **20.0 d** | Event gate binds |
| 162 d (6 sectors) | 14 d | **54.0 d** | Cycle limit binds; this is new reachable space |

So the old ceiling was wrong in both directions: it over-claimed on short baselines and under-claimed on long ones. Both are now recorded rather than implied.

**The resolution loss is real and is reported.** At 54 days with the 18,000-frequency budget the grid is 28 times coarser than the textbook spacing. A narrow transit at the long-period end can fall between trial periods. The report carries `resolution_ratio` and a `resolution_note` for exactly this reason, and a test pins that a larger budget produces a smaller ratio.

### 2.3 Boundary and ambiguity diagnostics

Recorded, never acted on. A peak at an edge, on a harmonic, on a spacecraft period or in red noise is a statement about the measurement, and turning any of those into a rejection rule is a policy decision this branch deliberately leaves to the operator.

- `diagnostics.search`: policy, searched interval, trials, realized vs ideal spacing, and every region **not** covered, with the reason.
- `diagnostics.harmonic_ambiguity`: the selected peak against the nearest trial period at ×0.5, ×⅓, ×2, ×3. Ambiguous when a harmonic reaches 80% of the peak power.
- `diagnostics.instrumental_period`: TESS orbit, sector length, half-orbit.
- `diagnostics.red_noise`: half-day block scatter against white noise, plus lag-1 autocorrelation.

**A defect found in my own diagnostic and fixed.** The first version also flagged 2.5-day momentum dumps and their multiples. On the committed control study it flagged **TIC 231702397, a catalogued planet at 5.078 days**, as instrumental. A diagnostic that flags real planets is worse than no diagnostic, so momentum dumps are gone: a dump is a discontinuity, not a periodic signal. `test_a_real_planet_period_is_not_flagged` pins the correction against seven measured periods.

### 2.4 Historical evidence is untouched

`programs.reproduce_series` reads `engine.search_policy` and defaults to the frozen legacy grid when a report records none, so a pre-policy report still regenerates byte for byte. `tests/test_foundations.py` continues to pin all fourteen control-study artifacts by SHA-256, and it passes. **No archived verdict, report or identifier was modified.**

Measured, with `scripts/replay_check.py` on six archived reports that include a planet, three binaries and a long-period case:

```text
118327550 reproduced  147131974 reproduced  279569718 reproduced
307490686 reproduced  231663901 reproduced  358108063 reproduced
6/6 archived reports reproduced byte for byte
```

This is the check that would have caught the failure this design was built to avoid. It runs against the committed FITS, so it is repeatable without a network.

## 3. Milestone B: heterogeneous verification

### 3.1 What the worker now does

The worker's second pass is computational recomputation (L1): the same code with a different detrending window. It now also runs `ltd/detectors/folded.py` — which imports no `ltd` module, enforced by a test — and records the comparison. The verdict is **never** changed by it.

The level actually reached is published as `verdict.verification`:

```json
{"level": "L2_implementation", "status": "agrees", "applied": true,
 "establishes": "implementation independence",
 "does_not_establish": "astrophysical validation"}
```

When the stage cannot run, the level drops to `L1_recomputation` and the reason is recorded. A stage that fails reduces the claim; it does not fail the submission. That choice is deliberate: the reference engine has already read the same photometry successfully, so a failure here is a defect in the new path, and the correct response is to report a weaker verification level rather than to reject a contributor's work.

### 3.2 Disagreement classes

| Status | Meaning | Researchable |
| --- | --- | --- |
| `agrees` | Same period, compatible depth | No |
| `harmonic_ambiguous` | Different harmonic of the same signal | Yes |
| `period_differs` | Genuinely different periods | Yes |
| `depth_differs` | Same period, depth differs by >3σ | Yes |
| `only_reference` | Reference found it, independent did not | Yes |
| `only_independent` | Independent found it, reference did not | Yes |
| `detector_unavailable` | The stage could not complete | No — operational |
| `not_applicable` | Not a periodic search | No |

### 3.3 Disagreement-driven research, executed

The brief asks that a disagreement produce "a testable hypothesis, executable analysis, and reproducible evidence". A note is not enough, so `heterogeneous.adjudicate` **runs** the test:

- **Harmonic:** measures odd/even depth consistency at the longer period. A half-period hypothesis predicts every second transit is absent, so a parity difference above 3σ supports the shorter period. This is an executed measurement, not a recommendation.
- **Other cases:** measures box depth and signal-to-noise at each candidate period and reports which the photometry supports.

The result is stored on a new `disagreement` queue assignment carrying the hypothesis, the analysis list, and the executed measurement. Contributors other than the original author and the replicator can claim it, using the existing eligibility rule extended to the new queue.

**What it does not do:** it does not decide which detector is right, and the record says so in `not_a_conclusion`. A depth measurement at a candidate period establishes which period the photometry supports. It does not establish the cause of the dip.

## 4. Measured: heterogeneous verification on real photometry

From `tests/test_heterogeneous.py` and `scripts/registry_experiment.py`, on the committed FITS:

| Target | Catalogued | Reference BLS | Folded χ² | Agreement |
| --- | ---: | ---: | ---: | --- |
| TIC 147131974 (EB) | 0.801823 d | 0.801898 d | 0.801700 d | same period |
| TIC 279569718 (EB) | 3.979063 d | 3.979063 d | 3.981414 d | same period |
| TIC 307490686 (EB) | 1.960802 d | 1.961803 d | 1.961637 d | same period |

All three agree. **This is agreement between two implementations on signals that are not planets**, so it establishes that neither code path has a gross indexing or grid error on this data. It establishes nothing about astrophysics, and it is a sample of three.

The detector's measured cost: **13.98 s per two-sector target against 2.07 s for the reference engine**, a factor of 6.8. Peak memory 205 MB, which fits the 1 GiB sandbox. This matches the Phase 0A measurement, so the integration added no measurable overhead.

## 5. Measured: registry experiment

`docs/research/registry-experiment.json`. Three real binaries, 12 white-noise nulls, 9 pre-detrending injections (3 period bands × 3 repeats), one frozen manifest, digest `3a93ae2f…`.

| Method | Threshold at 10% null | Recovery | 95% interval | False alarms | Seconds/target |
| --- | ---: | ---: | --- | ---: | ---: |
| `reference-bls@1.0.0` | 7.76 | 0.889 | 0.565–0.980 | 2/12 | 2.07 |
| `folded-chi2@1.0.0` | 5.37 | 1.000 | 0.701–1.000 | 2/12 | 13.98 |

**The intervals overlap almost completely. The comparison does not rank the methods, and the registry says so in its own output:**

> `"best_is_separated": false, "reading": "the intervals overlap, so this comparison does not rank them"`

Per-band, the one difference is the medium band (3.5 d), where the folded detector recovered 3/3 and the reference 2/3 — one trial. A one-trial difference is not a finding.

**A comparison bug found and fixed during this work.** The first version of `registry.compare` mixed aggregate results with per-band results, so `reference-bls` was compared against itself. It is now split: an aggregate comparison ignores per-band rows, and a per-band comparison selects them. `test_an_aggregate_comparison_ignores_per_band_results` pins it.

### 5.1 The Pareto front does what it was designed to do

The front is computed per stratum on recovery against cost. In the long-period band the `reference-bls` result is on the front **because it is cheaper**, not because it is better: 1.0 recovery at 2.07 s and 1.0 recovery at 13.98 s are both non-dominated. A single leaderboard would have discarded the cheaper method; the front keeps it. This is the mechanism the brief asked for — "a method that performs exceptionally well on one regime may remain valuable even if its aggregate performance is inferior" — demonstrated on real measurements, at a scale too small to matter scientifically.

## 6. Measured: boundary recheck

`docs/research/boundary-recheck.json`.

**The twelve committed control targets are stable.** All twelve recover the same period under the legacy grid, the adaptive grid at the same budget, and the adaptive grid at 3.3× the budget. No peak is at a boundary. No peak is instrumental. This is the result I wanted and did not expect: it means the adaptive policy does not perturb recovered periods on real photometry, so changing it is not a scientific risk.

**The exploratory leads cannot be tested, and this is a negative result worth stating.** The brief asks for the leads near the old 14-day ceiling to be reassessed. They cannot be: `docs/pilot.md` describes TIC 51910111, 167601498, 259861569, 303911833 and 389750989, but neither their reports nor their photometry are in this repository, and the pilot snapshot that `README.md` points to does not exist. The script records them as skipped with that reason rather than silently omitting them. **The boundary-artifact hypothesis for those leads remains untested.** It needs the pilot snapshot or a fresh download of the same sectors, and the brief forbids unnecessary downloads, so I did not fetch them.

## 7. What is implemented, executed, measured, validated

Being precise about the distinction the brief requires:

| Claim | Implemented | Executed | Measured | Scientifically validated |
| --- | :-: | :-: | :-: | :-: |
| Adaptive search range | Yes | Yes | Yes — 3 baselines, 12 real targets | **No** — no held-out cohort |
| Boundary diagnostics | Yes | Yes | Yes — 12 targets, 2 budgets | **No** |
| Red-noise measurement | Yes | Yes | Yes — per target | **No** — no calibration against a known-noise set |
| Instrumental flag | Yes | Yes | Yes — 1 false positive found and fixed | **No** |
| L2 independent detector in the worker | Yes | Yes | Yes — 3 targets, 6.8× cost | **No** — 3 non-planet signals |
| Disagreement adjudication | Yes | Yes | Partly — executed on real photometry in tests | **No** |
| Method registry | Yes | Yes | Yes — 2 methods, 9 trials | **No** |
| Pareto front | Yes | Yes | Yes | **No** — sample too small |
| Pre-detrending injection benchmark | Pre-existing | Yes | Yes — 9 trials | **No** — white-noise controls |
| Sensitivity atlas | **No** | — | — | — |
| Open method space (agent-submitted code) | **No** | — | — | — |
| Collective experiment | **No** | — | — | — |

## 8. Exact test commands and results

```console
$ python -m pytest -q
165 passed, 1 skipped in 199.21s (0:03:19)
```

Before this branch, `main` at `6329950` gave `116 passed, 1 skipped in 127.03s`. The 49 new tests are `test_searchspace.py` (16), `test_heterogeneous.py` (16), `test_registry.py` (15) and two additions to `test_foundations.py`.

Targeted:

```console
$ python -m pytest -q tests/test_searchspace.py tests/test_heterogeneous.py tests/test_registry.py
47 passed
$ python -m pytest -q tests/test_foundations.py
13 passed
```

Experiments (each writes its JSON; no network with the committed FITS present):

```console
$ PYTHONPATH=. python scripts/searchspace_probe.py --cache control-fits \
    --output docs/research/searchspace-probe.json
$ PYTHONPATH=. python scripts/boundary_recheck.py --cache control-fits \
    --output docs/research/boundary-recheck.json
$ PYTHONPATH=. python scripts/registry_experiment.py --cache control-fits \
    --registry .registry --output docs/research/registry-experiment.json
$ PYTHONPATH=. python scripts/replay_check.py --cache control-fits
6/6 archived reports reproduced byte for byte
```

Wall times on the reference hardware: searchspace probe ~40 s, boundary recheck ~5 min, registry experiment ~6 min (315 s of it is the folded detector), replay check ~30 s.

## 9. Remaining work, prioritized

1. **Pin the catalogue snapshot on the assignment, not at analysis time** (§2.1). Without it, the same evidence can still be classified differently on different days. This is the highest-value remaining integrity fix and it touches the lease path, so it needs its own review.
2. **Build a real evaluation cohort.** The committed photometry supports 12 targets. A cohort that can rank two detectors needs roughly 150–300 injection trials per stratum; at 14 s per target the folded detector alone is ~100 core-hours. Until then every comparison in this branch is inconclusive by construction, and the registry correctly refuses to rank.
3. **Calibrate the null against correlated noise.** The 12% false-alarm rate in `docs/calibration.md` is measured on synthetic noise models. The white-noise controls here are optimistic. A null built from real quiet-star residuals is the missing piece before any false-alarm number is quotable.
4. **Sensitivity atlas.** Not started. The `search` block in every report is the input it needs, so the data model exists; the work is the injection grid and the interpolation.
5. **Open method space.** The registry accepts a method with an entrypoint, but nothing executes agent-submitted code yet. The sandbox exists and is operator-triggered; wiring it to the registry is the next step, and it must stay outside the production coordinator.
6. **Collective experiment.** Blocked on 2. Running it on 9 trials would measure noise.

## 10. Unresolved uncertainties

- **The 14-day ceiling may have been right for the wrong reason.** The measured result is that the new policy does not change recovered periods on 12 targets. That is evidence of safety, not of benefit: no target in the committed set is long-period, so the new reachable space (up to 54 d with six sectors) is untested.
- **The 28× grid coarsening at long periods** may cost more sensitivity than the wider range gains. That trade-off is unmeasured and needs a sensitivity-versus-cost curve, as Phase 0A recommended.
- **The harmonic diagnostic threshold (80% power) is a guess.** It is not calibrated against known harmonic pairs.
- **The red-noise ratio's effect on the depth error** is reported as a factor but is not applied to the depth error itself, because applying it would change published verdicts. Whether it should is an open policy question.
- **The independent detector's grid is capped at 3,000 periods**, which its own Phase 0A report flags as coarser than ideal. The agreement measured here is therefore weaker evidence than it looks: a shared blind spot at long periods is possible.
- **Nothing in this branch is astrophysically validated.** Every recovered period is a lead.

## 11. Trust boundaries

Unchanged from the existing design, and this branch does not widen them.

```text
Z1 contributor (untrusted)  ──evidence upload──▶  Z2 intake (schema, hashes, size)
                                                        │
                                                        ▼
                                                  Z3 evidence store (immutable)
                                                        │
                          ┌─────────────────────────────┴──────────────────────┐
                          ▼                                                    ▼
              Z4 verifier: reference engine (L1)                Z4 verifier: folded detector (L2)
              trusted code, operator host                       trusted code, no `ltd` imports
                          └─────────────────────────────┬──────────────────────┘
                                                        ▼
                                          Z6 adjudication (deterministic compare)
                                                        │
                                                        ▼
                                     Z7 publication (level reached is published)

Z5 sandbox: agent-submitted code. No network, read-only inputs, capped. NOT USED
by anything in this branch. Nothing executes untrusted code.
```

`ltd/detectors/folded.py` and `ltd/registry.py` are trusted code reviewed in this branch, not sandboxed submissions. The registry stores records; it does not run anything. When the open method space is wired up, submitted methods go to Z5 and the registry only ever reads their results — the scorer stays outside the untrusted boundary.

## 12. Files changed

| File | Change |
| --- | --- |
| `ltd/searchspace.py` | **New.** Adaptive range, boundary, harmonic, instrumental and red-noise diagnostics |
| `ltd/heterogeneous.py` | **New.** L2 verification stage, disagreement classes, executed adjudication |
| `ltd/registry.py` | **New.** Method registry against the frozen schema, Pareto front, comparison |
| `ltd/science.py` | Search policy threaded through; `legacy_grid` frozen for replay |
| `ltd/programs.py` | Policy passed to analysis; replay reads the report's policy |
| `ltd/worker.py` | L2 stage, verification level published, disagreement assignments |
| `ltd/api.py` | `disagreement` queue accepted and eligibility applied |
| `docs/methodology.md` | Search range, diagnostics, verification level |
| `scripts/searchspace_probe.py`, `boundary_recheck.py`, `registry_experiment.py`, `replay_check.py` | **New.** Experiments |
| `docs/research/*.json` | **New.** Measured artifacts |
| `tests/test_searchspace.py`, `test_heterogeneous.py`, `test_registry.py` | **New.** 47 tests |
| `tests/test_foundations.py` | **Two tests added** for legacy replay |

No UI, deployment, domain, Cloudflare, database schema or production evidence was modified. No migration was needed: the registry is a directory of immutable files, which the existing backup already covers.
