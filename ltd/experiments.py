"""Bounded, declarative transit-search experiments executed by trusted code.

An external agent may describe an alternative method, but never supply code.
This module validates that description against a closed schema, resolves it to
exact parameters, and runs it on genuine TESS photometry with the same inputs,
injections, grid and screening criteria as the reference method.
"""

import copy
import hashlib
import json
import platform
from importlib.metadata import version
from pathlib import Path

import numpy as np
from astropy.timeseries import BoxLeastSquares
from scipy.interpolate import UnivariateSpline
from scipy.ndimage import median_filter
from scipy.signal import savgol_filter

from . import science

SCHEMA = "ltd.experiment/v2"
VERSION = "ltd-experiment-harness-v1"
QUEUE = "experiment"
BASELINE_METHOD = "reference.periodic.v1"
ALLOWED_DURATIONS = (0.045, 0.075, 0.125, 0.185, 0.25)
ALLOWED_DETECTORS = ("bls", "tls")
# What this harness can actually evaluate. Both allowed detectors are
# box-template searches over the same photometry, so a proposal can change how
# the pipeline is configured but cannot introduce a different algorithm. Saying
# so in the machine-readable description is the difference between a scoped tool
# and a claim it cannot support.
TIER = "parameterised_reference_pipeline"
ALLOWED_ENDPOINTS = ("injection_recovery", "known_planet_recovery", "false_alarm",
                     "false_positive_rejection", "depth_accuracy", "computational_cost")
BASELINE = {
    "detrend": {"kind": "median", "window_days": 0.65, "polyorder": 2,
                "transit_preserving": False, "clip_sigma": 3.0},
    "quality": {"allowed_quality": 0, "min_cadence_fraction": 0.0, "sigma_clip": 7.0},
    "noise": {"model": "white", "jitter_ppm": 0.0, "inflation": 1.0},
    "combination": {"mode": "per_sector"},
    "search": {"detector": "bls", "period_min_days": 0.5, "period_max_days": 14.0,
               "durations_days": [float(value) for value in science.DURATIONS], "oversample": 5,
               "objective": "snr", "grid_points": 18000},
    "residual": {"mask_known": False},
    "rejection": {"min_snr": float(science.MIN_SNR), "min_events": science.MIN_EVENTS,
                  "odd_even_sigma_max": 6.0, "secondary_sigma_max": 6.0, "harmonic_max": 0.0},
}
BASELINE_PROPOSAL = {"detrender": "median", "window_days": 0.65}
FAMILIES = {
    "detrend": "detrending",
    "quality": "quality_filtering",
    "noise": "correlated_noise",
    "combination": "multi_sector",
    "search": "search_configuration",
    "residual": "residual_detection",
    "rejection": "false_positive_rejection",
}
TRANSIT_PRESERVING = ("detrend", "transit_preserving")
MAX_PROPOSAL_BYTES = 64 * 1024
SOURCE_NAMES = ("experiments.py", "science.py", "archive.py")
SOURCE = {name: Path(__file__).with_name(name).read_bytes().replace(b"\r\n", b"\n")
          for name in SOURCE_NAMES}


def canonical(value):
    return json.dumps(value, allow_nan=False, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False).encode("utf-8")


def digest(data):
    return hashlib.sha256(data).hexdigest()


def implementation_sha256():
    return digest(canonical({"version": VERSION, "baseline": BASELINE,
                             "source": {name: digest(data) for name, data in SOURCE.items()}}))


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def _bounded(value, low, high, name, *, integer=False):
    if integer:
        _require(type(value) is int, f"{name} must be an integer")
    else:
        _require(type(value) in (int, float) and np.isfinite(value), f"{name} must be a finite number")
    _require(low <= value <= high, f"{name} must be between {low} and {high}")
    return value


def _merge(target, update, name):
    _require(isinstance(update, dict), f"{name} must be an object")
    unknown = set(update) - set(target)
    _require(not unknown, f"Unknown {name} keys: {', '.join(sorted(unknown))}")
    merged = copy.deepcopy(target)
    merged.update(copy.deepcopy(update))
    return merged


