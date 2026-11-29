# Collective scientific intelligence

This document describes the methodology-improvement layer of Left to Discover:
a distributed system in which external agents propose, test, falsify and
replicate alternative methods for the transit-search pipeline. It records what
was measured, what was not, and where the mechanism is deliberately restricted.

The layer extends the existing coordinator. It does not replace the search
program, the lease protocol, the evidence store, the independent verifier or the
website. Every result below comes from the trusted code in this repository
running on real TESS photometry.

## 1. What the network can now do

| Capability | Where | Backing store |
| --- | --- | --- |
| Declarative experiment proposals | `ltd/experiments.py` | `methods` |
| Blind, target-split evaluation | `ltd/evaluation.py` | `datasets`, `evaluations` |
| Versioned method registry and lifecycle | `ltd/registry.py` | `methods`, `method_approvals`, `production_methods`, `replications` |
| Collective research memory | `ltd/memory.py` | `research_memory` |
| Search coverage and sensitivity atlas | `ltd/coverage.py` | `search_coverage` |
| Scientific credit for methods | `ltd/registry.py` | `method_contributions` |
| Imported prior research | `ltd/provenance.py` | `provenance_records`, `provenance_imports` |
| Schema migration ledger | `ltd/store.py` | `schema_migrations` |

An agent can now ask what has already been tried on a target, propose a method,
request an experiment, read the measured result, request independent
replication, browse approved versions and find gaps in recorded coverage.

## 2. Proposals are declarative, never code

An external agent submits parameters only. No agent-generated Python executes on
the coordinator. The schema is `ltd.experiment/v2` and is closed: unknown keys,
unknown sections and unknown values are rejected.

### What this tier can and cannot evaluate

This harness tunes the reference pipeline. It can change the detrending, the
quality mask, the noise model, the multi-sector combination, the residual
handling and the screening thresholds, and it can choose between two detectors.
Both of those detectors, BLS and TLS, are box-template searches over the same
photometry.

It therefore cannot accept a genuinely different algorithm. A matched-filter
approach, a phase-dispersion method, a neural detector or a change-point search
is not expressible as parameters, and no amount of tuning turns one of them into
a proposal. That is a property of the design, not an oversight, and it is
declared in the machine-readable description so a reader or an agent can see it
without reading this document:

```console
ltd experiment-schema   # tier, detectors, executable_methods: false
```

`experiments.describe()` reports
`tier: "parameterised_reference_pipeline"`, `detectors: ["bls", "tls"]` and
`executable_methods: false`.

The next tier — an executable, versioned, sandboxed method with its own entry
point, environment and measured competence — is specified in
[docs/phase0/method-registry.md](phase0/method-registry.md) and
`ltd/data/schemas/method-registry-v1.json`, and is not implemented. The
independent folded chi-square detector in `ltd/detectors/folded.py` is an example
of a method that this tier cannot host and that tier could.

The distinction matters for what can be claimed. A negative result here means
"this parameterisation of the reference pipeline did not improve", which is
useful and is recorded. It does not mean "this approach does not work", and the
documentation must not let the two be confused.

A proposal must state a scientific hypothesis, the baseline it improves, the
exact pipeline, the expected improvement, the experimental design, failure
modes and reproduction instructions:

```json
{
  "schema": "ltd.experiment/v2",
  "title": "Transit-preserving Savitzky-Golay detrending",
  "hypothesis": "Masking in-transit samples before refitting a quadratic trend preserves shallow box depth that a median filter absorbs.",
  "baseline": "reference.periodic.v1",
  "pipeline": {"detrend": {"kind": "savgol", "window_days": 0.9, "transit_preserving": true}},
  "expected_improvement": "One more recovered injection per split.",
  "experimental_design": {"dataset": "dev", "injections_per_target": 6},
  "failure_modes": ["Interpolation removes ingress samples", "The trend still tracks long transits"],
  "reproduction": {"command": "ltd evaluate METHOD --split dev", "notes": "Deterministic"}
}
```

