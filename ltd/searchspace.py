"""What region of period space was actually searched, and what the edges mean.

The reference engine used to cap every periodic search at 14 days. That cap was
arbitrary in both directions: it discarded real coverage when a target had six
sectors of photometry, and it promised coverage it could not deliver when a
target had one, because a 14-day period in a 27-day baseline yields two transits
and the event gate needs three.

This module replaces the constant with a policy derived from the observations,
and it records the region that results so a reader can tell a non-detection from
an unsearched interval. Two separate questions are answered:

1. **Where may a period be searched?** Bounded by the baseline, by the number of
   transits the event gate needs, and by the cost of the grid.
2. **Is the selected peak trustworthy at that edge?** A peak on a boundary, on a
   harmonic, on a known spacecraft periodicity, or in red noise is a candidate
   whose interpretation is limited, and each case is recorded separately rather
   than folded into one "quality" number.

Nothing here changes a verdict. A boundary peak is a statement about the
measurement, and turning it into a rejection rule is a policy decision that this
module deliberately leaves to the caller.
"""

import numpy as np

POLICY_VERSION = "search-policy-v1"
# The grid the reference engine used before this module existed. Replay of a
# report written under it must reproduce its series byte for byte, so it stays
# available and is never silently replaced.
LEGACY_POLICY = "bls-fixed-v1"
LEGACY_MAXIMUM_DAYS = 14.0
LEGACY_TRIAL_BUDGET = 18000
PERIOD_FLOOR_DAYS = 0.5
# At least this many orbital cycles must fit in the baseline for a period to be
# measurable at all. Two is the minimum for a period rather than a single event.
MIN_CYCLES = 2.2

# Spacecraft periodicities that a blind search will find, because they are
# genuinely periodic in the data. A peak near one of these is a hypothesis about
# the instrument, not a planet.
#
# The list is deliberately short. Momentum dumps recur every ~2.5 days, but a dump
# is a discontinuity rather than a periodic signal, and a 2% window around 2.5 or
# 5 days would flag ordinary planet periods: measured on the committed control
# study, a real 5.077-day planet fell inside it. A diagnostic that flags real
# planets is worse than no diagnostic, so only orbit-related periods remain.
INSTRUMENTAL_PERIODS = (
    (13.7, "TESS orbital period"),
    (27.4, "TESS sector length (two orbits)"),
    (6.85, "half the TESS orbital period"),
)
INSTRUMENTAL_TOLERANCE = 0.01


def describe(time, durations, *, trial_budget=LEGACY_TRIAL_BUDGET, min_events=3,
             period_floor=PERIOD_FLOOR_DAYS, policy=POLICY_VERSION):
    """Derive the period range a search may cover, with its cost and its gaps.

    `trial_budget` is the number of trial frequencies the caller is willing to
    pay for. It does not truncate the range; it sets the spacing, and the
    realized spacing is reported against the ideal so the loss of resolution is
    visible instead of implied.
    """
    time = np.asarray(time, dtype=float)
    baseline = float(np.ptp(time)) if len(time) else 0.0
    if policy == LEGACY_POLICY:
        return _legacy(baseline, durations)
    if baseline <= 0:
        return {"policy": policy, "status": "insufficient_baseline",
                "searched_days": None, "baseline_days": baseline}
    # A peak can only pass the event gate if this many transits fit.
    event_limited = baseline / max(min_events, 1)
    # A period needs at least two cycles to be a period rather than an event.
    cycle_limited = baseline / MIN_CYCLES
    maximum = float(min(event_limited, cycle_limited))
    if maximum <= period_floor:
        return {"policy": policy, "status": "baseline_too_short",
                "searched_days": None, "baseline_days": baseline,
                "maximum_by_events_days": event_limited}
    low, high = 1 / maximum, 1 / period_floor
    span = high - low
    # The spacing a box search needs so the accumulated phase error stays below
    # a quarter of the shortest duration over the whole baseline.
    ideal = float(np.min(durations)) / (4 * baseline ** 2)
    count = int(np.ceil(span / ideal)) + 1
    if count <= trial_budget:
        step, realized = ideal, count
    else:
        step, realized = span / (trial_budget - 1), trial_budget
    periods = 1 / (low + step * np.arange(realized))
    return {"policy": policy, "status": "ok", "baseline_days": baseline,
            "searched_days": [float(periods.min()), float(periods.max())],
            "periods": periods,
            "step_per_day": float(step), "ideal_step_per_day": float(ideal),
            "resolution_ratio": float(step / ideal) if ideal > 0 else None,
            "trials": int(realized),
            "maximum_by_events_days": float(event_limited),
            "maximum_by_cycles_days": float(cycle_limited),
            "events_at_maximum": float(baseline / float(periods.max())),
            "uncovered": _uncovered(baseline, periods.max(), min_events),
            "resolution_note": ("the grid was coarsened to the trial budget; a "
                                "narrow transit at the long-period end can fall "
                                "between trial periods") if count > trial_budget else None}


