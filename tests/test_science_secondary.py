"""A phase curve is not a secondary eclipse.

The secondary-eclipse screening compares the flux near phase 0.5 with an
out-of-transit reference. If that reference is taken beside the primary, half an
orbit away, any smooth brightness change across the orbit is measured as a
secondary eclipse. A hot Jupiter with a strong phase curve and no eclipse at all
would then be sent to false-positive review, which loses a real planet.

Measured with these synthetic curves at 300 ppm white noise, a 150 ppm phase
curve and no secondary used to read 7.8 to 12.8 sigma at every geometry tried.
Against the local reference it reads below 1 sigma up to a 5% duty cycle, 6.6
sigma at 9% and more when the transit covers a large part of the orbit. That
residual is a real limit of band photometry: once the eclipse window is wide,
the nearest out-of-transit band sits close to the phase-curve maximum. The
screen then stays conservative, which sends an object to review instead of
publishing it.

These tests use synthetic light curves only.
"""

import numpy as np

from ltd import science

PERIOD = 3.1828
EPOCH = 100.42
DURATION = 0.09
DEPTH = 500e-6
EXPOSURE = 1800 / 86400
SECTOR_DAYS = 27.0
NOISE = 300e-6


def curve(phase_curve_ppm=0.0, secondary_ppm=0.0, seed=7, period=PERIOD, duration=DURATION):
    """A real transit, an optional phase curve and an optional secondary eclipse."""
    rng = np.random.default_rng(seed)
    times, labels = [], []
    for index in range(3):
        start = index * 29.0
        t = np.arange(start, start + SECTOR_DAYS, EXPOSURE)
        times.append(t)
        labels.append(np.full(len(t), index + 1))
    t = np.concatenate(times)
    sector = np.concatenate(labels)
    y = np.ones_like(t)
    transit = np.abs(((t - EPOCH + 0.5 * period) % period) - 0.5 * period) <= 0.5 * duration
    y = y - DEPTH * transit
    if phase_curve_ppm:
        # Maximum at phase 0: the dayside faces the observer at superior conjunction.
        y = y + phase_curve_ppm * 1e-6 * np.cos(2 * np.pi * (t - EPOCH) / period)
    if secondary_ppm:
        eclipse = np.abs(((t - (EPOCH + period / 2) + 0.5 * period) % period)
                         - 0.5 * period) <= 0.5 * duration
        y = y - secondary_ppm * 1e-6 * eclipse
    y = y + rng.normal(0, NOISE, t.size)
    return t, y, np.full(t.size, NOISE), sector


def screen(phase_curve_ppm=0.0, secondary_ppm=0.0, **geometry):
    t, y, dy, sector = curve(phase_curve_ppm, secondary_ppm, **geometry)
    signal = {"period_days": geometry.get("period", PERIOD), "epoch_btjd": EPOCH,
              "duration_days": geometry.get("duration", DURATION), "depth": DEPTH}
    stats = science.diagnostics(t, y, dy, signal, sector)
    stats.setdefault("harmonic_delta_log_likelihood", 0.0)
    label = science.classify({**signal, "snr": 30.0}, stats, [])
    return stats, label


def sigma(stats):
    secondary = stats["secondary_at_phase_half"]
    assert secondary is not None
    return secondary["depth"] / secondary["robust_white_error"]


def test_a_clean_transit_shows_no_secondary():
    stats, label = screen()
    assert abs(sigma(stats)) < 6
    assert label == "transit_like_signal"


def test_a_strong_phase_curve_is_not_a_secondary_eclipse():
    """150 ppm is a hot Jupiter's phase-curve amplitude and is not an eclipse."""
    stats, label = screen(phase_curve_ppm=150.0)
    assert abs(sigma(stats)) < 6
    assert label == "transit_like_signal"


def test_a_very_strong_phase_curve_is_not_a_secondary_eclipse():
    stats, label = screen(phase_curve_ppm=300.0)
    assert abs(sigma(stats)) < 6
    assert label == "transit_like_signal"


