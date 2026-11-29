"""The search range must come from the data, and its edges must be recorded.

These tests guard the property that replaced the fixed 14-day ceiling: a search
covers the interval its own baseline and event gate allow, says what it did not
cover, and flags the alternatives a single peak statistic cannot exclude.
"""

import numpy as np
import pytest

from ltd import science, searchspace

DURATIONS = science.DURATIONS


def two_minute_time(days, gap_after=None):
    cadence = 120 / 86400
    count = int(days / cadence)
    time = np.arange(count) * cadence
    if gap_after is not None:
        time[gap_after:] += 3.0
    return time


def test_one_sector_cannot_promise_a_period_it_cannot_confirm():
    """A 27-day baseline yields two transits at 14 d, and the gate needs three."""
    description = searchspace.describe(two_minute_time(27.0), DURATIONS)
    assert description["status"] == "ok"
    assert description["maximum_by_events_days"] == pytest.approx(9.0, rel=1e-3)
    assert description["searched_days"][1] == pytest.approx(9.0, rel=1e-3)
    # 14 days is beyond the event gate for this baseline, so it is not searched.
    assert description["searched_days"][1] < 14.0


def test_more_sectors_extend_the_range_past_the_old_ceiling():
    """Six sectors reach a period the fixed 14-day cap could never have found."""
    description = searchspace.describe(two_minute_time(6 * 27.0), DURATIONS)
    assert description["searched_days"][1] > 14.0
    assert description["searched_days"][1] == pytest.approx(6 * 27.0 / 3, rel=1e-3)


def test_the_range_never_exceeds_the_two_cycle_limit():
    description = searchspace.describe(two_minute_time(60.0), DURATIONS)
    assert description["searched_days"][1] <= 60.0 / searchspace.MIN_CYCLES + 1e-6


def test_the_realized_resolution_is_reported_against_the_ideal():
    """Coarsening the grid is allowed; hiding it is not.

    At the default trial budget the grid is coarser than the textbook spacing
    over the whole range. That is a real loss of sensitivity to narrow transits,
    and the ratio is what makes it visible instead of implied.
    """
    coarse = searchspace.describe(two_minute_time(54.0), DURATIONS, trial_budget=4000)
    assert coarse["trials"] == 4000
    assert coarse["resolution_ratio"] > 1.0
    assert coarse["resolution_note"]

    default = searchspace.describe(two_minute_time(54.0), DURATIONS)
    assert default["trials"] == searchspace.LEGACY_TRIAL_BUDGET
    # A larger budget is a finer grid, so a smaller ratio.
    assert default["resolution_ratio"] < coarse["resolution_ratio"]
    assert default["resolution_ratio"] > 1.0

    generous = searchspace.describe(two_minute_time(54.0), DURATIONS, trial_budget=2_000_000)
    assert generous["resolution_ratio"] == pytest.approx(1.0)


def test_the_uncovered_region_is_named_with_its_reason():
    description = searchspace.describe(two_minute_time(60.0), DURATIONS)
    uncovered = description["uncovered"]
    assert uncovered["days"] is not None
    assert uncovered["days"][0] == pytest.approx(60.0 / 3, rel=1e-3)
    assert "single-transit" in uncovered["reason"]


def test_a_short_baseline_reports_a_failure_instead_of_a_range():
    description = searchspace.describe(two_minute_time(1.0), DURATIONS)
    assert description["status"] == "baseline_too_short"
    assert description["searched_days"] is None


def test_the_legacy_policy_is_still_available_and_named():
    description = searchspace.describe(two_minute_time(54.0), DURATIONS,
                                       policy=searchspace.LEGACY_POLICY)
    assert description["policy"] == searchspace.LEGACY_POLICY
    assert description["searched_days"][1] == pytest.approx(14.0)


def test_the_legacy_grid_is_byte_stable():
    """Replay of a pre-policy report depends on this grid not drifting."""
    time = two_minute_time(54.0)
    first = science.legacy_grid(time)
    second = science.legacy_grid(time)
    assert np.array_equal(first, second)
    assert first.max() == pytest.approx(14.0)
    assert first.min() == pytest.approx(0.5)


class Spectrum:
    def __init__(self, periods, power=None):
        self.period = np.asarray(periods, dtype=float)
        self.power = np.asarray(power if power is not None else np.ones_like(self.period), dtype=float)


