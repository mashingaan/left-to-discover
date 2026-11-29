"""An independent periodic transit detector.

This is a second opinion, not a second copy. It answers the same physical
question — is there a periodic box-shaped dimming — but reaches the answer by a
different route at every step that could hide a mistake:

| Step | Reference engine (`ltd.science`) | This detector |
| --- | --- | --- |
| Quality mask | inline in `preprocess` | `quality_mask` |
| Detrending | `scipy.ndimage.median_filter` | iteratively clipped spline |
| Period grid | BLS frequency grid from `DURATIONS[0]` and baseline | grid derived from the transit duty cycle |
| Statistic | BLS depth S/N over an unbinned box grid | binned folded chi-square reduction of a trapezoid |
| Periodogram | `astropy.timeseries.BoxLeastSquares` | FFT circular correlation over folded bins |
| Parameters | BLS peak plus a separate trapezoid fit | weighted least-squares trapezoid on the fold, with covariance |
| Significance | analytic S/N plus optional permutation | Gaussian-equivalent from the chi-square reduction |

The two detectors share the physical hypothesis (a periodic, flat-bottomed dip),
the same photons, and the same numpy/scipy stack. They therefore share the
failure modes that come from the data rather than from the algorithm: correlated
stellar variability, dilution by a blended eclipsing binary, a real transit
shorter than one cadence, and any error in the archive product itself. Agreement
between them is weak evidence when both inherit the same noise; disagreement is
the informative case, and it is preserved rather than resolved by majority.

No function in this module imports `ltd.science`. That is enforced by a test, so
the independence is a checked property rather than a claim.
"""

import numpy as np
from scipy.interpolate import LSQUnivariateSpline
from scipy.optimize import least_squares

DETECTOR_VERSION = "ltd-detector-folded-v1"
# Search geometry. Deliberately not read from the reference engine.
PERIOD_MIN_DAYS = 0.5
PERIOD_MAX_DAYS = 14.0
DURATIONS_DAYS = (0.045, 0.075, 0.125, 0.185)
INGRESS_FRACTION = 0.25
PHASE_BINS = 240
# One bin must stay well below the shortest duration for a box to be resolved.
MIN_BINS_PER_DURATION = 6.0
MIN_CADENCES = 200
MIN_COVERED_EVENTS = 3
GAP_DAYS = 0.25


def quality_mask(raw):
    """Reject non-finite, non-positive-error and flagged cadences."""
    raw = np.asarray(raw, dtype=float)
    finite = np.isfinite(raw[:, :3]).all(axis=1)
    usable = finite & (raw[:, 2] > 0)
    if raw.shape[1] > 3:
        usable &= raw[:, 3] == 0
    return usable


def segments(time):
    """Split on gaps, as visits do not share a common trend."""
    breaks = np.flatnonzero(np.diff(time) > GAP_DAYS) + 1
    return np.split(np.arange(len(time)), breaks)


def detrend(time, flux, error, window_days, clip=3.0, iterations=3):
    """Iteratively clipped spline trend, independent of the reference filter.

    Knots are placed every `window_days`, so the trend cannot follow a transit
    that is shorter than a window. Each pass refits after masking points that
    deviate by more than `clip` robust standard deviations.
    """
    trend = np.ones_like(flux)
    keep = np.ones(len(flux), dtype=bool)
    for index in segments(time):
        if len(index) < 12:
            keep[index] = False
            continue
        t, y = time[index], flux[index]
        span = t[-1] - t[0]
        count = max(2, int(np.floor(span / window_days)))
        knots = np.linspace(t[0], t[-1], count + 2)[1:-1]
        inner = np.ones(len(index), dtype=bool)
        local = np.ones_like(y)
        for _ in range(iterations):
            if inner.sum() < len(knots) + 3:
                break
            spline = LSQUnivariateSpline(t[inner], y[inner], knots, k=3)
            local = spline(t)
            residual = y - local
            scatter = 1.4826 * np.median(np.abs(residual[inner] - np.median(residual[inner])))
            if not np.isfinite(scatter) or scatter <= 0:
                break
            updated = np.abs(residual) <= clip * scatter
            if updated.sum() < len(knots) + 3:
                break
            if np.array_equal(updated, inner):
                break
            inner = updated
        if inner.sum() < len(knots) + 3:
            keep[index] = False
            continue
        trend[index] = local
    valid = keep & (trend > 0)
    return flux / np.where(valid, trend, 1.0), valid