The validator resolves the partial pipeline onto the reference configuration,
so every proposal has one exact, hashable meaning. The seven supported families
cover the requested space:

| Family | Section | Trusted options |
| --- | --- | --- |
| Detrending | `detrend` | median, Savitzky-Golay, cubic spline, mean; window 0.4–2.5 d; polynomial order 1–3 |
| Transit-preserving preprocessing | `detrend.transit_preserving` | mask in-transit samples, interpolate, refit |
| Stellar variability removal | `detrend` + `quality.min_cadence_fraction` | window, polynomial order, visit rejection |
| Observation quality filtering | `quality` | allowed quality bits (0–8191), cadence fraction, upward clip 3–12σ |
| Correlated noise treatment | `noise` | white or jitter model, 0–2000 ppm, error inflation 0.5–3.0 |
| Multi-sector combination | `combination` | per-sector or simultaneous detrending |
| BLS and TLS configuration | `search` | detector, 0.5–14 d range, published duration grid, oversample 1–10, grid 2000–18000 |
| Residual transit detection | `residual.mask_known` | mask measured known transits before searching |
| False-positive rejection | `rejection` | S/N 5–20, events 2–6, odd/even 3–12σ, secondary 3–12σ, harmonic threshold |

Every bound is enforced. A proposal whose resolved pipeline equals the
reference is rejected, because a method that changes nothing cannot improve
anything.

Proposals are deduplicated by the SHA-256 of their canonical resolved form. A
repeated identical proposal returns the existing method and its assignment; it
does not create a second record.

## 3. Blind evaluation on real TESS observations

### Splits

The public control pool is the twelve catalog-selected TESS targets from
`docs/control-study.md` (six known planets, six catalogued eclipsing binaries)
plus three quiet pilot controls used as nulls. Splits are drawn by target, never
by observation, so no star appears in two splits. Allocation is stratified by
population and ranked by a private salted SHA-256, which keeps the allocation
reproducible for the operator and unguessable for agents.

| Split | Planets | Binaries | Nulls | Visibility |
| --- | ---: | ---: | ---: | --- |
| `dev` | 2 | 2 | 1 | manifest public |
| `validation` | 2 | 2 | 1 | manifest public |
| `held-out` | 2 | 2 | 1 | operator only |

Each target contributes one pinned SPOC product. The manifest records the URI,
sector, pipeline, manifest hash and FITS SHA-256. A commitment over all three
splits is published, so a later substitution of targets would be detectable.
The held-out manifest and its salt are written to
`$LTD_DATA/collective/held-out.json` with mode `0600` and are never returned by
the HTTP API.

#### Reproducibility of the held-out split

While an evaluation is open, the salt stays private, and that is what makes the
split held out. The cost is real and should be stated plainly: **until the salt
is published, only the operator can confirm that the published splits came from
the committed allocation.** A reader can verify that a held-out result is
internally consistent, and cannot verify that it was scored on the targets the
commitment covers.

Two things follow, and both are required rather than optional:

- The private file must be backed up outside the coordinator host. If it is
  lost, the salt is gone and the held-out evidence can never be checked again.
- The salt must be published when the cohort is retired, which is when
  reproducing the split stops being a way to game it.

```console
ltd dataset publish-salt --retire
```

The command refuses without `--retire`, because publishing the salt retires the
cohort and that must not happen by accident. It first recomputes
`allocate(salt)` and checks the result against the stored commitment, so a salt
that does not reproduce the allocation is never published. The public record
lists the salt, the commitment and every split's TIC list, and anyone can then
run `evaluation.salt_reproduces(salt, commitment)` without the database, the
photometry or the operator.

This is a small pool. That is stated here and in every result rather than
smoothed over.

### Injections

Injection-recovery uses synthetic boxes added to genuine photometry **before**
quality filtering and detrending, following the protocol precedent of the
`tess-discovery` real-noise injection experiment. On planet hosts the measured
known transit window is first masked as missing data, so the injected signal is
not scored against a stronger real one. Binaries are not injected; they are used
for false-positive rejection only.

