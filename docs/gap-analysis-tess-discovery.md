# Gap analysis: `mashingaan/tess-discovery` → `mashingaan/left-to-discover`

Date: 29 November 2026.

This note records a targeted comparison between the private research repository
`mashingaan/tess-discovery` (commit `57d7e8d09715d4d3933b93c0ccd31d067fd8ae8a`,
27 November 2026, MIT) and this public coordinator. It states what was reused,
what was deliberately not transferred, and why.

Neither repository was merged wholesale. Only method-level facts and aggregate
coverage were integrated, through the reviewed bundle in
`ltd/data/external/tess-discovery-v1.json`.

## 1. Overlap

Both repositories run a bounded TESS periodic-transit initial screen on public
SPOC photometry, both derive their scientific components from the pinned
Open Exoplanet Hunt engine, and both refuse to count a deferral, an adapter or a
passing unit test as a completed search.

| Concern | tess-discovery | left-to-discover | Decision |
| --- | --- | --- | --- |
| Search engine | Upstream BLS plus ten falsification gates, 1.1–15 d | Astropy BLS plus photometric diagnostics, 0.5–14 d | Keep both; do not port the gate chain in this change |
| Detrending | Fixed per-run configuration | Median 0.65 d (agent) / 0.9 d (verifier) | Extended with a declarative detrending family |
| Leases and coordination | GitHub Actions wave coordinator | Database leases and REST protocol | Keep the coordinator; no change |
| Evidence | Hosted replay receipts, tar archives | Content-addressed object store, SHA-256 pins | Keep the object store |
| Independent verification | Exact independent-download replay | Trusted worker with alternate detrending | Keep the worker |
| Method validation | TLS synthetic controls, real-noise injections | One paired detrending benchmark | Extended with a blind, split harness |
| Coverage registry | `registry/scanned_targets.jsonl`, 1585 rows | None before this change | Aggregate import; no target-level transfer |
| Target ranking | Declared metadata heuristic per CPU second | Base priority plus history terms | Adopted the discipline, not the weights |

## 2. Reused

### 2.1 Injection protocol

`discovery/validation/tls-real-injection-v1` established a defensible order of
operations: mask documented known transits without refitting, inject before
detrending, require a relative period error of 0.002 and an epoch error of
0.03 days, and keep the non-recovery. The collective harness adopts the same
ordering and the same refusal to retune a failed case. Its recovery tolerance is
the control study's 1.5% period and half-duration centre rule, not the injection
experiment's 0.2%, because the harness screens at the reference threshold rather
than characterising a single detector.

Reused as protocol, not as measurement. The imported numbers are attributed and
are never counted as this network's results.

### 2.2 BLS gate calibration

`discovery/validation/bls-gate-calibration-v1` measured the S/N ≥ 8 gate against
four noise models. On white noise, 0 of 300 noise-only light curves reached 8.0.
On equal-variance AR(1) with φ = 0.9, 179 of 300 did, because the transit saw
1.87 times the noise the fit assumed. On transit-noise-matched AR(1), 0 of 300
did. In the real wave, gate 3 was never binding: all 24 targets that passed it
were rejected by the leave-one-epoch-out gate.

Three consequences for this work, all recorded in the code and the documentation:

1. The `noise` family exists so an agent can propose a jitter model or an error
   inflation instead of pretending the white-noise assumption holds.
2. No result from this harness is described as a survey false-alarm rate. The
   null endpoint is a per-target screen outcome on one quiet control.
3. The documentation states the assumption explicitly as a limitation.

The study changed no threshold, and neither does this change.

### 2.3 Multi-mission architecture

`discovery/federation.py` separates mission, method, identifiers, coordinates,
units, observations, provenance, scientific status and limitations. This
repository's `ltd/programs.py` already implements that boundary for one program.
The collective registry mirrors the separation: method identity is independent
of mission identity, and `channels.json` readiness is published as provenance so
a planned channel cannot be mistaken for a validated one.

No additional mission was added. `discovery/channels.json` records one
operational channel and eight planned or source-review channels; importing that
readiness is the honest extent of the transfer.

### 2.4 Ranking discipline

`discovery/ranking.py` forbids detection outcomes as ranking inputs and labels
its output an uncalibrated metadata heuristic. The scheduler terms added here
follow the same rule and carry the same disclaimer.

## 3. Imported as aggregate context

`registry/scanned_targets.jsonl` contains 1585 initial-screen rows across 107
sectors, scanned between 9 October and 3 November 2026. Verdicts: 1575 rejected
by falsification, 8 on a watchlist, 2 passing all ten gates. Period range
1.1001–14.1640 days; combined BLS S/N range 5.13–1865.75. The most frequent
failing gates were leave-one-epoch-out (1492), per-transit coherence (1157) and
the combined S/N gate (885).

Imported: those aggregate counts, ranges, gate frequencies, dates and the
statement that a negative screen is not an absence of planets.

Not imported: any target identifier, including the two all-gate passes. Those
remain private, unresolved candidates in the source repository. They are not
confirmations and they are not published here.

An operator can load target-level rows into operator-only storage with
`ltd import-private-coverage FILE`. Those rows carry `visibility: operator` and
are excluded from every public endpoint.

## 4. Not transferred

| Item | Reason |
| --- | --- |
| `candidates/` dossiers and certificates | Unpublished candidates; owner approval required and none was given for publication |
| Target-level private coverage | Would disclose which stars the private programme examined |
| Credentials, tokens, account records | Never transferable |
| Wave orchestration (`wave_*.py`) | GitHub-Actions-specific; this repository uses database leases |
| Ten-gate falsification chain | A separate scientific component with its own validation burden; porting it without calibration would be a claim, not a reuse |
| Private plan and batch receipts | Contain target lists and unpublished signal records |

## 5. Duplicate and conflicting records

* The pilot negative controls (TIC 53841444, 140659172) appear in both
  repositories. Here they are used only as null controls, with their published
  pilot provenance.
* TIC 259861569 appears in the pilot exploratory cohort as "no significant
  signal" and is used here as a null. Its historical outcome is preserved; it is
  not recounted as a new search.
* The private registry's 1585 rows include targets that may also exist in this
  coordinator's `entities` table. Aggregate import cannot create a duplicate
  investigation because it writes no `research_memory`, `search_coverage` or
  `tasks` row.
* The four public negative batches referenced in `discovery/prior-results.json`
  (PRs 4, 5, 7, 8, 9, 10) are recorded in that repository as public releases of
  private batches. They are not imported as coverage, because their target lists
  are public only as part of those pull requests and their provenance is the
  upstream project's, not this network's.

## 6. Scientific differences that remain

* Search range: 1.1–15 d there, 0.5–14 d here.
* Thresholds: a ten-gate chain there, a single S/N plus coverage screen here.
* Verification: hosted exact replay there, an alternate-detrending worker here.
* Splits: a public control study with six planets and six binaries here; a
  private 1585-target screen there. The two populations are not comparable, and
  no combined rate is computed.

## 7. Attribution

The imported bundle records the repository URL, commit, commit date, MIT licence
and the upstream Open Exoplanet Hunt attribution that the source repository
carries. `GET /api/v1/provenance` returns those fields with every record.
Imported records are marked `historical_import: true` and never contribute to
this network's credit ledger.
