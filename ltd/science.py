"""Reproducible periodic transit triage on public TESS SPOC photometry."""

import hashlib
import io
import json
import platform
from importlib.metadata import version
from pathlib import Path

import numpy as np
from astropy.coordinates import SkyCoord
from astropy.io import fits
from astropy.timeseries import BoxLeastSquares
from scipy.ndimage import median_filter
from scipy.optimize import least_squares

from . import __version__, archive, searchspace, single_transit, timing

BTJD = 2457000
DURATIONS = np.array([0.045, 0.075, 0.125, 0.185])
MIN_SNR = 8
MIN_EVENTS = 3
SEED = 19351
# Bumped whenever the scientific behaviour changes, so a stored verdict can be
# read against the engine that produced it. Archived reports keep their own.
ENGINE_VERSION = "ltd-engine-2026-11-a"
SOURCE = {name: Path(__file__).with_name(name).read_bytes().replace(b"\r\n", b"\n")
          for name in ("science.py", "archive.py", "pixels.py", "programs.py", "single_transit.py", "timing.py")}


def read_product(payload, tic, sector, pipeline="SPOC"):
    with fits.open(io.BytesIO(payload), memmap=False) as hdus:
        header, table = hdus[0].header, hdus[1]
        if int(header["TICID"]) != tic or int(header["SECTOR"]) != sector:
            raise ValueError("FITS does not belong to the task")
        fractional_reference = table.header.get("BJDREFF", 0 if pipeline == "QLP" else None)
        if int(table.header["BJDREFI"]) != BTJD or fractional_reference is None or float(fractional_reference) != 0:
            raise ValueError("Unexpected FITS time reference")
        if table.header.get("TIMESYS", "").strip().upper() != "TDB":
            raise ValueError("Expected TDB timestamps")
        metadata = {key.lower(): number(header.get(key)) for key in ("RA_OBJ", "DEC_OBJ", "TESSMAG", "TEFF", "RADIUS", "LOGG")}
        metadata["crowdsap"] = number(table.header.get("CROWDSAP"))
        flux = "KSPSAP_FLUX" if pipeline == "QLP" else "PDCSAP_FLUX"
        raw = np.column_stack([table.data[name] for name in ("TIME", flux, flux + "_ERR", "QUALITY", "SAP_FLUX")])
    return raw, metadata


def number(value):
    try:
        result = float(value)
    except (ValueError, TypeError):
        return None
    return result if np.isfinite(result) else None


def preprocess(raw, width, detrender="median"):
    good = np.isfinite(raw).all(axis=1) & (raw[:, 3] == 0) & (raw[:, 2] > 0)
    time, flux, error = raw[good, :3].T
    if len(time) < 200:
        raise ValueError("Too few good photometric cadences")
    gaps = np.flatnonzero(np.diff(time) > 0.25) + 1
    parts = []
    for t, y, dy in zip(*(np.split(v, gaps) for v in (time, flux, error))):
        if len(t) < 30:
            continue
        cadence = np.median(np.diff(t))
        if cadence <= 0:
            raise ValueError("FITS times are not strictly increasing")
        window = min((len(t) - 1) | 1, max(5, round(width / cadence) | 1))
        if detrender == "savgol":
            from scipy.signal import savgol_filter
            trend = savgol_filter(y, window, 2, mode="nearest")
        else:
            trend = median_filter(y, size=window, mode="nearest")
        valid = trend > 0
        normalized = y[valid] / trend[valid]
        noise = np.median(np.abs(normalized - np.median(normalized))) * 1.4826
        keep = normalized < 1 + 7 * max(noise, 1e-5)
        parts.append(np.column_stack((t[valid][keep], normalized[keep], dy[valid][keep] / trend[valid][keep])))
    if not parts or sum(map(len, parts)) < 200:
        raise ValueError("Insufficient usable coverage after detrending")
    return np.concatenate(parts)


def phase(time, period, epoch):
    return (time - epoch + period / 2) % period - period / 2