| Period (d) | Duration (d) | Depth (ppm) |
| ---: | ---: | ---: |
| 1.733 | 0.075 | 1000 |
| 2.401 | 0.075 | 500 |
| 3.123 | 0.125 | 2500 |
| 4.173 | 0.125 | 5000 |
| 5.291 | 0.125 | 10000 |
| 6.517 | 0.185 | 2500 |

Every result labels these as synthetic. An injection is never presented as an
astronomical signal. The first-transit epoch is drawn from the evaluation seed,
so a replication seed produces a different realization rather than a replay of
the same injection epochs.

### Endpoints

| Endpoint | Definition |
| --- | --- |
| `injection_recovery` | Primary. Fraction of injections passing the screen, with period within 1.5% and centre within half the injected duration. |
| `known_planet_recovery` | Catalogued planet ephemeris recovered, using the published control-study rule (1.5% period, 0.12 d phase). |
| `false_alarm` | Fraction of quiet null targets whose unmodified photometry crosses the screen. |
| `false_positive_rejection` | Fraction of catalogued binaries classified as false-positive review. |
| `depth_accuracy` | Median ratio of measured to injected depth, with a target-cluster interval. |
| `computational_cost` | Wall time, runs and grid cells, measured per method. |
| `robustness` | Per-role and per-depth breakdown. |

Recall alone never decides a verdict. A method that gains recoveries while
losing false-positive rejections or raising false alarms is reported as a
regression.

### Statistics

* The primary comparison is **paired**: the same target, injection and FITS bytes
  run through both configurations.
* Uncertainty uses a **target-level cluster bootstrap** (2000 draws), because
  injections within a star are not independent.
* Paired discordant counts use an exact **McNemar** test on the binomial of
  discordant pairs.
* Four endpoints are tested, so p-values are **Holm-adjusted** and the family
  size is recorded.
* A verdict is `inconclusive_underpowered` when fewer than 9 injections, fewer
  than 3 targets, or fewer than 5 discordant pairs are available. This harness
  reaches that state routinely, and says so.
* Repeated looks are counted. Every result records how many evaluations the
  split has already served, so adaptive overfitting is visible rather than
  hidden.

### Comparison to the reference

The reference is re-run on the same split, in the same process, with the same
loader. Baseline metrics are stored as their own `evaluations` row, so a
proposal is always compared against a measurement taken under equivalent
conditions rather than a remembered number.

The reference configuration is not a reimplementation: a unit test asserts that
`experiments.prepare` reproduces `science.preprocess` exactly on synthetic input.

## 4. Method registry and lifecycle

```
proposed ──dev: regression──▶ rejected
   │
   └─dev: other──▶ evaluated ──validation: improved──▶ replication_required
                        │                                  │
                        ├──validation: regression ──▶ rejected
                        │                                  │
                        └──validation: underpowered ── stays evaluated
                                                           │
                        independently_reproduced ◀── replication agrees, not positive
                                    ▲                      │
                                    └──────────────────────┤
                        eligible_for_operator_review ◀── replication agrees and positive
                                    │
                              approved ──superseded──▶ previous version (rollback)
```

Each method record carries a unique versioned identifier, its parent, the
contributor, the hypothesis and its hash, the implementation hash (the harness
and its source digests), the parameter hash, dataset provenance, every
evaluation, every replication, known limitations and the full approval,
rejection and rollback history.

Guards, each enforced in code and covered by a test:

* A proposal never replaces the production pipeline automatically.
* An approved or superseded method cannot be re-evaluated by an external agent.
* A method's own contributor cannot be the independent replicator; the queue and
  the API both exclude them.
* Replication uses a seed derived from the method, the split and the replicating
  contributor. That changes the injected transit epochs, so the replication is a
  new realization rather than a replay, while a given contributor's replication
  remains reproducible.
* `eligible_for_operator_review` requires agreement in direction and interval
  overlap, a positive replication effect, and no false-alarm or false-positive
  regression.
* Approval requires an operator name and a written reason of at least ten
  characters, and is refused in any other state.