def test_a_harmonic_with_comparable_power_makes_the_period_ambiguous():
    periods = np.linspace(0.5, 20.0, 4000)
    power = np.ones_like(periods)
    power[np.argmin(np.abs(periods - 7.0))] = 100.0
    power[np.argmin(np.abs(periods - 3.5))] = 95.0
    result = searchspace.harmonic_ambiguity(Spectrum(periods, power), 7.0)
    assert result["ambiguous"] is True
    assert result["strongest"]["ratio"] == 0.5
    assert result["strongest"]["power_ratio"] == pytest.approx(0.95, rel=1e-3)


def test_a_harmonic_with_negligible_power_is_not_ambiguous():
    periods = np.linspace(0.5, 20.0, 4000)
    power = np.ones_like(periods)
    power[np.argmin(np.abs(periods - 7.0))] = 100.0
    power[np.argmin(np.abs(periods - 3.5))] = 12.0
    result = searchspace.harmonic_ambiguity(Spectrum(periods, power), 7.0)
    assert result["ambiguous"] is False


def test_the_tess_orbital_period_is_flagged_as_instrumental():
    """13.7 days is the spacecraft orbit, and a blind search finds it."""
    result = searchspace.instrumental_period(13.75)
    assert result["suspect"] is True
    assert result["nearest"]["label"] == "TESS orbital period"


def test_a_real_planet_period_is_not_flagged():
    """TIC 231702397 is a catalogued planet at 5.078 d.

    A momentum-dump window around 5 d flagged it. A diagnostic that flags real
    planets is worse than no diagnostic, so this test pins the correction.
    """
    for period in (5.078, 3.41, 7.396, 4.088, 1.431, 2.989, 5.427):
        assert searchspace.instrumental_period(period)["suspect"] is False, period


def test_white_noise_reports_a_ratio_near_one():
    rng = np.random.default_rng(7)
    time = two_minute_time(27.0)
    flux = 1 + rng.normal(0, 1e-3, time.size)
    result = searchspace.red_noise(time, flux)
    assert result["status"] == "measured"
    assert 0.6 < result["red_noise_ratio"] < 1.6


def test_correlated_noise_inflates_the_reported_error():
    rng = np.random.default_rng(11)
    time = two_minute_time(27.0)
    noise = rng.normal(0, 1e-3, time.size)
    # A slow drift is exactly what a white-noise error model understates.
    flux = 1 + noise + 6e-4 * np.sin(2 * np.pi * time / 6.0)
    result = searchspace.red_noise(time, flux)
    assert result["red_noise_ratio"] > 1.3
    assert result["inflated_error_factor"] == pytest.approx(result["red_noise_ratio"])


def test_search_coverage_names_what_was_and_was_not_searched():
    time = two_minute_time(60.0)
    periods, description = searchspace.grid(time, DURATIONS)
    spectrum = Spectrum(periods, np.ones_like(periods))
    signal = {"period_days": float(periods[len(periods) // 2]), "duration_days": 0.09}
    coverage = searchspace.search_coverage(description, signal, spectrum)
    assert coverage["policy"] == searchspace.POLICY_VERSION
    assert coverage["searched_days"] == [pytest.approx(periods.min()), pytest.approx(periods.max())]
    assert coverage["uncovered"]["days"] is not None
    assert coverage["selected"]["at_boundary"] is False


def test_the_distribution_records_the_search_and_its_ambiguities():
    """The diagnostics reach the report, not just the library."""
    rng = np.random.default_rng(3)
    time = two_minute_time(27.0)
    flux = 1 + rng.normal(0, 8e-4, time.size)
    period, epoch, duration, depth = 3.31, float(time[0] + 0.4), 0.09, 4e-3
    phase = (time - epoch + period / 2) % period - period / 2
    flux = flux - depth * (np.abs(phase) < duration / 2)
    signal, stats, _ = science.distribution(time, flux, np.full(time.size, 8e-4),
                                            np.ones(time.size), draws=0,
                                            policy=searchspace.POLICY_VERSION)
    assert stats["search"]["policy"] == searchspace.POLICY_VERSION
    assert stats["search"]["searched_days"][1] == pytest.approx(9.0, rel=1e-3)
    assert stats["harmonic_ambiguity"]["status"] == "measured"
    assert stats["instrumental_period"]["status"] == "measured"
    assert stats["red_noise"]["status"] == "measured"
    assert signal["period_days"] == pytest.approx(period, rel=0.02)
