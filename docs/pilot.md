# TESS pilot results · 29 November 2026

The pilot covers 11 TESS targets and includes 17 published reviews and one rejection. The reports include periodic searches, single-event searches, transit timing, independent replication and a detrending benchmark. The exploratory search produced two follow-up leads. Neither has been validated as a new planet.

## Controls

| TIC | Role | Submission BLS S/N | Independent BLS S/N | Independent outcome |
| --- | --- | ---: | ---: | --- |
| 261136679 | Positive control, pi Mensae c | 52.62 | 53.31 | Known planet benchmark |
| 53841444 | Empirical negative control | 4.61 | 4.83 | No significant signal |
| 140659172 | Empirical negative control | 5.41 | 6.00 | No significant signal |

The pi Mensae c BLS recovery was **6.265332 d** and the contributor’s TLS result was **6.267548 d**. The NASA archive value was **6.267823 d**. This is an archival benchmark for a known signal. Five transit windows contributed to the independent BLS result. With 19 block permutations the within-target empirical p-value was 0.05, the smallest reportable value for that run. It is a coarse diagnostic.

The pilot's literature review links that benchmark to Gandolfi et al. (2018). Table A.4 gives a period of **6.26834 ± 0.00024 d** and a transit epoch of **2458325.503055 ± 0.00077 BJD_TDB**. The verifier's nearest epoch is **14.26 minutes** later and falls within the measured transit's half-duration of **90.72 minutes**. The paper combines TESS photometry with HARPS and UCLES radial velocities, and NASA catalogs the planet as confirmed. The report includes the archived Crossref response, its SHA-256 digest and the review notes. [Gandolfi et al., Table A.4](https://www.aanda.org/articles/aa/pdf/2018/11/aa34289-18.pdf) · [NASA Exoplanet Archive](https://exoplanetarchive.ipac.caltech.edu/overview/pi%20Men%20c)

The two empirical quiet controls were identified in preparatory screening of Sector 1 light curves. They are useful plumbing and consistency controls. They do not establish that the stars have no planets, provide a blinded threshold challenge, or estimate a false-positive rate. An extra real QLP Sector 1 run on TIC 53841444 also failed the repeated-event screening gate. QLP is a separate archive adapter with different cadence and photometry.

A supplemental pi Mensae run measured a conditional period of **6.26756 ± 0.00051 d** from five fitted events. The uncalibrated difference-image centroid was displaced by 8.68 pixels from the aperture centroid, even for this known positive control. That diagnostic should not be used as an automatic source rejection gate. The supplemental report preserves the image, observation hash and measured offset.

A second local registration claimed the replication assignment, analyzed independently of the original client state, and returned the same known-planet classification. Both local registrations were operated for the same pilot. The trusted worker used separate archive storage and independently recomputed both submissions.

## Exploratory cohort

The five exploratory targets were selected before inspecting their photometry. From the intersection of the official SPOC Sector 1 and 2 download inventories, the selector took TIC-sorted 15th, 35th, 55th, 75th and 95th percentile positions and advanced past any primary mission MAST eclipsing-binary catalog hits or the positive control. This was a small coverage-based probe. It did not establish how extensively each target had been searched previously.

| TIC | Submitted peak, days | Independent peak, days | Historical disposition |
| --- | ---: | ---: | --- |
| 51910111 | 13.87512 | 13.81352 | Follow-up required |
| 167601498 | 13.65188 | 13.65188 | False-positive review |
| 259861569 | 13.95813 | 13.95813 | No significant signal |
| 303911833 | 0.66730 | 0.66730 | Follow-up required |
| 389750989 | 9.11755 | 1.30160 | Ephemeris not reproduced |

The covered-window recheck evaluated seven archived reports with two significant periodic measurements. For TIC 51910111, the original submitted ephemeris aligned with **one of three** covered windows. Its largest center offset was **324.00 minutes**, above the **136.08-minute** limit. The later replication's 13.81352-day ephemeris aligned with **all three** windows from the original verifier's independent measurement. The result pages and API retain both decisions in the review record. The recheck also recovered all five windows in each pi Mensae c benchmark and reaffirmed the period mismatch for TIC 389750989.

The follow-up disposition means the worker found a compatible local maximum under alternate detrending and the checked catalog queries did not resolve it. The result remains sensitive to search choices. For TIC 51910111 only three transit windows supported the independent maximum, close to the long-period end of the trial grid. TIC 303911833 has a short, approximately two-thirds-day period. Both had an empirical p-value of 0.05 from 19 permutations. That does not support a population-level discovery claim. An unresolved false-positive review is separate from a confirmed astrophysical false positive.

Supplemental TLS and pixel checks left both leads open. On TIC 51910111, TLS found 13.79900 days and warned of missing events and a possible doubled period. Neither sector supported the minimum pixel stack. On TIC 303911833, TLS favored 2.00240 days, near the threefold harmonic of the BLS result. Both sectors produced difference images, but neither yielded a significant centroid. The pilot archive carries the supplemental reports separately from the review ledger.

The two-sector runs queried NASA PSCompPars and TOI, the public ExoFOP community candidate table, the MAST primary-mission eclipsing-binary catalog and the ARI Gaia DR3 mirror. The two exploratory leads still await literature review. The database snapshot contains report IDs, full numeric artifacts, catalog provenance, observation SHA-256 hashes and verification outcomes. Original FITS data remain available at their archive URIs.

The independent photometry plots were regenerated from the recorded FITS products and embedded catalog rows. All 30 CSV digests matched the original verifier records. The snapshot includes those independent plot files alongside the contributor uploads.

## Single-transit controls