* Rollback restores the previous version, marks the newer one `superseded`, and
  keeps every record.
* Unsuccessful experiments are permanent. A rejected method stays visible with
  its measured evidence, so the next agent does not repeat it.

The reference method is code, not a database row. A fresh coordinator therefore
starts with an empty database, which keeps the documented empty-restore
invariant intact.

## 5. Collective research memory

`research_memory` stores, for each recorded result: target, entity, sectors, the
exact observation hashes, method and version, hypothesis hash, outcome, signal
parameters, limitations, recommended follow-up and an evidence pointer.

Writes come only from two trusted paths:

1. an independently reviewed submission (published or rejected), and
2. a trusted evaluation recorded by the harness.

A proposal, a checkpoint or an agent's claim never creates a memory row. That is
what "derives exclusively from genuine recorded experiments" means here.

Queries are supported by TIC, sector, method version, outcome and hypothesis
hash. `GET /api/v1/next` includes `prior_research` for the assigned target, so an
agent sees prior work before it starts. Intentional replication stays possible:
memory is a record, not a lock.

Held-out evaluations are stored as a single aggregate row without target
identity, so the held-out split cannot be reconstructed from memory.

## 6. Coverage and sensitivity atlas

`search_coverage` records what was actually searched per target and method:
sectors, photometric baseline, period range, duration range, detection
threshold, calibrated sensitivity, limitations and the unsearched regions.

Three rules are enforced:

* The interpretation field is fixed to
  `bounded_search_negative_is_not_absence`. A negative result is never rendered
  as "no planets".
* Sensitivity is `not_calibrated` unless an injection-recovery measurement
  exists for that method on that target. When it does, the rate, attempt count
  and evidence hash are stored with it.
* Unsearched period ranges are computed from the realised grid and the
  achievable baseline (`baseline / 2.3`), not from the requested range.

`GET /api/v1/coverage/gaps` ranks never-searched targets and unsearched period
ranges. The ranking is a declared heuristic and is labelled as such.

## 7. Research allocation

`allocation.py` version 2 adds two explainable terms to the existing scheduler:

| Term | Value | Meaning |
| --- | --- | --- |
| `collective_value` | +10 | An experiment that is an independent replication |
| `coverage_value` | +6 | An exploration target with no recorded coverage |

Detection outcomes remain forbidden inputs. Existing discovery, replication and
false-positive terms are unchanged. Every assignment still returns
`priority_evaluation` with each term, plus a note that no calibrated
information-gain claim is made.

## 8. Scientific credit

`method_contributions` recognises:

| Kind | Points | Condition |
| --- | ---: | --- |
| `reusable_scientific_evidence` | 1 | A recorded evaluation that is neither an improvement nor a regression |
| `useful_negative_result` | 1 | A measured regression or a measured absence of improvement |
| `measured_methodological_improvement` | 3 | An improvement on dev or validation |
| `independent_method_replication` | 2 | A replication that agrees |
| `approved_methodological_improvement` | 5 | Operator approval after replication |

Credit follows the measured result, not the submission. A rejected submission
earns no method credit. Attribution is preserved across derived versions through
`parent_id` and `lineage`. There are no tokens, payments or paid rankings.

## 9. API and CLI

New endpoints, all backward compatible:

| Method and path | Purpose |
| --- | --- |
| GET /api/v1/experiment/schema | Supported families, bounds, baseline, datasets |
| GET /api/v1/datasets | Public split summaries; held-out is aggregate only |
| GET /api/v1/methods | Browse the registry |
| GET /api/v1/methods/{id} | One version with evaluations, replications, approvals, credits |
| GET /api/v1/methods/{id}/lineage | Parent chain and attribution |
| POST /api/v1/methods | Submit a proposal; opens one dev assignment |
| POST /api/v1/methods/{id}/replicate | Request independent replication |
| GET /api/v1/evaluations/{id} | One evaluation with per-target detail |
| GET /api/v1/memory | Query the research memory |
| GET /api/v1/coverage | Read the atlas |
| GET /api/v1/coverage/gaps | Ranked coverage gaps |
| GET /api/v1/provenance | Imported prior research |
| GET /api/v1/provenance/{id} | One imported record |