def test_a_phase_curve_on_a_short_period_planet_is_not_an_eclipse():
    """A 2.2 h transit on a 2 d orbit is a 4.5% duty cycle and still a planet."""
    stats, label = screen(phase_curve_ppm=150.0, period=2.0)
    assert abs(sigma(stats)) < 6
    assert label == "transit_like_signal"


def test_a_real_secondary_eclipse_is_still_detected():
    stats, label = screen(secondary_ppm=300.0)
    assert sigma(stats) > 6
    assert label == "false_positive_review"


def test_a_real_secondary_survives_a_phase_curve():
    """The fix must not trade a false positive for a false negative."""
    stats, label = screen(phase_curve_ppm=150.0, secondary_ppm=300.0)
    assert sigma(stats) > 6
    assert label == "false_positive_review"


def test_a_secondary_is_detected_in_the_published_short_period_geometry():
    """A 0.667 d signal with a 4.5 h transit is itself an eclipsing-binary shape.

    The local band is narrow there but must still see a 300 ppm eclipse.
    """
    stats, label = screen(secondary_ppm=300.0, period=0.6673, duration=0.189)
    assert sigma(stats) > 6
    assert label == "false_positive_review"


def short_period_curve(secondary_ppm=0.0, seed=11, period=0.8, duration=0.145):
    """A 1000 ppm transit whose orbit is barely longer than the filter window."""
    rng = np.random.default_rng(seed)
    times, labels = [], []
    for index in range(2):
        start = index * 29.0
        t = np.arange(start, start + SECTOR_DAYS, 120 / 86400)
        times.append(t)
        labels.append(np.full(len(t), index + 1))
    t = np.concatenate(times)
    y = 1 + rng.normal(0, 1e-3, t.size)
    y = y - 1000e-6 * (np.abs(science.phase(t, period, EPOCH)) < duration / 2)
    if secondary_ppm:
        eclipse = np.abs(science.phase(t, period, EPOCH + period / 2)) < duration / 2
        y = y - secondary_ppm * 1e-6 * eclipse
    raw = np.column_stack((t, y, np.full(t.size, 1e-3), np.zeros(t.size, dtype=int)))
    return raw, np.concatenate(labels)


def test_the_short_window_manufactures_a_secondary():
    """The defect itself, so a regression cannot pass unnoticed."""
    raw, labels = short_period_curve()
    t, y, dy = science.preprocess(raw, 0.65).T
    signal, stats, _ = science.distribution(t, y, dy, labels[: len(t)], draws=0)
    assert sigma(stats) > 6
    assert science.classify(signal, stats, []) == "false_positive_review"


def test_the_longer_window_clears_the_manufactured_secondary():
    raw, labels = short_period_curve()
    t, y, dy = science.preprocess(raw, 0.65).T
    signal, stats, _ = science.distribution(t, y, dy, labels[: len(t)], draws=0)
    longer = science.secondary_at_half_period([raw], signal, 0.65)
    assert longer is not None
    stats["secondary_at_phase_half"] = longer
    assert longer["depth"] / longer["robust_white_error"] < 6
    assert science.classify(signal, stats, []) == "transit_like_signal"


def test_the_longer_window_keeps_a_real_secondary():
    """A genuine eclipse must survive the recomputation."""
    raw, labels = short_period_curve(secondary_ppm=3000.0)
    t, y, dy = science.preprocess(raw, 0.65).T
    signal, stats, _ = science.distribution(t, y, dy, labels[: len(t)], draws=0)
    longer = science.secondary_at_half_period([raw], signal, 0.65)
    assert longer is not None
    assert longer["depth"] / longer["robust_white_error"] > 6


def test_a_long_period_signal_keeps_the_search_window():
    """The recomputation must not fire when the filter is already well below the orbit."""
    assert science.secondary_window(7.0, 0.65) == 0.65
    assert science.secondary_window(3.18, 0.9) == 0.9
    assert science.secondary_window(0.8, 0.65) == 1.6
    assert science.secondary_window(1.96, 0.9) == 0.9