def ephemerides(catalogs, name):
    fields = {
        "confirmed": ("pl_name", "pl_orbper", "pl_tranmid", "pl_trandur"),
        "toi": ("toi", "pl_orbper", "pl_tranmid", "pl_trandurh"),
        "eb": ("tess_id", "period", "bjd0", ""),
        "exofop": ("CTOI", "Period (days)", "Transit Epoch (BJD)", "Duration (hrs)"),
    }
    label, p, e, d = fields[name]
    for row in catalogs[name].get("rows", []):
        if name == "confirmed" and str(row.get("tran_flag")) != "1":
            continue
        period, epoch, duration = (number(row.get(key)) for key in (p, e, d))
        if not period or period <= 0:
            continue
        if epoch is not None and epoch > 2400000:
            epoch -= BTJD
        period_error = (abs(number(row.get("period_uncert")) or 0) if name == "eb" else
                        max(abs(number(row.get(key)) or 0) for key in ("pl_orbpererr1", "pl_orbpererr2")))
        epoch_error = (abs(number(row.get("bjd0_uncert")) or 0) if name == "eb" else
                       max(abs(number(row.get(key)) or 0) for key in ("pl_tranmiderr1", "pl_tranmiderr2")))
        yield dict(catalog=name, label=row[label], period=period, epoch=epoch, duration=duration / 24 if duration else None,
                   period_error_days=period_error, epoch_error_days=epoch_error,
                   time_reference=row.get("pl_tranmid_systemref") if name == "confirmed" else "BJD",
                   disposition=row.get("tfopwg_disp") or row.get("TFOPWG Disposition") or row.get("User Disposition"))


def catalog_associations(signal, source, baseline_days):
    matches, hints = [], []
    for name in ("confirmed", "toi", "eb", "exofop"):
        for record in ephemerides(source, name):
            ratio = signal["period_days"] / record["period"]
            harmonic = min((1 / 3, 0.5, 1, 2, 3), key=lambda value: abs(ratio / value - 1))
            discrepancy = abs(ratio / harmonic - 1)
            if discrepancy >= 0.015:
                continue
            epoch = record["epoch"]
            cycle = min(record["period"], signal["period_days"])
            phase_offset = abs(phase(signal["epoch_btjd"], cycle, epoch)) if epoch is not None else None
            tolerance = min(cycle / 8, max(signal["duration_days"], record["duration"] or 0) / 2)
            drift = discrepancy * baseline_days
            compatible_clock = "BJD" in (record["time_reference"] or "").upper()
            association = {**record, "phase_offset_days": phase_offset, "period_ratio": ratio, "harmonic": harmonic,
                           "phase_tolerance_days": tolerance, "baseline_drift_days": drift}
            if compatible_clock and phase_offset is not None and phase_offset + drift <= tolerance:
                matches.append(association)
            else:
                hints.append(association)
    return matches, hints


def event_associations(signal, catalogs):
    epoch = signal["epoch_btjd"]
    matches = []
    for name in ("confirmed", "toi", "eb", "exofop"):
        for record in ephemerides(catalogs, name):
            if record["epoch"] is None or "BJD" not in (record["time_reference"] or "").upper():
                continue
            cycles = round((epoch - record["epoch"]) / record["period"])
            offset = abs(epoch - (record["epoch"] + cycles * record["period"]))
            clock_error = record["epoch_error_days"] + abs(cycles) * record["period_error_days"]
            tolerance = min(record["period"] / 8, max(signal["duration_days"], record["duration"] or 0) / 2)
            if offset + clock_error <= tolerance and (abs(cycles) <= 2 or record["period_error_days"] > 0):
                matches.append({**record, "transit_offset_days": offset, "cycles_from_catalog_epoch": cycles,
                                "propagated_catalog_error_days": clock_error})
    return matches


def legacy_grid(t):
    """The fixed 0.5-14 day grid, kept exactly as it was for replay.

    A report written before `searchspace` existed records no policy, and its
    published series must still regenerate byte for byte. That is why this
    function is frozen rather than routed through the new policy.
    """
    maximum = min(searchspace.LEGACY_MAXIMUM_DAYS, np.ptp(t) / 2.3)
    if maximum <= 0.5:
        raise ValueError("Insufficient baseline to search periodic transits")
    frequency_span = 1 / 0.5 - 1 / maximum
    # Cap the grid for widely separated sectors. Record the realized resolution.
    spacing = max(DURATIONS[0] / np.ptp(t) ** 2 * 2, frequency_span / searchspace.LEGACY_TRIAL_BUDGET)
    return 1 / np.linspace(1 / 0.5, 1 / maximum, int(np.ceil(frequency_span / spacing)) + 1)