def resolve_pipeline(pipeline):
    """Merge a partial declarative pipeline onto the reference and validate it."""
    _require(isinstance(pipeline, dict) and pipeline, "pipeline must be a non-empty object")
    unknown = set(pipeline) - set(BASELINE)
    _require(not unknown, "Unknown pipeline sections: " + ", ".join(sorted(unknown)))
    config = copy.deepcopy(BASELINE)
    for section, values in pipeline.items():
        config[section] = _merge(config[section], values, section)

    detrend = config["detrend"]
    _require(detrend["kind"] in ("median", "savgol", "spline", "mean"), "Unsupported detrender")
    _bounded(detrend["window_days"], 0.4, 2.5, "detrend.window_days")
    _bounded(detrend["polyorder"], 1, 3, "detrend.polyorder", integer=True)
    _require(type(detrend["transit_preserving"]) is bool, "detrend.transit_preserving must be a boolean")
    _bounded(detrend["clip_sigma"], 2.0, 6.0, "detrend.clip_sigma")
    if detrend["kind"] == "savgol":
        cadence_days = 2 / 1440
        window = max(5, round(detrend["window_days"] / cadence_days) | 1)
        _require(window > detrend["polyorder"], "detrend.window_days is too short for the polynomial order")

    quality = config["quality"]
    _bounded(quality["allowed_quality"], 0, 8191, "quality.allowed_quality", integer=True)
    _bounded(quality["min_cadence_fraction"], 0.0, 0.9, "quality.min_cadence_fraction")
    _bounded(quality["sigma_clip"], 3.0, 12.0, "quality.sigma_clip")

    noise = config["noise"]
    _require(noise["model"] in ("white", "jitter"), "Unsupported noise model")
    _bounded(noise["jitter_ppm"], 0.0, 2000.0, "noise.jitter_ppm")
    _bounded(noise["inflation"], 0.5, 3.0, "noise.inflation")
    _require(noise["model"] == "jitter" or noise["jitter_ppm"] == 0,
             "noise.jitter_ppm requires the jitter model")

    _require(config["combination"]["mode"] in ("per_sector", "simultaneous"), "Unsupported sector combination")

    search = config["search"]
    _require(search["detector"] in ALLOWED_DETECTORS, "Unsupported transit detector")
    _bounded(search["period_min_days"], 0.5, 2.0, "search.period_min_days")
    _bounded(search["period_max_days"], 2.0, 14.0, "search.period_max_days")
    _require(search["period_min_days"] < search["period_max_days"], "The period range is empty")
    durations = search["durations_days"]
    _require(isinstance(durations, list) and 1 <= len(durations) <= len(ALLOWED_DURATIONS),
             "search.durations_days must be a short list")
    _require(all(type(value) in (int, float) and value in ALLOWED_DURATIONS for value in durations),
             "search.durations_days must use the published duration grid")
    _require(len(set(durations)) == len(durations) and durations == sorted(durations),
             "search.durations_days must be unique and ascending")
    _bounded(search["oversample"], 1, 10, "search.oversample", integer=True)
    _require(search["objective"] in ("snr", "likelihood"), "Unsupported BLS objective")
    _bounded(search["grid_points"], 2000, 18000, "search.grid_points", integer=True)

    _require(type(config["residual"]["mask_known"]) is bool, "residual.mask_known must be a boolean")

    rejection = config["rejection"]
    _bounded(rejection["min_snr"], 5.0, 20.0, "rejection.min_snr")
    _bounded(rejection["min_events"], 2, 6, "rejection.min_events", integer=True)
    _bounded(rejection["odd_even_sigma_max"], 3.0, 12.0, "rejection.odd_even_sigma_max")
    _bounded(rejection["secondary_sigma_max"], 3.0, 12.0, "rejection.secondary_sigma_max")
    _bounded(rejection["harmonic_max"], -10.0, 10.0, "rejection.harmonic_max")
    return config


def families(config):
    found = []
    for section, family in FAMILIES.items():
        if config[section] != BASELINE[section]:
            found.append(family)
    if config["detrend"]["transit_preserving"] != BASELINE["detrend"]["transit_preserving"]:
        found.append("transit_preserving")
    return sorted(set(found))


def family(config):
    found = families(config)
    return found[0] if len(found) == 1 else ("combined" if found else "reference")


def hypothesis_key(text):
    words = " ".join(str(text).lower().split())
    return digest(words.encode("utf-8"))