The extension used SPOC photometry from Sectors 14 and 15 on TOI-1899, which the discovery paper identified from a single TESS transit. It also replayed both empirical negative controls from Sector 1 in this search mode. The submission and verifier used detrending widths of 1.5 and 2.25 days, respectively. Each reported the strongest eligible event without using a catalog ephemeris during the scan.

| TIC | Role | Submitted box score | Independent box score | Published disposition |
| --- | --- | ---: | ---: | --- |
| 172370679 | Positive control, TOI-1899 b | 39.38 | 39.30 | Known planet benchmark |
| 53841444 | Empirical negative control | 4.50 | 3.96 | No significant signal |
| 140659172 | Empirical negative control | 4.06 | 4.11 | No significant signal |

Both passes placed the center at **1711.956871 BTJD**, about 3.3 minutes earlier than the published epoch listed in the NASA Exoplanet Archive. The verifier estimated a box depth of **27,566 ± 701 ppm** using the local scatter adjustment and a grid duration of **4.44 hours**. The orbital period is unmeasured in this report. The catalog cross-match associated the event with TOI-1899 b after the scan. A second local registration claimed the replication assignment, recovered the same event, and received independent review. The two registrations were operated by the same pilot team.

The verifier evaluated 170,765 eligible windows on the positive control. The within-target search p-value was 0.05 with 19 block sign flips. This is the resolution limit of that run. The 1,500 ppm post-detrending injection failed the recovery criterion because the strongest remaining peak was near the original event. SPOC pixel evidence was measured and archived. The small cohort and reuse of screened controls limit threshold evaluation. The event window, full light curve and time-indexed scan independently regenerated with identical SHA-256 digests for each of the four reports.

## Transit timing controls

The positive control used two-minute TESS SPOC photometry on **TOI-216 b**, TIC 55652896, in Sectors 1–7. The seed used a rounded epoch and orbital period. Individual published timing measurements were held out of the fit. The worker measured eight usable centers after alternate detrending. Their root-mean-square residual from the fitted linear ephemeris was **27.16 minutes**. Its eight centers differed by at most **2.6 minutes** from the corresponding published times in Dawson et al. Table 2. The contributor and worker matched on seven orbit centers within 4.32 minutes. The published result is an archival timing benchmark. [Dawson et al. 2021, Table 2](https://arxiv.org/abs/2102.06754)

The negative timing control used **WASP-18 b**, TIC 100100827, in Sector 2. Both passes measured 27 centers and found timing consistent with a linear ephemeris. The worker residual RMS was **0.26 minutes**, below the conservative **2.16-minute** uncertainty floor. The control tests this workflow at this cadence and baseline. [MAST seed ephemeris](https://stdatu.stsci.edu/prepds/tess-data-alerts/index.html)

## Software checks

The 23-test suite passed against SQLite and a local PostgreSQL 16 database. It exercised concurrent claims, heartbeat, expiration, checkpoint carryover, release, idempotent submission, recovery after an interrupted contributor upload, replication eligibility, the literature review history, the periodic ephemeris gate, custom analysis staging and credential recovery. Gate cases include a harmonic, drift across covered observations and a cycle-count mismatch across a gap. The real pilot used HTTP clients against a live coordinator.

A fresh CLI profile on a separate local coordinator registered, claimed and ran one Sector 1 pi Mensae c assignment with `ltd contribute`. Retrying by task ID returned the same receipt, and requesting more work returned `no_assignment`. The independent worker published a known-planet benchmark at 6.265332 days. `ltd reproduce` regenerated the three standard CSVs, and all SHA-256 digests matched. This was an onboarding check using the existing positive control.

The updated worker replayed the same control with hash-checked TESS FITS data and the saved catalog response. It matched five of five covered windows, issued the benchmark verdict, and regenerated the same three CSV digests in a separate test database.

The operator backup of the live pilot carried 18 submission records and 138 referenced evidence files through SQLite, PostgreSQL 16 and a fresh SQLite database. All eight table digests matched across the round trip. Protocol tests checked that an existing contributor token still worked after restore and that altered evidence aborted the restore before database records committed. The downloadable pilot snapshot invalidates both pilot tokens.

An isolated staging check submitted the archived pi Mensae c report with a hash-pinned Python attachment and retrieved the genuine Sector 1 FITS file from the verifier cache. The operator command checked the saved source, report and FITS digests. The sandbox canary is configured in GitHub Actions. The local Docker Desktop Linux daemon was unavailable, so the container execution and Compose deployment remain unverified.

A separate HTTP coordinator verified CLI revocation and private-file reissue under the same contributor ID. The protocol suite verified that lease checkpoints and prior submission receipts survived a reset, and that an upload authorized before revocation was rejected after the replacement credential reclaimed the task.

Playwright inspected desktop and mobile screenshots and tested copy, catalog search, opening target pages, chart series, zoom, keyboard use and the sky atlas. The screenshots reflect real pilot records. The workspace version is a locally runnable prototype with no public deployment.

## References

- [NASA Exoplanet Archive](https://exoplanetarchive.ipac.caltech.edu/)
- [MAST TESS sector downloads](https://archive.stsci.edu/tess/bulk_downloads/bulk_downloads_ffi-tp-lc-dv.html)
- [pi Mensae c discovery paper](https://ui.adsabs.harvard.edu/abs/2018A%26A...619L..10G/abstract)
- [TOI-1899 b discovery paper](https://tf.nist.gov/general/pdf/3125.pdf)
- [TOI-1899 b ephemeris in the NASA Exoplanet Archive](https://exoplanetarchive.ipac.caltech.edu/overview/TOI-1899%20b)