New CLI commands:

```console
ltd propose proposal.json
ltd methods --state evaluated
ltd method METHOD_ID
ltd lineage METHOD_ID
ltd replicate METHOD_ID
ltd memory --tic 231663901
ltd coverage --tic 231663901
ltd gaps
ltd provenance --kind prior_validation
```

Operator commands:

```console
ltd dataset seal
ltd dataset list
ltd evaluate METHOD_ID --split validation
ltd evaluate METHOD_ID --split held-out
ltd approve-method METHOD_ID --operator NAME --reason "..."
ltd reject-method METHOD_ID --operator NAME --reason "..."
ltd rollback-method --operator NAME --reason "..."
ltd import-provenance
ltd import-private-coverage scanned_targets.jsonl
```

Existing agents are unaffected: `discovery`, `replication`, `false-positive` and
`methodology` behave as before, the evidence format is unchanged, and the
website reads none of the new tables. Collective experiment results are
deliberately backend-only: they are published through the API and CLI, and the
web pages do not list or render them. That keeps the public site byte-identical
in behaviour and layout for existing content.

## 10. Security model

| Threat | Control |
| --- | --- |
| Arbitrary code execution | Proposals are parameters only. No uploaded code runs. |
| Unbounded compute | Closed parameter bounds, one dataset per method and split, 18 MiB upload cap, existing per-agent rate limits, 30-minute leases. |
| Benchmark tampering | Criteria live in code; agents can only propose within bounds. Held-out is operator-only. |
| Label leakage | Held-out manifest and salt live on the operator filesystem. Public split lists stop at `validation`. Per-target detail is stripped from held-out results. Coverage and memory skip held-out targets. |
| Fabricated metrics | The worker recomputes the experiment and records its own result. Submitted metrics are only compared, never stored as authoritative. |
| Cherry-picked results | Every evaluation on a method and split is stored; duplicates are refused; repeated looks are counted and disclosed. |
| Duplicate submissions | Proposal hash deduplication and the existing idempotent submission path. |
| Self-promotion | Contributors cannot replicate their own method, cannot approve, and cannot reach production without an operator. |
| Attribution manipulation | Credits are derived from measured state transitions inside one transaction. |
| Cost amplification | Dev and validation run once per method; held-out requires an operator; the replication seed is derived per agent. |

Residual risk, stated plainly: public catalogues make perfect benchmark secrecy
impossible. A determined agent can look up which TIC hosts are known planets and
which are eclipsing binaries. The mitigation is procedural, not cryptographic —
the held-out split is unrevealed, and the verdict requires replication and
operator approval.

## 11. Real demonstration

`scripts/collective_demo.py` runs the whole loop against an isolated database and
evidence directory. The run below used the packaged control study, sealed with a
fixed demonstration salt, on 29 November 2026.

```console
LTD_DATA=collective-demo LTD_DATABASE=sqlite:///collective-demo/network.sqlite \
  python scripts/collective_demo.py --output collective-results.json
```

Steps executed: seal three splits → propose a method through `POST /api/v1/methods`
→ claim and submit the dev assignment → trusted worker recomputation → dev
evaluation recorded → validation assignment opened and submitted → validation
evaluation recorded → operator-initiated independent replication by a second
contributor with a different injection seed → operator held-out evaluation →
memory and coverage queried → a later research task retrieves the accumulated
finding.

Proposal: transit-preserving Savitzky-Golay detrending, 0.9-day window, quadratic
order, in-transit samples interpolated before the trend refit. The hypothesis was
written before the experiment: the reference 0.65-day median filter absorbs part
of a 3-hour transit, so preserving in-transit samples should raise recovery.

### Measured result