def _periodogram(t, y, dy, policy=searchspace.LEGACY_POLICY,
                 trial_budget=searchspace.LEGACY_TRIAL_BUDGET):
    """BLS power spectrum plus a description of the interval actually searched."""
    model = BoxLeastSquares(t, y, dy)
    if policy == searchspace.LEGACY_POLICY:
        periods = legacy_grid(t)
        description = searchspace.describe(t, DURATIONS, policy=searchspace.LEGACY_POLICY)
        description.update(searched_days=[float(periods.min()), float(periods.max())],
                           trials=int(len(periods)),
                           maximum_by_events_days=float(np.ptp(t) / MIN_EVENTS),
                           events_at_maximum=float(np.ptp(t) / periods.max()))
    else:
        periods, description = searchspace.grid(t, DURATIONS, trial_budget=trial_budget, policy=policy)
        if periods is None or len(periods) < 2:
            raise ValueError("Insufficient baseline to search periodic transits")
    return model, model.power(periods, DURATIONS, objective="snr", oversample=5), description


def periodogram(t, y, dy):
    """Backwards-compatible two-value form used by the methodology benchmark."""
    model, spectrum, _ = _periodogram(t, y, dy)
    return model, spectrum


def period_boundary(spectrum, period, duration, tolerance=0.005):
    """Where the selected period sits inside the searched range.

    A peak at an edge is not a measurement of the period: the true value may lie
    outside the range that was searched. This is recorded, not corrected, so a
    reader can see when a boundary result should be treated as a lower or upper
    limit rather than a detection.
    """
    return searchspace.period_position(spectrum, period, duration, tolerance=tolerance,
                                       duration_ceiling=float(np.max(DURATIONS)))


def significance(t, y, dy, spectrum, signal, draws):
    if not draws:
        return None
    rng = np.random.default_rng(SEED)
    window = np.ceil(0.5 / np.median(np.diff(t))).astype(int)
    # Shuffle half-day blocks inside contiguous visits.
    segments = np.split(np.arange(len(t)), np.flatnonzero(np.diff(t) > 0.25) + 1)
    residual = y - 1
    residual = residual + signal["depth"] * (np.abs(phase(t, signal["period_days"], signal["epoch_btjd"])) < signal["duration_days"] / 2)
    maxima = []
    for _ in range(draws):
        sampled = np.empty_like(residual)
        for segment in segments:
            chunks = np.split(segment, np.arange(window, len(segment), window))
            order = rng.permutation(len(chunks))
            sampled[segment] = residual[np.concatenate([chunks[index] for index in order])]
        null = BoxLeastSquares(t, 1 + sampled, dy).power(spectrum.period, DURATIONS, objective="snr", oversample=5)
        maxima.append(float(np.nanmax(null.power)))
    exceed = sum(value >= signal["snr"] for value in maxima)
    return {"method": "half-day block permutation within visits", "draws": draws, "seed": SEED,
            "exceedances": exceed, "max_snr": maxima, "empirical_p": (1 + exceed) / (1 + draws)}


def band_depth(y, subset, reference):
    if min(np.count_nonzero(subset), np.count_nonzero(reference)) < 3:
        return None
    depth = np.median(y[reference]) - np.median(y[subset])
    error = 1.4826 * np.median(np.abs(y[reference] - np.median(y[reference]))) / np.sqrt(np.count_nonzero(subset))
    return {"depth": float(depth), "robust_white_error": float(error), "cadences": int(subset.sum())}


def fit_trapezoid(t, y, dy, signal):
    period, epoch = signal["period_days"], signal["epoch_btjd"]
    delta = t - epoch if period is None else phase(t, period, epoch)
    d = signal["duration_days"]
    near = np.abs(delta) <= d * 2
    x, z, error = delta[near], y[near], dy[near]
    if len(x) < 15:
        return None

    def residual(values):
        baseline, depth, delay, duration, ingress = values
        shape = np.clip((duration / 2 - np.abs(x - delay)) / (duration * ingress), 0, 1)
        return (baseline - depth * shape - z) / error

    fit = least_squares(residual, [1, min(0.99, signal["depth"]), 0, d, 0.2],
                        bounds=([0.8, 0, -d / 2, d / 2, 0.04], [1.2, 1, d / 2, d * 2, 0.5]), loss="soft_l1")
    _, depth, delay, duration, ingress = fit.x
    return {"model": "local trapezoid" if period is None else "phase-folded trapezoid", "converged": bool(fit.success),
            "epoch_btjd": float(signal["epoch_btjd"] + delay), "depth": float(depth),
            "duration_days": float(duration), "ingress_fraction": float(ingress)}


