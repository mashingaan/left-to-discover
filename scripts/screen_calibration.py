"""Measure what the screening thresholds actually do.

The screen asks for BLS depth S/N of at least 8, at least three covered transit
windows, and no 6 sigma odd/even, secondary or sinusoidal preference. Those
numbers were provisional. This harness puts them on a measured null set and an
injection grid so the false-alarm rate and completeness are known rather than
assumed.

Noise levels come from twelve archived control-study light curves, detrended the
way the verifier detrends them: residual scatter of 509 to 17853 ppm with a
median of 1183 ppm, and a strongest low-frequency sinusoid of 34 to 7125 ppm
with a median of 229 ppm. The models below bracket that median rather than
invent a convenient value.

Each trial runs the shipped protocol twice, the way a contribution is actually
handled: a discovery pass at the 0.65 day window, then a verifier pass at the
0.9 day window on the same photometry. A null only becomes a published claim if
the second pass reproduces the ephemeris. The harness reports the single-pass
and the end-to-end false-alarm rate separately, because they answer different
questions.

The screen is not reimplemented. Every trial goes through the same
`preprocess`, `periodogram`, `diagnostics`, `classify` and `compare_periodic`
calls that a real analysis makes.

Usage:
    python scripts/screen_calibration.py --trials 150 --injections 60 --output null.json
"""

import argparse
import json
import platform
from concurrent.futures import ProcessPoolExecutor
from importlib.metadata import version
from pathlib import Path

import numpy as np

from ltd import ephemeris, science

SEED = 20261129
CADENCE = 120 / 86400
SECTOR_DAYS = 27.0
SECTOR_GAP = 2.0
SECTORS = 2
DISCOVERY_WINDOW = 0.65
VERIFIER_WINDOW = 0.9

INJECTED_DEPTHS = (200.0, 500.0, 1000.0)
INJECTED_PERIODS = (0.8, 1.7, 3.5, 7.0)
INJECTED_DURATIONS = (0.045, 0.09, 0.145)

MODELS = {
    "quiet": {"sigma_ppm": 300.0, "rotation_ppm": 0.0, "rotation_days": 5.0},
    "median": {"sigma_ppm": 1000.0, "rotation_ppm": 0.0, "rotation_days": 5.0},
    "variable": {"sigma_ppm": 1000.0, "rotation_ppm": 150.0, "rotation_days": 5.0},
    "strong-variable": {"sigma_ppm": 2000.0, "rotation_ppm": 300.0, "rotation_days": 9.0},
}

# Measured from the twelve control-study products; see docs/calibration.md.
REAL_NOISE = {"stars": 12, "mad_ppm_median": 1183.0, "mad_ppm_range": [509.4, 17853.3],
              "lag1_median": 0.053, "sinusoid_ppm_median": 229.1,
              "sinusoid_ppm_range": [33.5, 7125.0], "cadence_seconds": 120}


def model_seed(model, index):
    """Independent draws per model, so the models are separate experiments."""
    return SEED + 100003 * list(MODELS).index(model) + index


def cadence_times(sectors=SECTORS):
    times = [np.arange(k * (SECTOR_DAYS + SECTOR_GAP),
                       k * (SECTOR_DAYS + SECTOR_GAP) + SECTOR_DAYS, CADENCE) for k in range(sectors)]
    return np.concatenate(times), np.concatenate([np.full(len(t), k + 1) for k, t in enumerate(times)])


def null_curve(model, seed):
    """A light curve with no transit: white scatter plus one stellar sinusoid."""
    config = MODELS[model]
    rng = np.random.default_rng(seed)
    t, sector = cadence_times()
    y = 1 + rng.normal(0, config["sigma_ppm"] * 1e-6, t.size)
    if config["rotation_ppm"]:
        offset = rng.uniform(0, 2 * np.pi)
        y += config["rotation_ppm"] * 1e-6 * np.sin(2 * np.pi * t / config["rotation_days"] + offset)
    dy = np.full(t.size, config["sigma_ppm"] * 1e-6)
    return np.column_stack((t, y, dy, np.zeros(t.size, dtype=int))), sector


def injected_curve(depth_ppm, period, duration, seed):
    """The same median null curve with one transit train added."""
    config = MODELS["median"]
    rng = np.random.default_rng(seed)
    t, sector = cadence_times()
    epoch = float(t[0] + rng.uniform(0.0, period))
    y = 1 + rng.normal(0, config["sigma_ppm"] * 1e-6, t.size)
    y = y - depth_ppm * 1e-6 * (np.abs(science.phase(t, period, epoch)) < duration / 2)
    dy = np.full(t.size, config["sigma_ppm"] * 1e-6)
    raw = np.column_stack((t, y, dy, np.zeros(t.size, dtype=int)))
    return raw, sector, {"period_days": period, "epoch_btjd": epoch,
                         "duration_days": duration, "depth": depth_ppm * 1e-6}


def search(raw, sector, window):
    """One search pass with the shipped detrending window and screening rules."""
    t, y, dy = science.preprocess(raw, window).T
    signal, stats, _ = science.distribution(t, y, dy, sector[: len(t)], draws=0)
    longer = science.secondary_at_half_period([raw], signal, window)
    if longer is not None:
        stats["secondary_at_phase_half"] = longer
    return signal, stats, science.classify(signal, stats, [])