def prepare(raw, window_days=0.75):
    """Quality mask, normalization, detrending and cadence sanity."""
    usable = quality_mask(raw)
    if usable.sum() < MIN_CADENCES:
        return None, "insufficient_cadence"
    time, flux, error = raw[usable, :3].T
    order = np.argsort(time)
    time, flux, error = time[order], flux[order], error[order]
    if np.any(np.diff(time) <= 0):
        return None, "unsorted_times"
    # Normalize before detrending. A spline on raw electrons per second is
    # numerically unstable, and the reference engine normalizes as well.
    level = float(np.median(flux))
    if not np.isfinite(level) or level <= 0:
        return None, "invalid_flux"
    flux, error = flux / level, error / level
    normalized, valid = detrend(time, flux, error, window_days)
    if valid.sum() < MIN_CADENCES:
        return None, "insufficient_cadence"
    time, normalized, error = time[valid], normalized[valid], error[valid]
    if np.ptp(time) < 2 * PERIOD_MIN_DAYS:
        return None, "insufficient_baseline"
    return {"time": time, "flux": normalized, "error": error}, None


def period_grid(time, durations=DURATIONS_DAYS, cap=3000):
    """Trial periods from the transit duty cycle, not from a frequency cap.

    A trial period is adequate when the accumulated phase error over the whole
    baseline stays below a quarter of the shortest duration, which is the
    criterion a box search needs to avoid missing the dip. The count is capped
    for cost, and the realized step is reported so a user can see the
    resolution that was actually searched.
    """
    baseline = float(np.ptp(time))
    if baseline <= 0:
        return np.array([PERIOD_MIN_DAYS]), None, "insufficient_baseline"
    ideal = min(durations) / (4 * baseline ** 2)
    low, high = 1 / PERIOD_MAX_DAYS, 1 / PERIOD_MIN_DAYS
    count = int(np.ceil((high - low) / ideal)) + 1
    step = ideal if count <= cap else (high - low) / (cap - 1)
    count = min(count, cap)
    frequencies = low + step * np.arange(count)
    return 1 / frequencies, {"step_per_day": float(step), "count": int(count),
                             "ideal_step_per_day": float(ideal)}, None


def _binned(phase, flux, error, bins):
    """Weighted per-bin mean on a circular phase grid."""
    weights = 1 / error ** 2
    index = np.floor(phase * bins).astype(np.int64) % bins
    counts = np.bincount(index, minlength=bins).astype(float)
    weight = np.bincount(index, weights=weights, minlength=bins)
    weighted = np.bincount(index, weights=weights * flux, minlength=bins)
    mean = np.divide(weighted, weight, out=np.zeros(bins), where=weight > 0)
    return mean, weight, counts


def _window_sums(values, widths, bins):
    """Circular sum over a window of `width` bins, for every start and every row.

    A per-row window width is what the search needs: the same physical duration
    covers more phase bins at a short period than at a long one.
    """
    doubled = np.concatenate([values, values], axis=1)
    cumulative = np.concatenate([np.zeros((values.shape[0], 1)), np.cumsum(doubled, axis=1)], axis=1)
    rows = np.arange(values.shape[0])[:, None]
    starts = np.arange(bins)[None, :]
    ends = starts + widths[:, None]
    return cumulative[rows, ends] - cumulative[rows, starts]