def _uncovered(baseline, searched_maximum, min_events):
    """The long-period interval a periodic search did not cover, and why.

    A periodic box search cannot reach a period that yields fewer than
    `min_events` transits, so the region between the event limit and the
    two-cycle limit is reported as uncovered rather than as searched and empty.
    """
    two_cycle = baseline / MIN_CYCLES
    event_limit = baseline / max(min_events, 1)
    if two_cycle <= event_limit + 1e-9:
        return {"days": None, "reason": "the event gate is the binding limit"}
    return {"days": [float(event_limit), float(two_cycle)],
            "reason": (f"a period above {event_limit:.2f} d cannot produce "
                       f"{min_events} transits in this baseline, so a periodic "
                       "search cannot confirm it; the single-transit path is the "
                       "scientifically appropriate method there")}


def _legacy(baseline, durations):
    maximum = min(LEGACY_MAXIMUM_DAYS, baseline / MIN_CYCLES)
    return {"policy": LEGACY_POLICY, "status": "ok", "baseline_days": baseline,
            "searched_days": [PERIOD_FLOOR_DAYS, float(maximum)] if maximum > PERIOD_FLOOR_DAYS else None,
            "step_per_day": None, "ideal_step_per_day": None, "resolution_ratio": None,
            "trials": None, "uncovered": None,
            "resolution_note": "legacy fixed grid, retained for replay"}


def grid(time, durations, **options):
    """Convenience wrapper returning the trial periods for a BLS call."""
    description = describe(time, durations, **options)
    if description.get("periods") is None:
        return None, description
    return description["periods"], description


# ---------------------------------------------------------------------------
# Boundary and ambiguity diagnostics
# ---------------------------------------------------------------------------

def harmonic_ambiguity(spectrum, period, tolerance=0.02):
    """Whether a harmonic of the selected period fits the data nearly as well.

    A periodic box search on a real transit often peaks at half the true period,
    because two dips per cycle still fit. The comparison is between the selected
    peak and the nearest trial period to each of its harmonics, so it answers
    "would a different period have been chosen" rather than "is this a harmonic"
    in the abstract.
    """
    periods = np.asarray(spectrum.period, dtype=float)
    power = np.asarray(spectrum.power, dtype=float)
    if not len(periods) or not np.isfinite(power).any():
        return {"status": "unavailable"}
    selected = float(np.nanmax(power))
    if selected <= 0:
        return {"status": "unavailable"}
    order = np.argsort(periods)
    periods, power = periods[order], power[order]
    found = []
    for ratio in (0.5, 1 / 3, 2.0, 3.0):
        target = period * ratio
        if target < periods.min() or target > periods.max():
            continue
        index = int(np.argmin(np.abs(periods - target)))
        relative = abs(periods[index] / target - 1)
        if relative > tolerance:
            continue
        found.append({"ratio": ratio, "period_days": float(periods[index]),
                      "power_ratio": float(power[index] / selected)})
    best = max(found, key=lambda item: item["power_ratio"]) if found else None
    return {"status": "measured", "harmonics": found,
            "strongest": best,
            # A harmonic at comparable power makes the period ambiguous, not wrong.
            "ambiguous": bool(best and best["power_ratio"] >= 0.8)}