def timing_uncertainty(t, y, dy, signal, model):
    if not model or not model["converged"] or model["depth"] <= 0:
        return None
    p, e = signal["period_days"], model["epoch_btjd"]
    duration, ingress, depth = (model[key] for key in ("duration_days", "ingress_fraction", "depth"))
    events = np.rint((t - e) / p).astype(int)
    centers, errors = [], []
    for orbit in np.unique(events):
        separation = t - (e + orbit * p)
        use = (events == orbit) & (np.abs(separation) < min(2.5 * duration, .4 * p))
        if np.count_nonzero(use & (np.abs(separation) < duration / 2)) < 4 or use.sum() < 15:
            continue
        x, z, noise = separation[use], y[use], dy[use]
        if x.min() > -duration or x.max() < duration:
            continue

        def residual(values):
            baseline, shift, length = values
            shape = np.clip((length / 2 - np.abs(x - shift)) / (length * ingress), 0, 1)
            return (baseline - depth * shape - z) / noise

        bounds = ([0.8, -duration * .45, duration * .55], [1.2, duration * .45, duration * 1.55])
        fit = least_squares(residual, [1, 0, duration], bounds=bounds, loss="linear")
        if not fit.success or np.linalg.matrix_rank(fit.jac) < 3 or np.any(fit.active_mask):
            continue
        normal = fit.jac.T @ fit.jac
        scale = max(1.0, float(np.dot(fit.fun, fit.fun) / (len(x) - 3)))
        covariance = np.linalg.inv(normal) * scale
        estimates = np.sqrt(np.diag(covariance))
        if np.isfinite(estimates).all() and np.all(estimates > 0):
            centers.append((orbit, fit.x[1], fit.x[2]))
            errors.append((estimates[1], estimates[2]))
    if len(centers) < 3:
        return None
    values, errors = np.array(centers), np.array(errors)
    reference_orbit = int(round(np.median(values[:, 0])))
    design = np.column_stack((np.ones(len(values)), values[:, 0] - reference_orbit))
    weighted = design / errors[:, :1]
    estimate = np.linalg.lstsq(weighted, values[:, 1] / errors[:, 0], rcond=None)[0]
    residuals = (values[:, 1] - design @ estimate) / errors[:, 0]
    inflation = max(1.0, float(np.dot(residuals, residuals) / (len(values) - 2)))
    uncertainty = np.sqrt(np.diag(np.linalg.inv(weighted.T @ weighted)) * inflation)
    return {"method": "fixed-depth per-event trapezoids and scatter-inflated linear ephemeris",
            "events": len(centers), "epoch_btjd": float(e + reference_orbit * p + estimate[0]),
            "period_days": float(p + estimate[1]), "epoch_error_days": float(uncertainty[0]),
            "period_error_days": float(uncertainty[1]), "duration_error_days": float(np.std(values[:, 2], ddof=1)),
            "conditional_on_selected_peak": True}


def neighborhood(rows, ra, dec):
    if not rows:
        return {"status": "unavailable_or_empty", "neighbors": []}
    r = [row for row in rows if all(number(row.get(k)) is not None for k in ("ra", "dec", "phot_g_mean_mag"))]
    if not r:
        return {"status": "unavailable_or_empty", "neighbors": []}
    targets = SkyCoord([float(row["ra"]) for row in r], [float(row["dec"]) for row in r], unit="deg")
    separation = SkyCoord(ra, dec, unit="deg").separation(targets).arcsecond
    primary = int(np.argmin(separation))
    host_mag = float(r[primary]["phot_g_mean_mag"]) if separation[primary] <= 3 else None
    neighbors = [{"source_id": row["source_id"], "arcsec": float(sep),
                  "delta_g": float(row["phot_g_mean_mag"]) - host_mag if host_mag is not None else None}
                 for index, (row, sep) in enumerate(zip(r, separation)) if index != primary or host_mag is None]
    return {"status": "cone_search", "host_match_within_3_arcsec": host_mag is not None,
            "possibly_truncated": len(rows) >= 151, "neighbors": sorted(neighbors, key=lambda row: row["arcsec"])[:40]}


