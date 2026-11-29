"""Measure individual transit centers around a supplied linear ephemeris."""

import math
import re

import numpy as np
from scipy.optimize import least_squares
from scipy.stats import chi2

VARIANT = "transit-timing"
MIN_EVENTS = 5
MIN_SCORE = 6.0
ERROR_FLOOR_DAYS = 0.0015
CSV_HEADER = "orbit,oc_minutes,error_minutes,center_btjd,predicted_btjd,sector,depth_ppm,score"
OUTCOMES = ("timing_insufficient", "timing_consistent", "timing_variation")


def planet_key(name):
    return re.sub(r"[^a-z0-9]", "", name.casefold())


def catalog_matches(seed, records):
    compatible = [record for record in records if abs(record["period"] / seed["period_days"] - 1) <= 0.015]
    exact = [record for record in compatible if planet_key(record["label"]) == planet_key(seed["planet"])]
    if exact:
        return exact
    system = re.fullmatch(r"TOI[ -]?(\d+) [b-z]", seed["planet"], re.IGNORECASE)
    if system:
        aliases = [record for record in compatible if re.fullmatch(r"TOI[ -]?" + system[1] + r"\.\d+", record["label"], re.IGNORECASE)]
        if len(aliases) == 1:
            return [{**aliases[0], "association": "unique period-compatible TOI alias"}]
    return []


def validate_seed(seed):
    fields = ("period_days", "epoch_btjd", "duration_days", "window_days")
    if not isinstance(seed, dict) or set(seed) != {*fields, "planet", "source"}:
        raise ValueError("Transit timing requires a planet and a sourced seed ephemeris")
    if not all(type(seed[key]) in (float, int) and math.isfinite(seed[key]) for key in fields):
        raise ValueError("Seed ephemeris values must be finite numbers")
    period, epoch, duration, window = (seed[key] for key in fields)
    if not (0.3 <= period <= 365 and 0 < epoch < 20000 and 0.025 <= duration <= 0.45
            and 0.01 <= window <= 2 and window + duration < period / 2):
        raise ValueError("Seed ephemeris must define bounded, disjoint timing windows")
    if not all(type(seed[key]) is str and 1 <= len(seed[key].strip()) <= 300 for key in ("planet", "source")):
        raise ValueError("Supply the planet designation and a reference for its seed ephemeris")
    return seed


def validate_events(report):
    measurement = report["diagnostics"].get("timing")
    if not isinstance(measurement, dict) or measurement.get("status") != report["classification"]:
        raise ValueError("Timing measurement must match the reported disposition")
    events = measurement.get("events")
    if not isinstance(events, list) or len(events) > 1600:
        raise ValueError("Supply the individual timing measurements")
    seen = set()
    accepted = 0
    for event in events:
        if not isinstance(event, dict) or type(event.get("orbit")) is not int or event["orbit"] in seen:
            raise ValueError("Timing measurements require unique integer orbit indices")
        seen.add(event["orbit"])
        if event.get("status") == "measured":
            center, error = event.get("center_btjd"), event.get("error_days")
            if type(center) not in (float, int) or type(error) not in (float, int) or not (0 < center < 20000 and 0 < error <= 2):
                raise ValueError("Timing measurements require finite centers and uncertainties")
            accepted += 1
    if measurement.get("accepted") != accepted or (report["classification"] == "timing_insufficient") != (accepted < MIN_EVENTS):
        raise ValueError("Timing disposition disagrees with the number of measured events")


def template(x, shift, length, ingress):
    return np.clip((length / 2 - np.abs(x - shift)) / (length * ingress), 0, 1)


def coverage(x, shift, length, ingress, cadence):
    half, ramp = length / 2, length * ingress
    edges = shift + np.array([-length, -half, ramp - half, half - ramp, half, length])
    spans = np.diff(edges)
    counts = np.diff(np.searchsorted(x, edges))
    needed = np.maximum(2, np.ceil(0.60 * spans / cadence))
    # A V-shaped transit has no flat bottom.
    return bool(np.all((counts >= needed) | (spans < cadence)))


def fit_event(x, y, error, duration, window, cadence):
    coarse = np.linspace(-window, window, int(np.clip(np.ceil(4 * window / cadence) + 1, 21, 501)))
    baseline = np.column_stack((np.ones(len(x)), x / duration))
    weighted = baseline / error[:, None]
    target = y / error
    best = None
    for shift in coarse:
        if not coverage(x, shift, duration, 0.32, cadence):
            continue
        shape = template(x, shift, duration, 0.32)
        model = np.column_stack((weighted, -shape / error))
        coefficients = np.linalg.lstsq(model, target, rcond=None)[0]
        residual = model @ coefficients - target
        absolute = np.abs(residual)
        loss = np.sum(np.where(absolute <= 4, residual**2, 8 * absolute - 16))
        if coefficients[2] > 0 and (best is None or loss < best[0]):
            best = float(loss), coefficients, shift
    if best is None:
        return None, "no_covered_dip"

    def residual(values):
        offset, slope, depth, shift, length, ingress = values
        return (baseline @ [offset, slope] - depth * template(x, shift, length, ingress) - y) / error

    _, (offset, slope, depth), shift = best
    lower = [0.8, -0.1, 0, -window, duration * 0.6, 0.08]
    upper = [1.2, 0.1, 0.5, window, duration * 1.5, 0.5]
    start = np.clip([offset, slope, depth, shift, duration, 0.32], lower, upper)
    fit = least_squares(residual, start, bounds=(lower, upper), loss="soft_l1", f_scale=2, max_nfev=130)
    _, _, depth, shift, length, ingress = fit.x
    if (not fit.success or abs(shift) > window - cadence or
            not coverage(x, shift, length, ingress, cadence)):
        return None, "edge_or_coverage"
    if np.linalg.matrix_rank(fit.jac) < len(fit.x):
        return None, "unresolved_shape"
    norm = residual(fit.x)
    rms = np.sqrt(np.dot(norm, norm) / (len(x) - len(fit.x)))
    blocks = ((x - x[0]) / (length / 6)).astype(int)
    counts = np.bincount(blocks)
    active = counts >= 3
    binned = np.bincount(blocks, norm)[active] / np.sqrt(counts[active])
    red_noise = np.std(binned, ddof=1) if len(binned) > 3 else rms
    scale = max(1, rms, red_noise)
    covariance = np.linalg.pinv(fit.jac.T @ fit.jac)
    errors = np.sqrt(np.maximum(0, np.diag(covariance))) * scale
    if not (errors[2] > 0 and errors[3] > 0 and depth / errors[2] >= MIN_SCORE):
        return None, "low_score"
    return {"shift_days": float(shift), "error_days": float(max(errors[3], ERROR_FLOOR_DAYS)),
            "depth": float(depth), "depth_error": float(errors[2]), "duration_days": float(length),
            "score": float(depth / errors[2]), "noise_scale": float(scale)}, None