def instrumental_period(period, tolerance=INSTRUMENTAL_TOLERANCE):
    """Whether a period coincides with a known spacecraft or observing cadence."""
    matches = []
    for value, label in INSTRUMENTAL_PERIODS:
        # Multiples of two only: a first harmonic of the orbit is already an
        # explicit entry, and allowing halves of every entry would flag ordinary
        # planet periods as instrumental.
        for multiple in (1.0, 2.0):
            candidate = value * multiple
            if abs(period / candidate - 1) <= tolerance:
                matches.append({"period_days": candidate, "label": label,
                                "multiple": multiple,
                                "relative_offset": float(period / candidate - 1)})
    matches.sort(key=lambda item: abs(item["relative_offset"]))
    return {"status": "measured", "matches": matches,
            "suspect": bool(matches), "nearest": matches[0] if matches else None}


def red_noise(time, flux, *, block_days=0.5):
    """How far the out-of-transit scatter departs from white noise.

    A white-noise depth error understates the uncertainty on a light curve with
    correlated structure. The ratio reported here is the observed scatter of
    block means against the scatter white noise would give, so a value near one
    supports the white-noise assumption and a larger value quantifies how much
    it is violated.
    """
    time = np.asarray(time, dtype=float)
    flux = np.asarray(flux, dtype=float)
    if len(time) < 100:
        return {"status": "insufficient_cadence"}
    order = np.argsort(time)
    time, flux = time[order], flux[order]
    centred = flux - np.median(flux)
    white = float(1.4826 * np.median(np.abs(centred - np.median(centred))))
    if white <= 0:
        return {"status": "degenerate_scatter"}
    breaks = np.flatnonzero(np.diff(time) > 0.25) + 1
    ratios = []
    for segment in np.split(np.arange(len(time)), breaks):
        if len(segment) < 50:
            continue
        t = time[segment]
        cadence = float(np.median(np.diff(t)))
        width = max(2, int(round(block_days / cadence)))
        blocks = len(segment) // width
        if blocks < 8:
            continue
        binned = centred[segment][: blocks * width].reshape(blocks, width).mean(axis=1)
        expected = white / np.sqrt(width)
        observed = float(1.4826 * np.median(np.abs(binned - np.median(binned))))
        if expected > 0:
            ratios.append(observed / expected)
    lag = None
    if len(centred) > 3:
        a, b = centred[:-1], centred[1:]
        if a.std() > 0 and b.std() > 0:
            lag = float(np.corrcoef(a, b)[0, 1])
    if not ratios:
        return {"status": "insufficient_blocks", "lag1": lag}
    ratio = float(np.median(ratios))
    return {"status": "measured", "block_days": block_days, "red_noise_ratio": ratio,
            "lag1": lag, "per_visit": ratios,
            "inflated_error_factor": float(max(1.0, ratio)),
            "interpretation": ("white noise is a reasonable model" if ratio < 1.3 else
                               "correlated noise inflates the depth error by this factor")}


def search_coverage(description, signal, spectrum=None):
    """A compact, machine-readable record of what the search covered.

    This is the field a later agent reads to decide whether a target's parameter
    space is worth searching again, so it names the searched interval, the
    resolution actually achieved, and every region deliberately not covered.
    """
    coverage = {"policy": description.get("policy"),
                "baseline_days": description.get("baseline_days"),
                "searched_days": description.get("searched_days"),
                "trials": description.get("trials"),
                "step_per_day": description.get("step_per_day"),
                "ideal_step_per_day": description.get("ideal_step_per_day"),
                "resolution_ratio": description.get("resolution_ratio"),
                "uncovered": description.get("uncovered")}
    if spectrum is not None and signal is not None and signal.get("period_days") is not None:
        coverage["selected"] = period_position(spectrum, signal["period_days"],
                                               signal.get("duration_days"))
    return coverage


def period_position(spectrum, period, duration=None, tolerance=0.005, duration_ceiling=0.185):
    """Where the selected period sits inside the searched interval."""
    periods = np.asarray(spectrum.period, dtype=float)
    low, high = float(periods.min()), float(periods.max())
    at_low = period <= low * (1 + tolerance)
    at_high = period >= high * (1 - tolerance)
    return {"searched_days": [low, high],
            "position": float((period - low) / (high - low)) if high > low else None,
            "tolerance_fraction": tolerance,
            "at_boundary": bool(at_low or at_high),
            "edge": "low" if at_low else "high" if at_high else None,
            "duration_at_maximum": bool(duration is not None and duration >= duration_ceiling)}