def out_of_transit(delta, duration, period):
    """An out-of-transit band beside a phase center, disjoint from that eclipse."""
    return (np.abs(delta) > duration) & (np.abs(delta) < min(4 * duration, 0.35 * period))


def secondary_window(period, window):
    """A detrending window long enough that the filter cannot shape the transit.

    A median filter comparable to the orbital period absorbs part of a transit
    and leaves a broad feature half an orbit away, which the secondary screen
    then reports as an eclipse. That only happens once the window reaches half
    the orbit, and two periods of separation removes it. Longer periods keep the
    search window, which is already well below their orbit.
    """
    return 2 * period if window >= period / 2 else window


def secondary_at_half_period(raws, signal, window):
    """Re-measure the phase-0.5 depth on photometry the filter cannot distort.

    Returns None when the search window already sits well below the orbit, so
    the caller keeps the value the diagnostics already computed.
    """
    forced = secondary_window(signal["period_days"], window)
    if forced <= window:
        return None
    merged = np.concatenate([preprocess(raw, forced) for raw in raws])
    merged = merged[np.argsort(merged[:, 0])]
    merged = merged[np.r_[True, np.diff(merged[:, 0]) > 1e-8]]
    period, duration = signal["period_days"], signal["duration_days"]
    delta = phase(merged[:, 0], period, signal["epoch_btjd"] + period / 2)
    return band_depth(merged[:, 1], np.abs(delta) < duration / 2, out_of_transit(delta, duration, period))


def diagnostics(t, y, dy, s, sector):
    p, e, d = s["period_days"], s["epoch_btjd"], s["duration_days"]
    delta = phase(t, p, e)
    events = np.rint((t - e) / p).astype(int)
    inside = np.abs(delta) < d / 2
    reference = out_of_transit(delta, d, p)
    depths = [band_depth(y, inside & (events % 2 == parity), reference) for parity in (0, 1)]
    # The secondary must be compared with the sky beside it, not beside the primary.
    # A primary-side reference turns an ordinary phase curve into a fake eclipse.
    secondary_delta = phase(t, p, e + p / 2)
    secondary = band_depth(y, np.abs(secondary_delta) < d / 2, out_of_transit(secondary_delta, d, p))
    sectors = {str(int(k)): band_depth(y, inside & (sector == k), reference & (sector == k)) for k in np.unique(sector)}
    orbits, counts = np.unique(events[inside], return_counts=True)
    covered_centers = e + p * orbits[counts >= 3]
    out = y[~inside]
    stellar_mad = 1.4826 * np.median(np.abs(out - np.median(out)))
    odd, even = depths
    odd_even_sigma = None
    if odd and even:
        error = np.hypot(odd["robust_white_error"], even["robust_white_error"])
        odd_even_sigma = float(abs(odd["depth"] - even["depth"]) / error) if error > 0 else None
    return {"odd": odd, "even": even, "odd_even_sigma": odd_even_sigma, "secondary_at_phase_half": secondary,
            "sector_depths": sectors, "events": len(covered_centers),
            "covered_transit_centers_btjd": covered_centers.tolist(), "out_of_transit_mad": float(stellar_mad),
            "trapezoid": fit_trapezoid(t, y, dy, s), "centroid": "not_run", "difference_image": "not_run",
            "astrophysical_false_positive_probability": "not_estimated"}


def distribution(t, y, dy, labels, draws, policy=searchspace.LEGACY_POLICY,
                 trial_budget=searchspace.LEGACY_TRIAL_BUDGET):
    model, spectrum, search = _periodogram(t, y, dy, policy, trial_budget)
    k = int(np.nanargmax(spectrum.power))
    s = {"period_days": float(spectrum.period[k]), "epoch_btjd": float(spectrum.transit_time[k]),
         "duration_days": float(spectrum.duration[k]), "depth": float(spectrum.depth[k]),
         "depth_white_error": float(spectrum.depth_err[k]), "snr": float(spectrum.depth_snr[k])}
    stats = diagnostics(t, y, dy, s, labels)
    stats["period_boundary"] = period_boundary(spectrum, s["period_days"], s["duration_days"])
    # What the search covered, where the peak sits, and the alternatives that a
    # single statistic cannot separate from it. Recorded, never acted on here.
    stats["search"] = searchspace.search_coverage(search, s, spectrum)
    stats["harmonic_ambiguity"] = searchspace.harmonic_ambiguity(spectrum, s["period_days"])
    stats["instrumental_period"] = searchspace.instrumental_period(s["period_days"])
    stats["red_noise"] = searchspace.red_noise(t, y)
    astro_stats = model.compute_stats(s["period_days"], s["duration_days"], s["epoch_btjd"])
    s["frequency_step_per_day"] = float(abs(1 / spectrum.period[0] - 1 / spectrum.period[1]))
    s["epoch_grid_step_days"] = s["duration_days"] / 5
    stats["timing_fit"] = (timing_uncertainty(t, y, dy, s, stats["trapezoid"])
                           if s["snr"] >= MIN_SNR and stats["events"] >= MIN_EVENTS else None)
    stats["harmonic_delta_log_likelihood"] = number(astro_stats["harmonic_delta_log_likelihood"])
    stats["null"] = significance(t, y, dy, spectrum, s, draws) if s["snr"] >= MIN_SNR and stats["events"] >= MIN_EVENTS else None
    return s, stats, np.column_stack((spectrum.period, spectrum.power))


