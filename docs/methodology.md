# Scientific method

## Inputs and search

TESS SPOC light curve filenames come from the official per-sector MAST download manifests. The importer records the manifest hash and assigned product URI. The analyzer checks TIC, sector, the FITS one’s-complement checksum when present, TDB and the BJD reference. Original FITS bytes are addressable by their MAST URI and pinned SHA-256. Cadences must have a zero quality mask, finite flux and positive flux uncertainty. Each contiguous visit is median-detrended independently. Only upper outliers are clipped.

The optional QLP v01 adapter uses published MAST paths and MIT/QLP KSPSAP photometry. Its cadence and reduction differ from SPOC, especially in Sectors 1–26. The current release keeps QLP and SPOC in separate assignments. QLP products use the MIT team's published data format and attribution. [MAST QLP archive and DOI](https://archive.stsci.edu/hlsp/qlp)

The engine combines sectors in BTJD, masks measured known transit windows in residual mode, and searches 0.5–14 days subject to the available baseline. Duration trials are 0.045, 0.075, 0.125 and 0.185 days. The baseline sets grid spacing up to a bounded grid size. The package contains full numeric processed light curves, phase-folded photometry and periodograms. The report states the actual grid spacing and time system.

Astropy BLS is the baseline detector. An optional TLS 2.3.0 search provides a second transit template. The program reports the best searched peak and a screening class. An indicative radius derives from the FITS stellar radius and square root of fractional depth. It assumes zero dilution and a dark occulter. White-noise depth errors understate uncertainty for correlated residuals. The approximate timing fit, when successful, uses per-event trapezoids and a linear ephemeris with a residual-scatter adjustment. It is conditional on the selected peak. A missing fit is reported as missing.

## Thresholds and verification

The current screening requires BLS depth S/N of at least 8 and at least three transit windows with three or more measured in-transit cadences. This threshold is provisional. Simultaneous confidence across targets has not been estimated. [calibration.md](calibration.md) records what the threshold actually does on a measured null set: about 9 to 12% of noise-only light curves reach a transit-like classification, and independent re-detrending removes only about a third of those, because both passes read the same photons. The optional block permutation reports a within-target maximum-statistic estimate over the entire scanned grid, so the period-duration search is inside its null rather than a separate correction. It shuffles half-day residual blocks within visits after removing the strongest box signal. This is an approximate conditional null and its resolution is only 1/(N+1): with the nineteen draws the worker uses, the smallest expressible p-value is 0.048. The permutation is recorded and does not currently gate the verdict. Time-correlated sampling, unmodeled variability and target-selection effects remain.

The search records where its selected period sits inside the searched range, in `diagnostics.period_boundary`. A peak at an edge is reported as an edge, because the true period may lie outside the range that was searched; it is recorded and not acted on.

Catalogue results distinguish a query that succeeded and found nothing from a query that did not answer. Each source is labelled `matched`, `no_match` or `unavailable`, and its bytes are pinned in a versioned snapshot. When a catalogue that could have identified the signal did not answer, the verdict is `catalogue_unavailable` rather than an unexplained signal, so a network failure cannot be read as novelty.

The worker downloads assigned observations into a separate cache, checks the submitting artifact’s original data hashes, changes the median window from 0.65 to 0.9 days and recomputes the search and diagnostic record. That is computational recomputation, not an independent implementation: it re-runs the same method, and it confirms provenance and determinism rather than the method’s correctness. [verification-terms.md](verification-terms.md) separates recomputation, independent implementation and astrophysical validation. Screening includes odd/even depth, a secondary eclipse search near phase 0.5 measured against the out-of-transit band beside it rather than beside the primary, sinusoidal preference, out-of-transit scatter, per-sector consistency, Gaia cone search and SPOC CROWDSAP. When the detrending window reaches half the orbital period, the secondary is re-measured on photometry detrended with a window of two periods, because a filter comparable to the orbit otherwise manufactures a feature at phase 0.5 that is not in the star. A single post-detrending injection is a sanity check. The optional pixel workflow stacks event-local difference images, checks the measured displacement in pixel units and reports missing coverage explicitly. This screening uses no PRF fitting or astrometric offset covariance. A smooth phase curve can still raise the secondary measurement when the transit covers a large part of the orbit, because the nearest out-of-transit band then sits close to the phase-curve maximum. That case goes to review rather than being published as a planet.