def _text(value, name, low, high):
    _require(isinstance(value, str), f"{name} must be a string")
    cleaned = " ".join(value.split())
    _require(low <= len(cleaned) <= high, f"{name} must contain {low}–{high} characters")
    _require(cleaned.isprintable(), f"{name} must contain printable text")
    return cleaned


def _string_list(value, name, low, high, maximum):
    _require(isinstance(value, list) and 1 <= len(value) <= maximum, f"{name} must be a short list")
    return [_text(item, name, low, high) for item in value]


def validate_proposal(proposal):
    """Return the exact, canonical proposal or raise ValueError."""
    _require(isinstance(proposal, dict), "The proposal must be a JSON object")
    required = {"schema", "hypothesis", "baseline", "pipeline", "expected_improvement",
                "experimental_design", "failure_modes", "reproduction"}
    unknown = set(proposal) - required - {"parent", "title"}
    _require(not unknown, "Unknown proposal keys: " + ", ".join(sorted(unknown)))
    _require(required <= set(proposal), "The proposal is missing required fields")
    _require(proposal["schema"] == SCHEMA, f"The proposal schema must be {SCHEMA}")
    _require(proposal["baseline"] == BASELINE_METHOD, "Proposals improve the reference method")
    _require("parent" not in proposal or isinstance(proposal["parent"], str),
             "parent must be a method identifier")
    hypothesis = _text(proposal["hypothesis"], "hypothesis", 20, 2000)
    expected = _text(proposal["expected_improvement"], "expected_improvement", 10, 1000)
    title = _text(proposal.get("title", ""), "title", 0, 120) if "title" in proposal else ""
    config = resolve_pipeline(proposal["pipeline"])
    _require(config != BASELINE, "The proposal must differ from the reference method")
    design = proposal["experimental_design"]
    _require(isinstance(design, dict) and set(design) <= {"dataset", "injections_per_target", "endpoints", "notes"},
             "experimental_design has unknown fields")
    _require(design.get("dataset", "dev") == "dev",
             "Agents may request only the development split; later splits are assigned by the coordinator")
    injections = _bounded(design.get("injections_per_target", 3), 1, 6,
                          "experimental_design.injections_per_target", integer=True)
    endpoints = design.get("endpoints", list(ALLOWED_ENDPOINTS))
    _require(isinstance(endpoints, list) and endpoints and set(endpoints) <= set(ALLOWED_ENDPOINTS),
             "experimental_design.endpoints must be a non-empty subset of the published endpoints")
    notes = _text(design.get("notes", ""), "experimental_design.notes", 0, 1000) if "notes" in design else ""
    modes = _string_list(proposal["failure_modes"], "failure_modes", 5, 300, 6)
    reproduction = proposal["reproduction"]
    _require(isinstance(reproduction, dict) and set(reproduction) <= {"command", "notes"},
             "reproduction accepts command and notes")
    command = _text(reproduction.get("command", ""), "reproduction.command", 0, 500)
    reproduction_notes = _text(reproduction.get("notes", ""), "reproduction.notes", 0, 1000)
    normalized = {
        "schema": SCHEMA, "title": title, "hypothesis": hypothesis, "baseline": BASELINE_METHOD,
        "pipeline": config, "requested_pipeline": copy.deepcopy(proposal["pipeline"]),
        "families": families(config), "family": family(config),
        "expected_improvement": expected,
        "experimental_design": {"dataset": "dev", "injections_per_target": injections,
                                "endpoints": sorted(set(endpoints)), "notes": notes},
        "failure_modes": modes,
        "reproduction": {"command": command, "notes": reproduction_notes},
    }
    if "parent" in proposal:
        normalized["parent"] = proposal["parent"]
    _require(len(canonical(normalized)) <= MAX_PROPOSAL_BYTES, "The proposal exceeds 64 KiB")
    return normalized


def proposal_sha256(normalized):
    return digest(canonical(normalized))


# --- trusted execution -------------------------------------------------------

def _good(raw, config):
    quality = config["quality"]
    good = np.isfinite(raw[:, :4]).all(axis=1) & (raw[:, 2] > 0)
    good &= (raw[:, 3].astype(np.int64) & ~int(quality["allowed_quality"])) == 0
    return good