def injection(t, y, dy, signal, periods):
    # A single fixed injection is a diagnostic, not a completeness estimate.
    period, epoch, duration, depth = 3.123, float(t.min() + 0.7), 0.125, 0.0015
    residual = y.copy()
    if signal["depth"] > 0:
        residual += signal["depth"] * (np.abs(phase(t, signal["period_days"], signal["epoch_btjd"])) < signal["duration_days"] / 2)
    injected = residual - depth * (np.abs(phase(t, period, epoch)) < duration / 2)
    spectrum = BoxLeastSquares(t, injected, dy).power(periods, DURATIONS, objective="snr", oversample=5)
    best = int(np.nanargmax(spectrum.power))
    recovered = float(spectrum.period[best])
    return {"stage": "post_detrending", "injected_period_days": period, "injected_depth": depth,
            "injected_epoch_btjd": epoch, "injected_duration_days": duration, "peak_period_days": recovered,
            "recovered": bool(abs(recovered / period - 1) < 0.015 and
                              abs(phase(spectrum.transit_time[best], period, epoch)) < duration / 2)}


CATALOGUE_UNAVAILABLE = "catalogue_unavailable"


def classify(signal, stats, hits, *, min_snr=MIN_SNR, min_events=MIN_EVENTS, coverage=None):
    if signal["snr"] < min_snr or stats["events"] < min_events:
        return "no_significant_signal"
    catalogued_false_positive = any(h["catalog"] == "eb" or h["disposition"] in ("FP", "FA") for h in hits)
    if catalogued_false_positive and any(h["catalog"] == "confirmed" for h in hits):
        return "false_positive_review"
    if catalogued_false_positive:
        return "catalogued_false_positive"
    if hits:
        return "previously_known_signal"
    if signal.get("period_days") is None and "isolated" in stats:
        return "transit_like_signal" if stats["isolated"] else "false_positive_review"
    secondary = stats["secondary_at_phase_half"]
    secondary_significant = secondary and secondary["robust_white_error"] > 0 and secondary["depth"] > 6 * secondary["robust_white_error"]
    if (stats["odd_even_sigma"] or 0) > 6 or secondary_significant or (stats["harmonic_delta_log_likelihood"] or 0) > 0:
        return "false_positive_review"
    # No match is only evidence of novelty if the catalogues answered. A failed
    # query must not be reported as an unexplained signal.
    if coverage is not None and not coverage.get("novelty_available", True):
        return CATALOGUE_UNAVAILABLE
    return "transit_like_signal"