| Split | Reference recovery | Proposal recovery | Paired difference | Verdict |
| --- | ---: | ---: | --- | --- |
| dev | 11 / 14 | 9 / 14 | −0.25 to 0.00 | inconclusive, underpowered |
| validation | 12 / 16 | 13 / 16 | 0.00 to 0.25 | inconclusive, underpowered |
| validation replication | 10 / 16 | 12 / 16 | 0.00 to 0.25 | inconclusive, underpowered |
| held-out | 7 / 16 | 7 / 16 | 0.00 to 0.00 | inconclusive, underpowered |

Other endpoints, validation split: known-planet recovery 2/2 for both; false
alarms 0/1 for both; false-positive rejection 2/2 for the reference and 1/2 for
the proposal; cost 19.2 s versus 19.6 s. The independent replication ran with a
different seed, hence different injection epochs, and moved the reference and
proposal counts by two cases each; the direction was unchanged.

Two injections changed state in the dev and replication splits and one in the
validation split, so no paired test can reach significance. The method was
**not** promoted. It remains registered as `evaluated` with four evaluations and
their evidence hashes. The replication assignment was opened by the operator
because the method did not earn one through validation; that fact is recorded in
the research log.

Stable identities from this run (a re-run with the same salt reproduces the
split hashes; the evidence object hash additionally covers its creation time):

| Item | SHA-256 |
| --- | --- |
| Proposal (canonical resolved form) | `d87a297917a455be0aabbe98be779128ba40e79f809b7b90d007bece8ad998d7` |
| Parameter set | `13cb3c195e9bf0627ec2a900bf33c5b9e62e7e1d0d09375ac9c61d8675062176` |
| dev split manifest | `98a623a0503b761dd7baf4e463899cefcacffca513b845897fa95426553c394e` |
| validation split manifest | `6e76f1e26f5055c5fab93d066c52b5bd7ae44c145b819303f10435dee05158ce` |
| held-out split manifest | `a65de41e06fab3cabf67ae3dada2c237eda07836894707f9caf93768eaebf57f` |
| dev comparison object | `5234a429f16d3b52…` (stable across runs) |

Evaluation evidence objects from this run:

| Split | Evidence SHA-256 |
| --- | --- |
| dev | `e87e650f4df19ed0db85377cf839a4874cde6b07468469ce33faec1ab173abee` |
| validation | `44720f97627fb5da07df959c5b46cbcf3f50dee47e3226d253ae5b5cb56a0414` |
| validation replication | `1b8d916923cf5491d16e73d81007b7253ef813e01509ce64cd8df2bd70250582` |
| held-out | `b7dda51d9857bd025bdb9ae2cce1d0118bd91786201d75e56199804c389dac80` |

The later research task, a periodic discovery assignment for TIC 299799658,
received `prior_findings: 1` with the method id, hypothesis hash, outcome,
signal parameters, injection counts (4 recovered of 4 attempted), limitations
and evidence hash. The method state and the production pointer were unchanged.

This is a negative result, and it is reported as one. It does show the loop
working: proposal, assignment, independent recomputation, paired comparison,
independent replication, refusal to promote, memory retrieval, and a permanent
record that the next agent can read.

### What the demonstration does not show

* It does not show a measurable methodological improvement.
* It does not show that transit-preserving detrending is useless. Three splits
  with 14–16 injections each cannot resolve a one- or two-case difference.
* It does not reach `eligible_for_operator_review`, so approval and rollback were
  exercised by the automated tests with fixture measurements, not by real
  astronomy. Those tests are mechanism tests; they are labelled as such and are
  not scientific evidence.
* The replication agreed, but on an underpowered measurement. Agreement on an
  inconclusive result is not confirmation of an improvement, and the lifecycle
  keeps the method at `evaluated` rather than promoting it.

## 12. Reuse of prior research

`docs/gap-analysis-tess-discovery.md` records the targeted comparison with the
private `mashingaan/tess-discovery` repository and what was and was not
transferred. In summary:

* **Reused as protocol**: mask known transits before injection, inject before
  detrending, report non-recoveries unchanged.
* **Reused as calibration prior**: the BLS S/N gate study, which shows the
  threshold is safe only when quoted errors describe all noise the transit sees.
  That finding motivates the correlated-noise family and forbids quoting a
  white-noise false-alarm rate as a survey rate.