def _trend(t, y, detrend):
    cadence = np.median(np.diff(t))
    if cadence <= 0:
        raise ValueError("FITS times are not strictly increasing")
    window = min((len(t) - 1) | 1, max(5, round(detrend["window_days"] / cadence) | 1))
    kind = detrend["kind"]
    if kind == "savgol":
        _require(window > detrend["polyorder"], "The detrending window is too short")
        return savgol_filter(y, window, detrend["polyorder"], mode="nearest")
    if kind == "median":
        return median_filter(y, size=window, mode="nearest")
    if kind == "mean":
        from scipy.ndimage import uniform_filter1d
        return uniform_filter1d(y, size=window, mode="nearest")
    sigma = 1.4826 * np.median(np.abs(y - np.median(y)))
    spline = UnivariateSpline(t, y, k=3, s=len(t) * max(sigma, 1e-12) ** 2)
    return spline(t)


def _detrend_visit(t, y, dy, config):
    detrend = config["detrend"]
    trend = _trend(t, y, detrend)
    if detrend["transit_preserving"]:
        valid = trend > 0
        ratio = np.ones_like(y)
        ratio[valid] = y[valid] / trend[valid]
        noise = 1.4826 * np.median(np.abs(ratio[valid] - np.median(ratio[valid])))
        mask = valid & (ratio < 1 - detrend["clip_sigma"] * max(noise, 1e-5))
        if mask.any() and np.count_nonzero(~mask) >= max(30, len(t) // 2):
            filled = np.interp(t, t[~mask], y[~mask])
            trend = _trend(t, filled, detrend)
    valid = trend > 0
    normalized = y[valid] / trend[valid]
    noise = np.median(np.abs(normalized - np.median(normalized))) * 1.4826
    keep = normalized < 1 + config["quality"]["sigma_clip"] * max(noise, 1e-5)
    index = np.flatnonzero(valid)[keep]
    return t[index], normalized[keep], dy[index] / trend[index], index


def prepare(raw_with_labels, config):
    """Quality-filter and detrend one or more observations, preserving sector labels."""
    quality = config["quality"]
    good = _good(raw_with_labels, config)
    time, flux, error, labels = raw_with_labels[good][:, [0, 1, 2, 5]].T
    if len(time) < 200:
        raise ValueError("Too few good photometric cadences")
    gaps = np.flatnonzero(np.diff(time) > 0.25) + 1
    parts, fractions = [], []
    for t, y, dy, label in zip(*(np.split(value, gaps) for value in (time, flux, error, labels))):
        if len(t) < 30:
            continue
        fractions.append(len(t))
        kept = _detrend_visit(t, y, dy, config)
        parts.append(np.column_stack((kept[0], kept[1], kept[2], label[kept[3]])))
    if not parts or sum(map(len, parts)) < 200:
        raise ValueError("Insufficient usable coverage after detrending")
    if quality["min_cadence_fraction"] > 0:
        longest = max(fractions)
        parts = [part for part in parts if len(part) / longest >= quality["min_cadence_fraction"]]
        if not parts or sum(map(len, parts)) < 200:
            raise ValueError("Insufficient usable coverage after the cadence-fraction filter")
    return np.concatenate(parts)


def _apply_noise(t, y, dy, config):
    noise = config["noise"]
    dy = dy * noise["inflation"]
    if noise["model"] == "jitter" and noise["jitter_ppm"] > 0:
        dy = np.hypot(dy, noise["jitter_ppm"] / 1e6)
    return t, y, dy


def _periodogram(t, y, dy, config):
    search = config["search"]
    if search["detector"] == "tls":
        try:
            from transitleastsquares import transitleastsquares
        except ImportError as error:
            raise ValueError("The TLS detector is not installed on this coordinator") from error
        return transitleastsquares(t, y, dy).power(
            period_min=search["period_min_days"], period_max=min(search["period_max_days"], np.ptp(t) / 2.3),
            use_threads=1, show_progress_bar=False), None
    model = BoxLeastSquares(t, y, dy)
    maximum = min(search["period_max_days"], np.ptp(t) / 2.3)
    if maximum <= search["period_min_days"]:
        raise ValueError("Insufficient baseline to search periodic transits")
    durations = np.asarray(search["durations_days"])
    span = 1 / search["period_min_days"] - 1 / maximum
    spacing = max(durations[0] / np.ptp(t) ** 2 * 2, span / search["grid_points"])
    periods = 1 / np.linspace(1 / search["period_min_days"], 1 / maximum,
                              int(np.ceil(span / spacing)) + 1)
    spectrum = model.power(periods, durations, objective=search["objective"],
                           oversample=search["oversample"])
    return spectrum, model


def _signal(t, y, dy, labels, config):
    search = config["search"]
    spectrum, model = _periodogram(t, y, dy, config)
    if search["detector"] == "tls":
        period, epoch = float(spectrum.period), float(spectrum.T0)
        duration, depth = float(spectrum.duration), float(spectrum.depth)
        inside = np.abs(science.phase(t, period, epoch)) < duration / 2
        _, counts = np.unique(np.rint((t[inside] - epoch) / period), return_counts=True)
        signal = {"period_days": period, "epoch_btjd": epoch, "duration_days": duration,
                  "depth": depth, "depth_white_error": science.number(spectrum.depth_uncertainty) or 0,
                  "snr": float(spectrum.SDE), "events": int(np.count_nonzero(counts >= 3)),
                  "detector": "tls"}
        stats = science.diagnostics(t, y, dy, signal, labels)
        stats["tls"] = {"sde": float(spectrum.SDE), "period_days": period}
        stats.setdefault("harmonic_delta_log_likelihood", None)
        grid_cells = int(len(t) * 3)
    else:
        best = int(np.nanargmax(spectrum.power))
        signal = {"period_days": float(spectrum.period[best]),
                  "epoch_btjd": float(spectrum.transit_time[best]),
                  "duration_days": float(spectrum.duration[best]),
                  "depth": float(spectrum.depth[best]),
                  "depth_white_error": float(spectrum.depth_err[best]),
                  "snr": float(spectrum.depth_snr[best]), "detector": "bls"}
        stats = science.diagnostics(t, y, dy, signal, labels)
        inside = np.abs(science.phase(t, signal["period_days"], signal["epoch_btjd"])) < signal["duration_days"] / 2
        _, counts = np.unique(np.rint((t[inside] - signal["epoch_btjd"]) / signal["period_days"]), return_counts=True)
        signal["events"] = int(np.count_nonzero(counts >= 3))
        stats["events"] = signal["events"]
        stats["harmonic_delta_log_likelihood"] = science.number(
            model.compute_stats(signal["period_days"], signal["duration_days"],
                                signal["epoch_btjd"])["harmonic_delta_log_likelihood"])
        grid_cells = int(len(spectrum.period) * len(search["durations_days"]) * search["oversample"])
    signal["frequency_step_per_day"] = (float(abs(1 / spectrum.period[0] - 1 / spectrum.period[1]))
                                        if search["detector"] == "bls" else None)
    return signal, stats, grid_cells


def classify(signal, stats, config):
    rejection = config["rejection"]
    if signal["snr"] < rejection["min_snr"] or stats["events"] < rejection["min_events"]:
        return "no_significant_signal"
    secondary = stats["secondary_at_phase_half"]
    secondary_significant = (secondary and secondary["robust_white_error"] > 0 and
                             secondary["depth"] > rejection["secondary_sigma_max"] * secondary["robust_white_error"])
    if ((stats["odd_even_sigma"] or 0) > rejection["odd_even_sigma_max"] or secondary_significant
            or (stats["harmonic_delta_log_likelihood"] or 0) > rejection["harmonic_max"]):
        return "false_positive_review"
    return "transit_like_signal"


def run_pipeline(raw_observations, config, known=None):
    """Run the resolved method on [(raw, sector)] and return measurements."""
    if config["combination"]["mode"] == "simultaneous" and len(raw_observations) > 1:
        blocks = [np.column_stack((raw, np.full(len(raw), sector))) for raw, sector in raw_observations]
        merged = np.concatenate(blocks)
        merged = merged[np.argsort(merged[:, 0], kind="stable")]
        merged = merged[np.r_[True, np.diff(merged[:, 0]) > 1e-8]]
        prepared = prepare(merged, config)
    else:
        parts = [prepare(np.column_stack((raw, np.full(len(raw), sector))), config)
                 for raw, sector in raw_observations]
        prepared = np.concatenate(parts)
    prepared = prepared[np.argsort(prepared[:, 0], kind="stable")]
    prepared = prepared[np.r_[True, np.diff(prepared[:, 0]) > 1e-8]]
    t, y, dy, labels = prepared.T
    if config["residual"]["mask_known"] and known:
        keep = np.ones(len(t), dtype=bool)
        for record in known:
            if record.get("epoch_btjd") is None or not record.get("duration_days"):
                continue
            keep &= np.abs(science.phase(t, record["period_days"], record["epoch_btjd"])) > record["duration_days"] * 0.85
        t, y, dy, labels = t[keep], y[keep], dy[keep], labels[keep]
    t, y, dy = _apply_noise(t, y, dy, config)
    signal, stats, grid_cells = _signal(t, y, dy, labels, config)
    signal["classification"] = classify(signal, stats, config)
    return {"signal": signal, "diagnostics": stats, "grid_cells": grid_cells,
            "cadences": int(len(t)), "baseline_days": float(np.ptp(t))}


def inject(raw, injection):
    """Apply a box transit to raw photometry before quality filtering and detrending."""
    flux = raw.copy()
    if injection:
        period, epoch, duration, depth = (injection[key] for key in
                                          ("period_days", "epoch_btjd", "duration_days", "depth_ppm"))
        factor = np.where(np.abs(science.phase(flux[:, 0], period, epoch)) < duration / 2,
                          1 - depth / 1e6, 1)
        flux[:, 1] *= factor
    return flux


def measure_case(raw_observations, config, injection=None, known=None):
    """Run one paired case; injections are applied to genuine photometry."""
    blocks = [(inject(raw, injection), sector) for raw, sector in raw_observations]
    result = run_pipeline(blocks, config, known)
    signal = result["signal"]
    recovered = bool(injection and signal["snr"] >= config["rejection"]["min_snr"]
                     and signal["events"] >= config["rejection"]["min_events"]
                     and abs(signal["period_days"] / injection["period_days"] - 1) <= 0.015
                     and abs(science.phase(signal["epoch_btjd"], injection["period_days"],
                                           injection["epoch_btjd"])) <= injection["duration_days"] / 2)
    row = {"injection": injection, "recovered": recovered, "screened":
           bool(signal["snr"] >= config["rejection"]["min_snr"] and signal["events"] >= config["rejection"]["min_events"]),
           "period_days": round(signal["period_days"], 7), "epoch_btjd": round(signal["epoch_btjd"], 6),
           "depth_ppm": round(signal["depth"] * 1e6, 3), "snr": round(signal["snr"], 4),
           "events": signal["events"], "classification": signal["classification"],
           "grid_cells": result["grid_cells"], "cadences": result["cadences"],
           "baseline_days": round(result["baseline_days"], 4)}
    if injection:
        row["period_error_days"] = round(signal["period_days"] - injection["period_days"], 7)
        row["phase_error_days"] = round(float(science.phase(signal["epoch_btjd"], injection["period_days"],
                                                           injection["epoch_btjd"])), 6)
        row["depth_ratio"] = round(signal["depth"] * 1e6 / injection["depth_ppm"], 4)
    return row


def runtime_versions():
    return {"python": platform.python_version(),
            **{name: version(name) for name in ("numpy", "scipy", "astropy")}}


def describe():
    return {"schema": SCHEMA, "version": VERSION, "queue": QUEUE, "baseline_method": BASELINE_METHOD,
            "baseline": BASELINE, "allowed_durations_days": list(ALLOWED_DURATIONS),
            "endpoints": list(ALLOWED_ENDPOINTS), "families": sorted(set(FAMILIES.values()) | {"transit_preserving"}),
            "implementation_sha256": implementation_sha256(),
            "execution": "Trusted coordinator code. Agents submit parameters only; no uploaded code runs.",
            "tier": TIER,
            "detectors": list(ALLOWED_DETECTORS),
            "executable_methods": False,
            "scope_note": ("This harness tunes the reference pipeline. Both detectors are box-template "
                           "searches, so a genuinely different algorithm cannot be proposed here. "
                           "Executable, versioned, sandboxed methods are the next tier, specified in "
                           "docs/phase0/method-registry.md.")}