def analyze(task, cache, mode="discovery", draws=0, use_tls=False, pixel_vetting=False, catalog_snapshot=None,
            search_policy=None, trial_budget=searchspace.LEGACY_TRIAL_BUDGET):
    tic, program = task["tic"], task["program"]
    products, curves, metadata, raws = [], [], None, []
    single = program == single_transit.VARIANT
    timed = program == timing.VARIANT
    width = (2.25 if single or timed else 0.9) if mode == "replay" else (1.5 if single or timed else 0.65)
    for observation in task["observations"]:
        payload = archive.product_bytes(observation, tic, cache)
        checksum = archive.digest(payload)
        if "sha256" in observation and observation["sha256"] != checksum:
            raise ValueError(f"Archive SHA-256 mismatch for {observation['uri']}")
        raw, meta = read_product(payload, tic, observation["sector"], observation["pipeline"])
        metadata = metadata or meta
        raws.append(raw)
        processed = preprocess(raw, width)
        label = np.full(len(processed), observation["sector"])
        products.append({**observation, "sha256": checksum, "bytes": len(payload),
                         "good_points": len(processed), "start_btjd": float(processed[0, 0]),
                         "end_btjd": float(processed[-1, 0]), "metadata": meta})
        curves.append(np.column_stack((processed, label)))
    merged = np.concatenate(curves)
    merged = merged[np.argsort(merged[:, 0])]
    merged = merged[np.r_[True, np.diff(merged[:, 0]) > 1e-8]]
    t, y, dy, labels = merged.T
    catalogs = catalog_snapshot if catalog_snapshot is not None else archive.catalogs(tic, metadata["ra_obj"], metadata["dec_obj"], cache)
    catalogue_coverage = archive.coverage(catalogs)
    masked = []
    if program == "residual":
        keep = np.ones(len(t), dtype=bool)
        for record in ephemerides(catalogs, "confirmed"):
            if record["epoch"] is not None and record["duration"]:
                keep &= np.abs(phase(t, record["period"], record["epoch"])) > record["duration"] * 0.85
                masked.append(record)
        t, y, dy, labels = merged[keep].T
    if timed:
        seed = task["timing_seed"]
        s, measurement, residuals = timing.analyze(t, y, dy, labels, seed)
        stats = {"timing": measurement, "events": measurement["accepted"], "centroid": "not_run",
                 "difference_image": "not_run", "astrophysical_false_positive_probability": "not_estimated"}
        series = {"timing.csv": csv_bytes(np.asarray(residuals).reshape(-1, 8), timing.CSV_HEADER)}
        hits = timing.catalog_matches(seed, ephemerides(catalogs, "confirmed"))
        period_hints = []
        classification = measurement["status"]
        settings = {"minimum_event_score": timing.MIN_SCORE, "minimum_events": timing.MIN_EVENTS,
                    "timing_error_floor_days": timing.ERROR_FLOOR_DAYS}
    elif single:
        s, stats, spectrum = single_transit.search(t, y, dy, labels, draws)
        stats["trapezoid"] = fit_trapezoid(t, y, dy, s) if stats["events"] else None
        event_time = t - s["epoch_btjd"]
        local = (np.abs(event_time) <= max(0.32, s["duration_days"] * 2.5)) & (labels == stats["sector"])
        series = {"scan.csv": csv_bytes(spectrum, "btjd,box_score"),
                  "event.csv": csv_bytes(np.column_stack((event_time[local], y[local], dy[local])), "event_offset_days,normalized_flux,error")}
        hits, period_hints = event_associations(s, catalogs), []
        classification = classify(s, stats, hits, min_snr=single_transit.MIN_SCORE, min_events=1,
                                  coverage=catalogue_coverage)
        settings = {"duration_grid_days": single_transit.DURATIONS.tolist(), "window_coverage": single_transit.COVERAGE,
                    "minimum_score": single_transit.MIN_SCORE, "searched_epochs": stats["eligible_epochs"]}
    else:
        s, stats, spectrum = distribution(t, y, dy, labels, draws,
                                          policy=search_policy or searchspace.POLICY_VERSION,
                                          trial_budget=trial_budget)
        # The residual program has already masked the primary, so re-detrending
        # the untouched photometry would reintroduce it.
        if program != "residual":
            longer = secondary_at_half_period(raws, s, width)
            if longer is not None:
                stats["secondary_at_phase_half"] = longer
                stats["secondary_window_days"] = float(secondary_window(s["period_days"], width))
        stats["injection_recovery"] = injection(t, y, dy, s, spectrum[:, 0])
        series = {"periodogram.csv": csv_bytes(spectrum, "period_days,bls_snr"),
                  "folded.csv": csv_bytes(np.column_stack((phase(t, s["period_days"], s["epoch_btjd"]), y, dy)), "phase_days,normalized_flux,error")}
        hits, period_hints = catalog_associations(s, catalogs, float(np.ptp(t)))
        classification = classify(s, stats, hits, coverage=catalogue_coverage)
        settings = {"duration_grid_days": DURATIONS.tolist(), "searched_period_range_days": [float(spectrum[0, 0]), float(spectrum[-1, 0])]}
    stats["gaia"] = neighborhood(catalogs["gaia"].get("rows", []), metadata["ra_obj"], metadata["dec_obj"])
    stats["crowdsap_by_sector"] = {str(item["sector"]): item["metadata"]["crowdsap"] for item in products}
    if pixel_vetting and not timed and s["snr"] >= MIN_SNR and stats["events"] >= (1 if single else MIN_EVENTS):
        from .pixels import vet
        pixel_results = [vet(record, tic, s, cache) for record in task["observations"]
                         if record["pipeline"] == "SPOC" and (not single or record["sector"] == stats["sector"])]
        stats["pixel_vetting"] = pixel_results
        stats["difference_image"] = "measured" if any(v["status"] == "measured" for v in pixel_results) else "unavailable"
        stats["centroid"] = "measured" if any(v.get("centroid_offset_pixels") is not None for v in pixel_results) else "unavailable"
    if use_tls and not (single or timed):
        from transitleastsquares import transitleastsquares
        tls = transitleastsquares(t, y, dy).power(period_min=0.5, period_max=float(spectrum[-1, 0]),
                                                use_threads=1, show_progress_bar=False)
        stats["tls"] = {"period_days": number(tls.period), "sde": number(tls.SDE), "epoch_btjd": number(tls.T0)}
    else:
        stats["tls"] = {"status": "not_applicable" if single or timed else "not_run"}
    stellar_radius = metadata["radius"]
    if stellar_radius and stellar_radius > 0:
        s["radius_earth_approx"] = float(109.076 * stellar_radius * np.sqrt(max(0, s["depth"])))
    result = {"schema": 1, "pipeline_version": __version__, "tic": tic, "program": program,
              "time_scale": "BTJD = BJD_TDB - 2457000", "mode": mode, "signal": s, "diagnostics": stats,
              "metadata": metadata, "observations": products, "catalogs": catalogs, "matches": hits,
              "catalog_period_hints": period_hints,
              "masked_ephemerides": masked, "classification": classification,
              "catalogue_coverage": catalogue_coverage,
              "engine": {"version": ENGINE_VERSION,
                         "search_policy": (search_policy or searchspace.POLICY_VERSION) if not (single or timed)
                         else "not_applicable",
                         "trial_budget": trial_budget if not (single or timed) else None,
                         "scientific_source_sha256": {name: archive.digest(data) for name, data in SOURCE.items()}},
              "settings": {"detrend_days": width, "strict_quality_zero": True, **settings},
              "source_sha256": {name: archive.digest(data) for name, data in SOURCE.items()},
              "runtime": {"python": platform.python_version(), **{name: version(name) for name in ("astropy", "numpy", "scipy", "requests")}},
              "limitations": ["Photometric triage only", "Depth error assumes white noise", "Radius estimate assumes no dilution and a small dark body",
                              "Timing errors, when measured, are conditional on the selected peak",
                              "Pixel screening does not establish a source association", "Literature vetting remains open"]}
    if single:
        result["limitations"] += ["An isolated event provides no measured orbital period",
                                   "Block sign-flip significance is an approximate within-target diagnostic"]
    if timed:
        result["timing_seed"] = seed
        result["limitations"] = ["Timing is conditional on the supplied orbit numbering and search window",
                                 "Individual errors include local noise inflation and a fixed two-minute floor",
                                 "The nominal p-value assumes independent transit times",
                                 "A departure from a linear ephemeris leaves the physical cause open"]
    if use_tls and not (single or timed):
        result["runtime"]["transitleastsquares"] = version("transitleastsquares")
    artifacts = {"lightcurve.csv": csv_bytes(merged, "btjd,normalized_flux,error,sector"), **series,
                 **{name + ".txt": data for name, data in SOURCE.items()}}
    result["artifact_hashes"] = {name: hashlib.sha256(data).hexdigest() for name, data in artifacts.items()}
    return result, artifacts


def csv_bytes(data, header):
    buffer = io.StringIO()
    np.savetxt(buffer, data, delimiter=",", header=header, comments="", fmt="%.10g", newline="\n")
    return buffer.getvalue().encode("ascii")


def save_bundle(destination, result, artifacts):
    destination.mkdir(parents=True, exist_ok=True)
    (destination / "report.json").write_text(json.dumps(result, indent=2, allow_nan=False), encoding="utf-8")
    for name, data in artifacts.items():
        (destination / name).write_bytes(data)
