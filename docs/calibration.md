# Screening calibration

The screening thresholds are a BLS depth S/N of at least 8, at least three
covered transit windows, and no 6 sigma odd/even, secondary or sinusoidal
preference. They were provisional. This page records what they actually do,
measured rather than assumed.

## Why the noise levels are what they are

A synthetic null is only as honest as its noise. The levels below were measured
on the twelve archived control-study light curves, detrended with the verifier's
0.9 day window and with the transit windows masked.

| Quantity | Median | Range |
| --- | ---: | ---: |
| Residual scatter (MAD) | 1183 ppm | 509 to 17853 ppm |
| Lag-1 autocorrelation | 0.053 | 0.006 to 0.998 |
| Strongest low-frequency sinusoid | 229 ppm | 34 to 7125 ppm |

After detrending, the residuals are close to white at the two-minute cadence.
The lag-1 values near 0.99 belong to the two deep eclipsing binaries, where the
masked eclipse still leaves correlated structure. The low-frequency sinusoid is
the stellar variability a real target can carry, and it is the part most likely
to be mistaken for a transit.

The models used in the study bracket that median:

| Model | White scatter | Sinusoid |
| --- | ---: | ---: |
| `quiet` | 300 ppm | none |
| `median` | 1000 ppm | none |
| `variable` | 1000 ppm | 150 ppm at 5 d |
| `strong-variable` | 2000 ppm | 300 ppm at 9 d |

## What is measured

Each trial runs the shipped protocol twice, the way a contribution is actually
handled. The discovery pass detrends with the 0.65 day window. If it reports a
transit-like signal, an independent verifier pass detrends the same photometry
with the 0.9 day window and compares the ephemerides with the rule the worker
uses. The harness calls the same `preprocess`, `periodogram`, `diagnostics`,
`classify` and `compare_periodic` functions as the shipped code, so it measures
the code that runs, not a copy of it.

Two rates are reported, because they answer different questions:

- **Single-pass false alarm**: the discovery pass alone reports a transit-like
  signal on a light curve with no transit.
- **Published rate**: the discovery pass reports it and the verifier pass
  reproduces the ephemeris, which is what would reach the site.

The geometry is two consecutive 27-day sectors at the two-minute cadence, with
the same period grid and duration grid as the shipped search.

## Injection grid

Completeness is measured at 200, 500 and 1000 ppm, over periods of 0.8, 1.7, 3.5
and 7.0 days and durations of 0.045, 0.09 and 0.145 days, with a random epoch
per trial. A recovery requires a period match within 1.5% and a transit-like
classification.

## Reproducing it

The study is seeded, so a rerun with the same arguments gives the same record.

```console
python scripts/screen_calibration.py --trials 150 --injections 60 --workers 4 \
    --output docs/calibration/screen-null-v1.json
```

The full set runs on a hosted runner through the `Screening calibration`
workflow, which uploads the record as an artifact.

## Results

Run of 2026-11-29: 150 null trials per noise model and 60 injection trials per
depth, on a hosted runner with Python 3.12.16, numpy 2.3.4, scipy 1.16.3 and
astropy 7.1.1. The per-trial record is `calibration/screen-null-v1.json`, which
is the run made after the short-period fix below. The null rates are identical
to the run before it, because a noise-only light curve has no phase-0.5 feature
for that fix to remove.

### The null set

| Model | Transit-like | Review | Single-pass false alarm | Published |
| --- | ---: | ---: | ---: | ---: |
| `quiet` | 14 | 15 | 9.3% | 6.7% |
| `median` | 13 | 16 | 8.7% | 5.3% |
| `variable` | 13 | 17 | 8.7% | 6.0% |
| `strong-variable` | 18 | 15 | 12.0% | 10.0% |

Two things follow, and the second is the more important one.