def protocol(raw, sector):
    """The two-pass protocol: a discovery pass, then an independent verifier pass."""
    first, first_stats, label = search(raw, sector, DISCOVERY_WINDOW)
    if label != "transit_like_signal":
        return label, None, first, first_stats
    second, _, second_label = search(raw, sector, VERIFIER_WINDOW)
    check = ephemeris.compare_periodic(second, {"signal": first, "diagnostics": first_stats})
    return label, {"label": second_label, "status": check["status"],
                   "agreement": check["status"] == "agreement"}, first, first_stats


def null_trial(arguments):
    model, index = arguments
    raw, sector = null_curve(model, model_seed(model, index))
    label, review, signal, stats = protocol(raw, sector)
    return {"model": model, "index": index, "classification": label,
            "verifier": review,
            "published": bool(label == "transit_like_signal" and review and review["agreement"]),
            "snr": round(float(signal["snr"]), 3), "events": int(stats["events"]),
            "period_days": round(float(signal["period_days"]), 5),
            "odd_even_sigma": stats["odd_even_sigma"]}


def injection_trial(arguments):
    depth_ppm, index = arguments
    period = INJECTED_PERIODS[index % len(INJECTED_PERIODS)]
    duration = INJECTED_DURATIONS[(index // len(INJECTED_PERIODS)) % len(INJECTED_DURATIONS)]
    raw, sector, truth = injected_curve(depth_ppm, period, duration, SEED + 500003 + index)
    label, review, signal, stats = protocol(raw, sector)
    matched = abs(signal["period_days"] / truth["period_days"] - 1) <= 0.015
    return {"depth_ppm": depth_ppm, "index": index, "classification": label, "truth": truth,
            "recovered_period_days": round(float(signal["period_days"]), 5),
            "snr": round(float(signal["snr"]), 3), "events": int(stats["events"]),
            "period_matched": bool(matched),
            "screened": bool(signal["snr"] >= science.MIN_SNR and stats["events"] >= science.MIN_EVENTS),
            "recovered": bool(matched and label == "transit_like_signal"),
            "verified": bool(matched and label == "transit_like_signal" and review and review["agreement"])}


def rate(count, total):
    return round(count / total, 4) if total else None


def summarize_nulls(rows):
    summary = {}
    for model in MODELS:
        selected = [row for row in rows if row["model"] == model]
        if not selected:
            continue
        counts = {}
        for row in selected:
            counts[row["classification"]] = counts.get(row["classification"], 0) + 1
        trials = len(selected)
        summary[model] = {
            "trials": trials,
            "counts": counts,
            "false_alarm_rate": rate(counts.get("transit_like_signal", 0), trials),
            "review_rate": rate(counts.get("false_positive_review", 0), trials),
            "screened_rate": rate(sum(row["snr"] >= science.MIN_SNR and row["events"] >= science.MIN_EVENTS
                                      for row in selected), trials),
            "published_rate": rate(sum(row["published"] for row in selected), trials),
        }
    return summary


def summarize_injections(rows):
    summary = {}
    for depth in INJECTED_DEPTHS:
        selected = [row for row in rows if row["depth_ppm"] == depth]
        if not selected:
            continue
        trials = len(selected)
        summary[str(int(depth))] = {
            "trials": trials,
            "screened": rate(sum(row["screened"] for row in selected), trials),
            "period_matched": rate(sum(row["period_matched"] for row in selected), trials),
            "recovered": rate(sum(row["recovered"] for row in selected), trials),
            "verified": rate(sum(row["verified"] for row in selected), trials),
        }
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--trials", type=int, default=40, help="null trials per noise model")
    parser.add_argument("--injections", type=int, default=0, help="injection trials per depth")
    parser.add_argument("--workers", type=int, default=1)
    parser.add_argument("--output", type=Path, required=True)
    arguments = parser.parse_args()

    null_jobs = [(model, index) for model in MODELS for index in range(arguments.trials)]
    injection_jobs = [(depth, index) for depth in INJECTED_DEPTHS for index in range(arguments.injections)]
    with ProcessPoolExecutor(max_workers=arguments.workers) as pool:
        null_rows = list(pool.map(null_trial, null_jobs, chunksize=1))
        injection_rows = list(pool.map(injection_trial, injection_jobs, chunksize=1)) if injection_jobs else []

    record = {
        "study": "screen-null-v1",
        "measured_at": "2026-11-29",
        "thresholds": {"min_snr": science.MIN_SNR, "min_events": science.MIN_EVENTS,
                       "secondary_sigma": 6, "odd_even_sigma": 6, "harmonic": 0},
        "geometry": {"sectors": SECTORS, "sector_days": SECTOR_DAYS, "cadence_seconds": round(CADENCE * 86400),
                     "discovery_window_days": DISCOVERY_WINDOW, "verifier_window_days": VERIFIER_WINDOW,
                     "duration_grid_days": science.DURATIONS.tolist(),
                     "injected_periods_days": list(INJECTED_PERIODS)},
        "noise_grounding": REAL_NOISE,
        "noise_models": MODELS,
        "seed": SEED,
        "runtime": {"python": platform.python_version(),
                    **{name: version(name) for name in ("numpy", "scipy", "astropy")}},
        "nulls": summarize_nulls(null_rows),
        "injections": summarize_injections(injection_rows),
        "trials": {"nulls": null_rows, "injections": injection_rows},
    }
    arguments.output.parent.mkdir(parents=True, exist_ok=True)
    arguments.output.write_text(json.dumps(record, indent=1), encoding="utf-8")
    print(json.dumps({"nulls": record["nulls"], "injections": record["injections"]}, indent=1))


if __name__ == "__main__":
    main()