For a periodic or residual signal, the verifier records the predicted center of every transit window that contains at least three usable in-box cadences. A match requires at least three covered windows. The two orbital periods must differ by no more than 1.5% of the shorter period. At each covered verifier window the other ephemeris must predict a center within half the verifier's duration, capped at one eighth of the shorter period. The orbit numbers may have a constant offset because epoch conventions vary. A change in that offset across observed windows indicates a different cycle count. Detection draws and catalog matching remain separate checks. The centers in this comparison come from the fitted ephemerides and do not represent individual timing fits. For an example of separate period and epoch checks in a mission pipeline, see [Coughlin et al. 2014](https://doi.org/10.1088/0004-6256/147/5/119).

The worker publishes its processed light curve, folded series and periodogram with its report. Use `ltd reproduce verifier.json --output verification-series` to rerun those series against the cited FITS bytes and the catalog rows embedded in the report. The command compares all three SHA-256 digests before writing CSVs. It uses the current baseline implementation and the report’s recorded detrending mode. Reproducing older results may require the archived source and reported scientific-library versions. Optional TLS, permutation and pixel diagnostics are outside this command’s scope.

NASA PSCompPars and TOI, MAST TESS-EBs and ExoFOP community candidates are checked by TIC. A match requires a compatible period or harmonic and a BJD-based phase comparison. The observed phase offset plus the estimated drift over the observation baseline must fit within half the longer transit duration, capped at one eighth of the shorter period. Catalog entries with missing or discrepant phase remain visible as period hints. Conflicting confirmed-planet and false-positive associations go to review. The report records measured offsets, archive successes, query errors, and data hashes. Gaia DR3 is queried via the ARI mirror. Literature review requires a human check. A nonmatch does not establish novelty.

Automated review can reproduce a known-planet control, a negative result or a catalogued false positive. A recurring unexplained signal can be marked for follow-up. No automated route issues a planet validation or confirmation. False-positive probabilities, a larger stratified held-out calibration, full pixel image modeling and external validation are future work. The pilot has no discovery claim.

## Single-transit search

The `single-transit` assignment scans isolated events centered on measured cadences. It compares inverse-variance weighted averages from a central box and two adjacent equal-width baselines. It tries seven durations from 0.04–0.32 days and requires 75% local coverage in each of the three windows, with a floor of three samples per window. Large gaps and sector boundaries split the scan. The contributor and verifier use different median detrending windows of 1.5 and 2.25 days.

Each visit and duration gets a scatter adjustment from the median absolute deviation of its signed white-noise box scores. This estimates excess scatter without a full time-series noise model. The provisional screen uses an adjusted score of 8. A separated, comparably strong dip prompts false-positive review when catalogs do not resolve the signal. The optional null evaluates the maximum over all tested windows after sign flips in half-day residual blocks and removal of the selected box. This approximate, within-target test assumes block-level sign symmetry. It gives a coarse diagnostic under the tested noise model. A fixed injection into the detrended series tests recovery at one depth, epoch and duration.

Single-event reports record the center and duration of the selected box, depth, scores, observation coverage and any local trapezoid fit. Catalog associations require an independently predicted event near that center and bounded ephemeris error. SPOC pixel vetting can form a local difference image using that event alone, with explicit limitations on centroid inference. An orbit requires recurrence or independent evidence. The isolated search stores a null orbital period and publishes an event window and time-indexed scan that can be replayed with `ltd reproduce`.