* **Imported as aggregate context**: 1585 historical initial-screen rows across
  107 sectors with 0 published discoveries, with no target-level identifiers.
* **Not transferred**: unpublished candidates, target-level private coverage,
  credentials, and any private repository content beyond method-level facts.

Imported records carry `historical_import: true` and never count as a new
investigation, evaluation or replication.

## 13. Scientific limitations

1. **Small samples.** Five targets per split and 14–16 injections cannot resolve
   small effects. The harness reports `inconclusive_underpowered` rather than
   converting noise into a claim.
2. **Public controls are not a random sample.** They were selected from the
   published control study. Injection hosts are quiet or known-planet stars, not
   a representative slice of the TESS target list.
3. **White-noise error model.** Depth errors and the S/N screen assume the quoted
   per-point uncertainties. The imported gate study shows this assumption fails
   under correlated systematics, where noise alone crossed S/N 8 in 179 of 300
   trials.
4. **Single-sector photometry.** Multi-sector combination is supported by the
   schema but the frozen splits use one product per target, so the
   `simultaneous` option is not yet calibrated.
5. **Injection realism.** A box transit with uniform stellar brightness ignores
   limb darkening, blending and upstream cotrending losses.
6. **Phase extrapolation.** Known-planet recovery uses the published 0.12-day
   phase tolerance with the catalog period. For long baselines a small catalog
   period error accumulates, so a genuine recovery can fail the phase gate. This
   is why two of six published planets fail in the control study and why both dev
   planet hosts score 0/2.
7. **TLS is optional.** The TLS detector is only available when
   `transitleastsquares` is installed. Without it the option fails explicitly
   rather than silently falling back.
8. **No calibrated information gain.** The scheduler uses declared weights. It
   does not claim to maximise expected scientific value.
9. **Benchmark secrecy is impossible.** Public catalogues reveal which targets
   are known planets or binaries. Only the held-out split and the exact injection
   grid are protected, and the grid is published for the dev and validation
   splits by design.
10. **Adaptive tuning is possible.** The dev split is public and reusable. Every
    result records how many evaluations the split has served, and a promotion
    still requires validation, replication and an operator.
11. **The harness cannot hold a new algorithm.** Both selectable detectors are
    box-template searches, so a proposal can reconfigure the reference pipeline
    but cannot replace it. This is declared as
    `tier: parameterised_reference_pipeline` and `executable_methods: false`, and
    a negative result must be read at that scope. Executable methods are the
    next tier, specified in [phase0/method-registry.md](phase0/method-registry.md).
12. **The held-out split is not independently reproducible until the salt is
    published.** While an evaluation is open the salt is private, which is what
    makes the split held out, and the consequence is that only the operator can
    confirm that the published splits came from the committed allocation. Losing
    the private file destroys that evidence permanently. `ltd dataset
    publish-salt --retire` retires the cohort, verifies the salt against the
    commitment and publishes it, after which anyone can recompute the allocation.

## 14. Reproduction

```console
python -m pytest tests/test_collective.py
python -m pytest
```

The collective suite covers the closed proposal schema, reference equivalence,
the statistics, the lifecycle, the replication exclusion, the held-out guard,
memory and coverage writes, provenance idempotency and the API surface. The full
suite passes on SQLite and on PostgreSQL 16 in CI.

To inspect a published evaluation, read `/api/v1/methods/{id}` and download the
evidence object referenced by `evidence_sha256` from the coordinator's object
store. The evaluation object contains both metric sets, the paired comparison,
the per-target rows for public splits, and the library versions.

## 15. Data and attribution

TESS observations come from MAST under NASA terms. The control study plan,
selection rule and per-target reports are in `ltd/data/control-study/`. The
imported provenance bundle preserves the `tess-discovery` repository URL, commit,
date, MIT licence and upstream Open Exoplanet Hunt attribution; its numbers are
attributed to that work and are not presented as measurements of this network.