def scan(time, flux, error, periods, duration, bins=PHASE_BINS, chunk=64):
    """Best chi-square reduction for one duration over a set of trial periods.

    For a trial period the data are folded and binned. The statistic is the
    reduction in chi-square from fitting a box of free depth over a flat
    baseline, which is the likelihood-ratio form of "is there a dip here".
    Every phase shift is evaluated at once, so no shift grid is scanned.

    The chunk is kept small on purpose: the binned arrays scale with
    `chunk * bins`, and a measured run at 256 peaked near 440 MB while the
    reference engine stayed under 140 MB.
    """
    weights = 1 / error ** 2
    weighted_flux = weights * flux
    reference = float(time.min())
    best = {"reduction": 0.0, "period": None, "duration": duration, "shift": 0, "width": 2}
    for start in range(0, len(periods), chunk):
        block = periods[start:start + chunk]
        rows = len(block)
        index = np.floor(((time[None, :] - reference) / block[:, None]) % 1.0 * bins)
        index = index.astype(np.int64) % bins
        flat = index + (np.arange(rows)[:, None] * bins)
        size = rows * bins
        counts = np.bincount(flat.ravel(), minlength=size).reshape(rows, bins)
        weight = np.bincount(flat.ravel(), weights=np.tile(weights, rows),
                             minlength=size).reshape(rows, bins)
        weighted = np.bincount(flat.ravel(), weights=np.tile(weighted_flux, rows),
                               minlength=size).reshape(rows, bins)
        # Bins with fewer than two cadences cannot support a measurement.
        supported = counts >= 2
        mean = np.divide(weighted, weight, out=np.zeros_like(weighted), where=weight > 0)
        weight = np.where(supported, weight, 0.0)
        # The constant term is fitted out, so a plain offset is not a signal.
        total = weight.sum(axis=1, keepdims=True)
        level = np.divide((mean * weight).sum(axis=1, keepdims=True), total,
                          out=np.zeros_like(total), where=total > 0)
        signal = (mean - level) * weight
        widths = np.rint(duration / block * bins).astype(np.int64)
        widths = np.clip(widths, 2, max(2, bins // 3))
        numerator = _window_sums(signal, widths, bins)
        denominator = _window_sums(weight, widths, bins)
        safe = denominator > 1e-12
        reduction = np.where(safe, numerator ** 2 / np.where(safe, denominator, 1.0), 0.0)
        row, shift = np.unravel_index(int(np.argmax(reduction)), reduction.shape)
        if reduction[row, shift] > best["reduction"]:
            best = {"reduction": float(reduction[row, shift]), "period": float(block[row]),
                    "duration": float(duration), "shift": int(shift), "width": int(widths[row])}
    return best


def search(time, flux, error, durations=DURATIONS_DAYS, bins=PHASE_BINS):
    """Coarse scan over durations, then a fine scan around the best period."""
    periods, grid, failure = period_grid(time, durations)
    if failure:
        return None, None, failure
    best = None
    for duration in durations:
        candidate = scan(time, flux, error, periods, duration, bins)
        if best is None or candidate["reduction"] > best["reduction"]:
            best = candidate
    if best is None or best["period"] is None:
        return None, grid, "no_candidate"
    # A coarse step can land up to half a step from the true period. A short
    # fine scan recovers the resolution the grid cap gave away.
    low = 1 / best["period"] - grid["step_per_day"]
    high = 1 / best["period"] + grid["step_per_day"]
    fine = 1 / np.linspace(low, high, 41)
    refined = scan(time, flux, error, fine, best["duration"], bins)
    if refined["reduction"] > best["reduction"]:
        best = refined
    return best, grid, None


def _fallback_fit(x, y, dy, duration, period, center):
    """Box depth with an analytic error, when the trapezoid fit will not converge."""
    core = np.abs(x) < duration / period / 2
    outside = np.abs(x) >= duration / period / 2
    if core.sum() < 3 or outside.sum() < 3:
        return None
    w_in, w_out = 1 / dy[core] ** 2, 1 / dy[outside] ** 2
    mean_in = float(np.sum(w_in * y[core]) / np.sum(w_in))
    mean_out = float(np.sum(w_out * y[outside]) / np.sum(w_out))
    error = float(np.sqrt(1 / np.sum(w_in) + 1 / np.sum(w_out)))
    return {"depth": mean_out - mean_in, "depth_error": error,
            "duration_days": float(duration), "duration_error_days": None,
            "ingress_days": None, "phase_center": float(center), "converged": False,
            "model": "folded box, analytic error (trapezoid fit did not converge)"}


def refine(time, flux, error, period, duration, shift, width, bins=PHASE_BINS):
    """Weighted least-squares trapezoid on the fold, with a covariance.

    A failure to converge is reported as a box estimate with an analytic error
    rather than as no result, so a low-significance trial still yields a
    statistic that a false-alarm measurement can use.
    """
    phase = ((time - time.min()) / period) % 1.0
    center = (shift + width / 2) / bins
    offset = ((phase - center + 0.5) % 1.0) - 0.5
    span = max(2.0 * duration / period, 1.5 * width / bins)
    window = np.abs(offset) < span
    if window.sum() < 12:
        return None, "degenerate_fit"
    x, y, dy = offset[window], flux[window], error[window]
    fallback = _fallback_fit(x, y, dy, duration, period, center)
    core = np.abs(x) < duration / period / 2
    if core.sum() < 3:
        return fallback, None if fallback else "degenerate_fit"
    level = float(np.median(y))
    depth_start = float(np.clip(level - np.median(y[core]), 1e-6, 0.5))

    def model(parameters):
        depth, half, ingress = parameters
        ingress = max(abs(ingress), 1e-6)
        half = max(abs(half), ingress / 2)
        distance = np.abs(x)
        profile = np.clip((half + ingress / 2 - distance) / ingress, 0.0, 1.0)
        profile[distance <= max(half - ingress / 2, 0)] = 1.0
        return level - depth * profile

    start = [depth_start, duration / period / 2, duration / period * INGRESS_FRACTION / 2]
    try:
        fit = least_squares(lambda p: (y - model(p)) / dy, start,
                            bounds=([1e-6, 1e-6, 1e-6], [1.0, 0.5, 0.2]),
                            loss="soft_l1", f_scale=3.0, max_nfev=300)
    except (ValueError, RuntimeError):
        return fallback, None if fallback else "degenerate_fit"
    if not fit.success or not np.all(np.isfinite(fit.x)):
        return fallback, None if fallback else "degenerate_fit"
    residuals = (y - model(fit.x)) / dy
    dof = max(1, len(y) - 3)
    inflation = max(1.0, float(np.dot(residuals, residuals) / dof))
    jacobian = fit.jac / dy[:, None]
    try:
        covariance = np.linalg.inv(jacobian.T @ jacobian) * inflation
    except np.linalg.LinAlgError:
        return fallback, None if fallback else "degenerate_fit"
    error_vector = np.sqrt(np.clip(np.diag(covariance), 0, None))
    depth, half, ingress = (float(value) for value in fit.x)
    if not np.isfinite(depth) or depth <= 0:
        return fallback, None if fallback else "degenerate_fit"
    return {"depth": depth, "depth_error": float(error_vector[0]),
            "duration_days": float(2 * half * period),
            "duration_error_days": float(2 * period * error_vector[1]),
            "ingress_days": float(2 * ingress * period),
            "phase_center": float(center), "converged": True,
            "model": "folded trapezoid, weighted least squares"}, None


def epoch_from_phase(period, center, reference):
    """Convert a folded phase center back to an absolute time."""
    return float(reference + center * period)


def events_covered(time, period, epoch, duration):
    """Count transits with at least three measured in-transit cadences."""
    phase = ((time - epoch + period / 2) % period) - period / 2
    inside = np.abs(phase) < duration / 2
    if not inside.any():
        return 0, 0
    orbits = np.rint((time[inside] - epoch) / period).astype(int)
    _, counts = np.unique(orbits, return_counts=True)
    return int(np.count_nonzero(counts >= 3)), int(inside.sum())


def detect(raw, window_days=0.75, durations=DURATIONS_DAYS):
    """Full independent detection pass with explicit failure states."""
    prepared, failure = prepare(raw, window_days)
    if failure:
        return {"detector": DETECTOR_VERSION, "status": failure, "signal": None}
    time, flux, error = prepared["time"], prepared["flux"], prepared["error"]
    best, grid, failure = search(time, flux, error, durations)
    if failure:
        return {"detector": DETECTOR_VERSION, "status": failure, "signal": None,
                "cadences": int(len(time))}
    fit, failure = refine(time, flux, error, best["period"], best["duration"],
                          best["shift"], best["width"])
    if failure:
        return {"detector": DETECTOR_VERSION, "status": failure, "signal": None,
                "grid": grid,
                "candidate": {"period_days": best["period"], "reduction": best["reduction"]}}
    epoch = epoch_from_phase(best["period"], fit["phase_center"], float(time.min()))
    covered, in_transit = events_covered(time, best["period"], epoch, fit["duration_days"])
    reduction = best["reduction"]
    return {"detector": DETECTOR_VERSION, "status": "ok",
            "signal": {"period_days": best["period"], "epoch_btjd": epoch,
                       "duration_days": fit["duration_days"], "depth": fit["depth"],
                       "depth_error": fit["depth_error"],
                       "duration_error_days": fit["duration_error_days"],
                       "ingress_days": fit["ingress_days"]},
            "statistic": {"name": "folded chi-square reduction", "value": reduction,
                          "gaussian_equivalent": float(np.sqrt(max(reduction, 0.0)))},
            "coverage": {"cadences": int(len(time)), "in_transit_cadences": in_transit,
                         "covered_events": covered},
            "grid": grid, "fit": fit, "candidate": {"reduction": reduction, "shift": best["shift"]},
            "window_days": window_days}