The chosen positive control is the published single event of TOI-1899 b in TESS Sector 15, using both original observed sectors. [Cañas et al. 2020](https://tf.nist.gov/general/pdf/3125.pdf) · [NASA Exoplanet Archive ephemerides](https://exoplanetarchive.ipac.caltech.edu/overview/TOI-1899%20b)

## Transit timing variations

An operator supplies a sourced seed period, BTJD epoch, nominal duration, and maximum center search window. The timing variant searches each covered orbit for the center of a local trapezoid with an independent depth, baseline, slope, duration and ingress fraction. Coverage checks require both wings and their surrounding baseline. A coarse fixed-shape scan initializes a robust least-squares refinement. Accepted events pass a depth score of six after local residual-noise inflation. Center uncertainties include a 0.0015-day floor and inflation from residual bins.

With at least three centers, weighted least squares estimates a reference epoch and average period. The timing CSV records observed-minus-calculated residuals and conditional errors. The minimum for timing classification is five measured events. A variation requires a nominal chi-square p below 0.01 and at least three residuals exceeding three times their event error. The nominal p-value assumes independent event times. The alternate-detrending verifier requires agreement within 0.003 days for at least five and 75 percent of the larger set of measured events. These screening rules are provisional. Their sensitivity depends on cadence, photometric noise and coverage.

## Paired detrending trials

Version `tess-detrending-v1` uses a single reviewed SPOC negative-control sector. Each of four cases injects a box into the original PDCSAP photometry before quality filtering and detrending. The periods are 1.733 and 4.137 days, the durations are 0.075 and 0.125 days, and each period is tested at 600 and 2,000 ppm. A paired run with no injection measures whether the unmodified observations cross the same screen. Baseline and proposal share the FITS bytes, injection times, BLS grid, duration trials, and S/N and coverage criteria. The only changed setting is the detrending prescription.

Recovery requires the strongest peak to pass the standard screen, match the injected period within 1.5%, and predict a center within half the injected duration. The trial also reports the strongest period, epoch, depth, depth S/N and covered events. Savitzky–Golay uses a quadratic filter within each contiguous visit. The benchmark uses public parameters, and cases at different depths share the same observations and ephemeris. A held-out, stratified test is needed to promote a proposed method into the discovery pipeline.

## Collective method experiments

The detrending trial above is one fixed benchmark. The collective layer in
[docs/collective-intelligence.md](collective-intelligence.md) generalises it: a
declarative `ltd.experiment/v2` proposal is resolved onto the reference
configuration and run against target-split datasets of real TESS photometry.

Three splits are drawn once from the published control study by salted hash and
committed together: development and validation are public, held-out is
operator-controlled. The held-out salt is published only when the cohort is
retired (`ltd dataset publish-salt --retire`), so until then a reader cannot
confirm that the published splits came from the committed allocation; the
private file must be backed up, because losing it destroys the evidence.
Synthetic boxes are injected into genuine photometry before detrending, and
known transits on planet hosts are masked first. Every endpoint is measured for
the reference and the proposal on the same bytes: injection recovery,
known-planet recovery, false alarms on quiet controls, false-positive rejection
on catalogued binaries, depth distortion, cost and robustness.

This harness tunes the reference pipeline. Both detectors it can select, BLS and
TLS, are box-template searches, so a genuinely different algorithm is not
expressible as a proposal. `experiments.describe()` reports that scope as
`tier: parameterised_reference_pipeline` and `executable_methods: false`. The
interface for executable, versioned, sandboxed methods is specified in
[phase0/method-registry.md](phase0/method-registry.md) and is not implemented. A
negative result here therefore means that this parameterisation did not improve,
not that the underlying approach does not work.

Recovery never decides a verdict on its own. Target-level cluster bootstrap
intervals, an exact McNemar test on discordant pairs and Holm adjustment across
four endpoints are reported, and a result with too few injections or discordant
pairs is labelled underpowered rather than promoted. A method reaches production
only through validation, independent replication and an explicit operator
approval, and rollback preserves every version.

The measured gate study imported from prior work matters here: the S/N screen
assumes the quoted per-point errors describe all the noise a transit sees. Under
equal-variance correlated noise that assumption fails, so this harness reports
per-target screen outcomes and never a survey false-alarm rate.

## Archive references

- [STScI TESS public products and filename conventions](https://archive.stsci.edu/missions-and-data/tess/data-products)
- [TESS Science Support Center archive guide](https://heasarc.gsfc.nasa.gov/docs/tess/data-products.html)
- [NASA Exoplanet Archive TAP](https://exoplanetarchive.ipac.caltech.edu/docs/TAP/usingTAP.html)
- [NASA confirmed planet ephemeris columns](https://exoplanetarchive.ipac.caltech.edu/docs/API_PS_columns.html)
- [NASA TESS Objects of Interest ephemeris columns](https://exoplanetarchive.ipac.caltech.edu/docs/API_TOI_columns.html)
- [ExoFOP public download functions](https://exofop.ipac.caltech.edu/tess/Introduction_to_ExoFOP_php_functions.php)
- [MAST TESS Eclipsing Binary catalog](https://archive.stsci.edu/hlsp/tess-ebs)
- [ARI Gaia TAP and DR3 schema](https://gaia.ari.uni-heidelberg.de/tap.html)
- [Astropy Box Least Squares](https://docs.astropy.org/en/stable/timeseries/bls.html)
- [Transit Least Squares](https://github.com/hippke/tls)

## Follow-up dossier

The dossier reports TIC, source, BTJD epoch, period, duration, depth, evidence and limitations. The official ExoFOP submission workflow additionally requires publication evidence and account approval. Using the network does not grant scientific authorship or naming rights. [ExoFOP community candidate guidelines](https://exofop.ipac.caltech.edu/tess/candidate_help.php)