def summarize(events, seed):
    accepted = [row for row in events if row["status"] == "measured"]
    rows = []
    stats = {"status": "timing_insufficient", "events": events, "accepted": len(accepted)}
    signal = {**{key: seed[key] for key in ("period_days", "epoch_btjd", "duration_days")}, "depth": 0.0, "snr": 0.0}
    if accepted:
        for field, key in (("depth", "depth"), ("duration_days", "duration_days"), ("snr", "score")):
            signal[field] = float(np.median([row[key] for row in accepted]))
    if len(accepted) < 3:
        return signal, stats, rows
    orbits = np.array([row["orbit"] for row in accepted])
    epoch = int(np.rint(np.median(orbits)))
    design = np.column_stack((np.ones(len(orbits)), orbits - epoch))
    error = np.array([row["error_days"] for row in accepted])
    deviations = np.array([row["shift_days"] for row in accepted])
    weighted = design / error[:, None]
    correction = np.linalg.lstsq(weighted, deviations / error, rcond=None)[0]
    residuals = deviations - design @ correction
    dof = len(orbits) - 2
    chisq = float(np.sum((residuals / error)**2))
    outlying = int(np.count_nonzero(np.abs(residuals) > 3 * error))
    p_value = float(chi2.sf(chisq, dof))
    signal.update(period_days=float(seed["period_days"] + correction[1]),
                  epoch_btjd=float(seed["epoch_btjd"] + epoch * seed["period_days"] + correction[0]))
    status = "timing_insufficient"
    if len(orbits) >= MIN_EVENTS:
        status = "timing_variation" if p_value < 0.01 and outlying >= 3 else "timing_consistent"
    stats.update(status=status, reference_orbit=epoch, dof=dof, chi_square=chisq, nominal_p=p_value,
                 departures_above_three_sigma=outlying, residual_rms_minutes=float(1440 * np.sqrt(np.mean(residuals**2))))
    for event, residual in zip(accepted, residuals):
        event["linear_btjd"] = signal["epoch_btjd"] + (event["orbit"] - epoch) * signal["period_days"]
        event["oc_minutes"] = float(1440 * residual)
        rows.append((event["orbit"], event["oc_minutes"], 1440 * event["error_days"], event["center_btjd"],
                     event["linear_btjd"], event["sector"], 1e6 * event["depth"], event["score"]))
    return signal, stats, rows


def analyze(time, flux, error, sectors, seed):
    seed = validate_seed(seed)
    period, epoch, duration, window = (seed[key] for key in ("period_days", "epoch_btjd", "duration_days", "window_days"))
    padding = min(window + duration * 1.5, period * 0.49)
    groups = []
    for sector in np.unique(sectors):
        selected = sectors == sector
        t = time[selected]
        groups.append((int(sector), t, flux[selected], error[selected], np.median(np.diff(t))))
    starts = math.ceil((time[0] - padding - epoch) / period)
    stops = math.floor((time[-1] + padding - epoch) / period)
    events = []
    for orbit in range(starts, stops + 1):
        predicted = epoch + orbit * period
        covered = [(sector, t, f, e, cadence) for sector, t, f, e, cadence in groups
                   if t[0] <= predicted + window and t[-1] >= predicted - window]
        if not covered:
            continue
        sector, t, f, e, cadence = min(covered, key=lambda row: max(row[1][0] - predicted, predicted - row[1][-1]))
        lo, hi = np.searchsorted(t, [predicted - padding, predicted + padding])
        event = {"orbit": orbit, "seed_btjd": predicted, "sector": sector}
        measured, reason = (fit_event(t[lo:hi] - predicted, f[lo:hi], e[lo:hi], duration, window, cadence)
                            if hi - lo >= 15 else (None, "insufficient_cadences"))
        if measured:
            event.update(measured, center_btjd=predicted + measured["shift_days"], status="measured")
        else:
            event["status"] = reason
        events.append(event)
    return summarize(events, seed)


def event_centers(report):
    return {event["orbit"]: event["center_btjd"] for event in report["diagnostics"]["timing"]["events"]
            if event["status"] == "measured"}


def agree(left, right):
    a, b = event_centers(left), event_centers(right)
    common = a.keys() & b.keys()
    minimum = max(MIN_EVENTS, math.ceil(0.75 * max(len(a), len(b))))
    return sum(abs(a[key] - b[key]) <= 2 * ERROR_FLOOR_DAYS for key in common) >= minimum