The single-pass false-alarm rate is about 9 to 12%, not the fraction a S/N of 8
suggests. That is the cost of searching roughly 18000 frequencies and four
durations at once, and it is a property of the search, not of the star: the
white-noise models give nearly the same rate at 300 ppm as at 1000 ppm, because
the peak S/N of pure noise does not depend on photometric precision.

The independent verifier pass does not filter those peaks. It removes only about
a third of them, and only because the second pass sometimes classifies the same
peak as review. Both passes read the same photons, so a noise fluctuation that
reached S/N 8 once usually reaches it again. Re-detrending is a check on the
analysis, not independent evidence for the signal.

### Completeness

| Injected depth | Screened | Period matched | Recovered | Verified |
| --- | ---: | ---: | ---: | ---: |
| 200 ppm | 46.7% | 43.3% | 31.7% | 31.7% |
| 500 ppm | 91.7% | 95.0% | 91.7% | 90.0% |
| 1000 ppm | 100.0% | 98.3% | 98.3% | 98.3% |

The first run of this study was not monotonic in depth, and the reason was a
defect in the screen rather than a property of the search. That is described
below, together with the fix that is now in the shipped code.

### The short-period secondary defect

The cause is the detrending window, and it is measurable. The same injected
transit, the same noise, only the median window changes:

| Period | Duration | Duty | Window 0.65 d | Window 0.9 d | Window 1.5 d | Window 2.5 d |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 0.80 d | 0.145 d | 18.1% | 14.0 sigma | -6.8 | 0.8 | -1.7 |
| 0.80 d | 0.090 d | 11.2% | 6.6 sigma | -4.7 | -0.4 | -2.1 |
| 3.50 d | 0.090 d | 2.6% | 1.1 | 1.5 | 1.5 | 1.7 |

A median filter whose width is comparable to the orbital period absorbs part of
the transit and leaves a broad feature half an orbit away. The discovery pass
uses the 0.65 day window, so for short-period signals it manufactured the very
eclipse it then reported. In the first run every rejected 1000 ppm injection was
a real transit at S/N 53 to 69, rejected by this test alone.

Two candidate discriminators were measured and rejected. Eclipse shape does not
work: a real secondary is not obliged to be as narrow as the primary, and the
archived binary TIC 307490686 shows shoulders of its own. Duty cycle does not
work either: a catalogued binary sits at a 9.0% duty cycle and a manufactured
feature at 18.1%, and their magnitudes overlap.

What does work is where the measurement is made. When the search window reaches
half the orbit, the secondary is now re-measured on photometry detrended with a
window of two periods, which the filter cannot use to shape a transit. The
recomputation costs one preprocess pass per sector and no search, and it does
not fire for longer periods, whose window is already well below the orbit.

The archived controls keep every secondary-only rejection after the change:
230.4, 19.3 and 7.9 sigma for TIC 147131974, 279569718 and 307490686. All six
binaries still reach false-positive review. On the injection grid the
manufactured rejections fall to 1.7 sigma or less, which is what restored the
completeness above.

### Operating curve

Both quantities come from the same recorded trials, so the trade-off between
them is measured rather than assumed. The null column counts every trial whose
peak reached the cut, whatever the screen then called it.

| S/N cut | Null over cut | 200 ppm | 500 ppm | 1000 ppm |
| ---: | ---: | ---: | ---: | ---: |
| 8 | 20.2% | 31.7% | 91.7% | 98.3% |
| 9 | 9.0% | 25.0% | 88.3% | 98.3% |
| 10 | 1.7% | 16.7% | 78.3% | 98.3% |
| 11 | 0.2% | 11.7% | 71.7% | 98.3% |
| 12 | 0.0% | 8.3% | 68.3% | 96.7% |
| 14 | 0.0% | 5.0% | 58.3% | 93.3% |

Raising the cut from 8 to 10 would remove most of the false alarms at a cost of
about thirteen points of 500 ppm completeness. It would also change the
published control study, which reports four of six known planet ephemerides
recovered at S/N 8 and three of six at S/N 10. That trade-off is a decision for
the project, not a defect to fix quietly.
