# Catalog-selected transit screening controls

The baseline threshold of BLS S/N 8 recovered **4 of 6 known planet ephemerides**. All **6 catalogued eclipsing binaries** entered false-positive review when their catalog dispositions were withheld. This cohort is separate from the pilot. The counts describe the 12 selected stars.

## Protocol

The selection joined the official Sector 1 and 2 two-minute SPOC inventories to the NASA Planetary Systems Composite Data and the MAST TESS-EBs v1.0 catalog. Within each class it selected the two lowest SHA-256 ranks of the TICs in each of three period intervals spanning 0.5–2.5, 2.5–5, and 5–8 days. It excluded the eight pilot TICs, overlapping catalog labels, and ambiguous multiple entries within the selected planet period range. Positive controls required a catalogued BJD/TDB transit epoch. Binary controls used the primary catalog signal and required catalog observations in an assigned sector. The exact query, selection criteria, catalog rows, sector manifest hashes and assigned URIs are in the frozen plan. The plan was written before retrieving the selected FITS light curves.

The search used the verifier’s detrending, the baseline BLS grid, and the three-event coverage gate. Catalog dispositions and ephemerides were withheld from the computation and used for scoring only. A planet counted as recovered if its BLS peak passed the photometric screen, the period matched directly within 1.5%, and the wrapped epoch offset was at most 0.12 days. A binary counted as passing if the photometric diagnostics classified its peak as transit-like. The search measured each star once and evaluated the same peak at the four cutoff values.

| BLS S/N cutoff | Planet ephemerides recovered | Binary targets passing |
| ---: | ---: | ---: |
| 6 | 5 of 6 | 0 of 6 |
| 8 | 4 of 6 | 0 of 6 |
| 10 | 3 of 6 | 0 of 6 |
| 12 | 3 of 6 | 0 of 6 |

TOI-244 b had a direct period and epoch match at S/N 7.66. TOI-1062 b had a period match at S/N 8.20 and an epoch offset of 0.377 days, so it failed the prespecified phase criterion. Two binaries returned half-period peaks. Both were sent to false-positive review. These are benchmark outcomes from catalogued signals.

The bright eclipsing systems are a test of photometric false-positive triage. This small, period-stratified sample provides no survey-wide false-alarm rate, completeness, or threshold adjustment. The next calibration requires an independently selected null set and explicit coverage across photometric precision, transit depth, and observing cadence. No threshold changed on the strength of this study.

## Reproduction

The plan, summary and 12 evidence reports are in `ltd/data/control-study/` and downloadable from `/reports/control-study`. The canonical JSON SHA-256 of the frozen selection is `cd7b0d3a5ce23dd6b12e226b784931e279eb1eddcac77f6354985791df095c82`. From an installed copy of the project, run the existing plan or reproduce a single report’s baseline plots.

```console
python scripts/control_study.py score --plan ltd/data/control-study/plan.json --cache control-fits --output control-results
ltd reproduce ltd/data/control-study/tic-118327550.json --cache control-fits --output control-example
```

The per-target reports record original FITS checksums, exact numeric series checksums, and library versions. A repeated run uses the current implementation and fresh downloads when the cache is empty. `analysis-source.zip` contains the four original analysis modules, the study runner and the dependency manifest from the measured run. The four archived module digests match every per-target report. Three of the six binaries reached false-positive review on the secondary-eclipse screen alone. After that screen moved its reference to the out-of-transit band beside the secondary, a repeat run still returned false-positive review for all three, at 7.9, 19.3 and 226 sigma. The published counts do not depend on the earlier reference choice.

## Data sources

- [NASA Planetary Systems Composite Data schema](https://exoplanetarchive.ipac.caltech.edu/docs/API_PS_columns.html)
- [MAST TESS bulk downloads](https://archive.stsci.edu/tess/bulk_downloads.html)
- [MAST TESS Eclipsing Binary catalog](https://archive.stsci.edu/hlsp/tess-ebs)
