"""Register two detectors, measure them on one frozen benchmark, and record it.

This is a development experiment, not a study. It exists to prove that the
registry records a real measurement, that the measurement carries its cost and
its interval, and that a specialist method survives a comparison it would lose on
an average.

Data: the three control FITS files committed to the repository, so the run needs
no network. All three are catalogued eclipsing binaries, which is why the
benchmark has no known-planet cohort and why the recovery numbers below describe
detection, not planet finding.

Usage:
    python scripts/registry_experiment.py --cache control-fits \
        --registry .registry --output docs/research/registry-experiment.json
"""

import argparse
import json
import platform
import sys
import time
from importlib.metadata import version
from pathlib import Path

import numpy as np

from ltd import archive, benchmark, registry, science
from ltd.detectors import folded

STUDY = Path(__file__).resolve().parent.parent / "ltd" / "data" / "control-study"
SALT = "v2-registry-experiment-2026-11-29"
VERSION = "v2-registry-dev-v1"
TARGET_FALSE_ALARM = 0.1
CADENCE = 120 / 86400
SECTOR_DAYS = 27.0
TICS = (147131974, 279569718, 307490686)
INJECTION_GRID = ((1.7, 0.09, 1500e-6, "short"), (3.5, 0.09, 1500e-6, "medium"),
                  (7.0, 0.125, 2500e-6, "long"))
NULL_COUNT = 12


# ---------------------------------------------------------------------------
# Detector adapters. The reference engine and the independent detector are both
# trusted code, so they run in process. Agent-submitted code would run in the
# sandbox instead; nothing in this script executes untrusted code.
# ---------------------------------------------------------------------------

def reference_run(raw):
    processed = science.preprocess(raw[:, :4], 0.65)
    time, flux, error = processed.T
    signal, stats, _ = science.distribution(time, flux, error, np.ones(len(time)), draws=0)
    return {"status": "ok", "statistic": float(signal["snr"]),
            "period_days": float(signal["period_days"]), "depth": float(signal["depth"]),
            "events": int(stats["events"])}


def folded_run(raw):
    result = folded.detect(raw[:, :4])
    signal = result.get("signal") or {}
    return {"status": result["status"],
            "statistic": (result.get("statistic") or {}).get("gaussian_equivalent"),
            "period_days": signal.get("period_days"), "depth": signal.get("depth"),
            "events": (result.get("coverage") or {}).get("covered_events")}


DETECTORS = {"reference-bls": reference_run, "folded-chi2": folded_run}


def environment():
    packages = {name: version(name) for name in ("numpy", "scipy", "astropy")}
    return {"python": platform.python_version(), "packages": packages,
            "image_digest": registry.environment_digest(platform.python_version(), packages)}


def method_record(method_id, hypothesis, family="search", parents=None):
    return {"method_id": method_id, "version": "1.0.0", "family": family,
            "entrypoint": f"ltd.detectors:{method_id}.run", "hypothesis": hypothesis,
            "environment": environment(),
            "inputs": {"manifest_sha256": "0" * 64, "columns": ["time", "flux", "error", "quality"]},
            "outputs": {"schema": "ltd.detector-output/v1",
                        "failure_states": ["insufficient_cadence", "insufficient_baseline",
                                           "no_candidate", "degenerate_fit", "invalid_flux",
                                           "unsorted_times"]},
            "author": "Left to Discover (built-in)", "licence": "MIT",
            "parents": parents or []}


# ---------------------------------------------------------------------------
# Data
# ---------------------------------------------------------------------------

def load_curve(tic, cache):
    report = json.loads((STUDY / f"tic-{tic}.json").read_text(encoding="utf-8"))
    pieces = []
    for observation in report["observations"]:
        payload = archive.product_bytes(observation, tic, cache)
        if archive.digest(payload) != observation["sha256"]:
            raise ValueError(f"{tic}: FITS does not match the pinned digest")
        raw, _ = science.read_product(payload, tic, observation["sector"], observation["pipeline"])
        pieces.append(raw)
    return np.concatenate(pieces), report


def scatter(raw):
    usable = folded.quality_mask(raw)
    flux = raw[usable, 1]
    level = float(np.median(flux))
    normalized = flux / level if level else flux
    return float(1.4826 * np.median(np.abs(normalized - np.median(normalized))))


def noise_curve(sigma, seed):
    rng = np.random.default_rng(seed)
    time = np.concatenate([np.arange(k * 29.0, k * 29.0 + SECTOR_DAYS, CADENCE) for k in range(2)])
    flux = 1 + rng.normal(0, sigma, time.size)
    return np.column_stack((time, flux, np.full(time.size, sigma), np.zeros(time.size, dtype=int)))


def build_manifest(curves, sigma):
    """Targets, nulls and injections, all declared development."""
    targets = []
    for tic, (raw, report) in curves.items():
        targets.append({"tic": tic, "cohort": "eclipsing_binary",
                        "observations": [{"uri": item["uri"], "sha256": item["sha256"],
                                          "sector": item["sector"]} for item in report["observations"]],
                        "truth": {"period_days": report["signal"]["period_days"],
                                  "label": "catalogued binary"}})
    for index in range(NULL_COUNT):
        targets.append({"tic": -1000 - index, "cohort": "noise_control",
                        "observations": [{"uri": f"null:{index}", "sha256": "0" * 64, "sector": 1}],
                        "truth": None})
    for index, (period, duration, depth, band) in enumerate(INJECTION_GRID):
        for repeat in range(3):
            tic = -2000 - index * 10 - repeat
            targets.append({"tic": tic, "cohort": "injection",
                            "observations": [{"uri": f"inject:{index}:{repeat}", "sha256": "0" * 64,
                                              "sector": 1}],
                            "truth": {"period_days": period, "depth": depth, "band": band}})
    return benchmark.build(targets, SALT, VERSION, force_split="development",
                           notes="Three committed control binaries, white noise controls and injections.",
                           limitations=["All three real targets are eclipsing binaries, so no known-planet recovery is measured.",
                                        "White-noise controls are optimistic about correlated stellar variability.",
                                        "Every target is development, so none can be reused as held-out evidence."])


def injection_curve(index, repeat, sigma, period, duration, depth):
    base = noise_curve(sigma, 5000 + index * 10 + repeat)
    epoch = float(base[0, 0] + 1.5)
    return benchmark.inject(base, period, epoch, duration, depth)


# ---------------------------------------------------------------------------
# Evaluation
# ---------------------------------------------------------------------------

def evaluate(run, curves, sigma, split="development"):
    """Threshold from the nulls, then recovery on the injections, with cost."""
    nulls, null_statistics = [], []
    for index in range(NULL_COUNT):
        curve = noise_curve(sigma, 1000 + index)
        cost = benchmark.Cost()
        output = run(curve)
        nulls.append({**output, "cost": cost.stop()})
        if output["statistic"] is not None:
            null_statistics.append(output["statistic"])
    threshold = benchmark.threshold_at_false_alarm(null_statistics, TARGET_FALSE_ALARM)

    outputs, truths, by_band = [], [], {}
    for index, (period, duration, depth, band) in enumerate(INJECTION_GRID):
        for repeat in range(3):
            curve = injection_curve(index, repeat, sigma, period, duration, depth)
            output = run(curve)
            outputs.append(output)
            truths.append({"period_days": period})
            matched = (output["statistic"] is not None and output["statistic"] >= threshold
                       and output["depth"] and output["depth"] > 0
                       and output["period_days"] is not None
                       and abs(output["period_days"] / period - 1) <= benchmark.PERIOD_MATCH_FRACTION)
            by_band.setdefault(band, []).append(bool(matched))

    scored = benchmark.score(outputs, truths, nulls, TARGET_FALSE_ALARM)
    known = []
    for tic, (raw, report) in curves.items():
        output = run(raw)
        truth = report["signal"]["period_days"]
        known.append({"tic": tic, "catalogued_period_days": truth,
                      "found_period_days": output["period_days"], "status": output["status"],
                      "statistic": output["statistic"],
                      "matched": bool(output["period_days"] is not None
                                      and abs(output["period_days"] / truth - 1)
                                      <= benchmark.PERIOD_MATCH_FRACTION)})
    seconds = sum(item["cost"]["seconds"] for item in nulls) / max(1, len(nulls))
    return {"threshold": threshold, "nulls": nulls, "scored": scored,
            "by_band": {key: {"recovered": sum(values), "trials": len(values)}
                        for key, values in by_band.items()},
            "known": known, "seconds_per_target": round(seconds, 3)}


def result_for(manifest, evaluation, band=None):
    scored = evaluation["scored"]
    recovery, interval = scored.recovery, None
    if band is not None:
        counts = evaluation["by_band"][band]
        recovery = counts["recovered"] / counts["trials"]
        interval = benchmark.wilson(counts["recovered"], counts["trials"])
    else:
        interval = scored.summary()["recovery_interval_95"]
    return {"manifest_sha256": manifest["manifest_sha256"], "split": "development",
            "cohort": "injection",
            "stratum": {"period_band_days": band} if band else {},
            "status": "ok", "threshold": evaluation["threshold"],
            "recovery": recovery, "recovery_interval_95": interval,
            "false_alarm_rate": scored.false_alarm_rate,
            "trials": scored.trials,
            "cost": {"seconds": evaluation["seconds_per_target"], "peak_memory_mb": None,
                     "memory_note": "per-target wall time, measured in this run"},
            "limitations": ["Development cohort only; no held-out evaluation.",
                            "Injection recovery on white-noise curves, so optimistic.",
                            "Three real targets, all eclipsing binaries."]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", type=Path, default=Path("control-fits"))
    parser.add_argument("--registry", type=Path, default=Path(".registry"))
    parser.add_argument("--output", type=Path, default=Path("docs/research/registry-experiment.json"))
    arguments = parser.parse_args()

    curves = {tic: load_curve(tic, arguments.cache) for tic in TICS}
    sigma = float(np.median([scatter(raw) for raw, _ in curves.values()]))
    manifest, labels = build_manifest(curves, sigma)
    benchmark.validate(manifest, labels)

    store = registry.Registry(arguments.registry)
    hypotheses = {
        "reference-bls": "A box least-squares depth signal-to-noise search recovers "
                         "periodic transits at this precision.",
        "folded-chi2": "A binned folded chi-square reduction with an independent "
                       "detrending and grid recovers the same periodic transits.",
    }
    for method_id, hypothesis in hypotheses.items():
        store.register(method_record(method_id, hypothesis))

    store.record_limitation({
        "limitation_id": "folded-chi2-grid-cap", "method_id": "folded-chi2",
        "applies_when": {"period_days": {"above": 7.0}},
        "statement": "The trial grid is capped at 3000 periods, so it is coarser than the "
                     "ideal spacing at long periods and can miss narrow transits there.",
        "measured": {"source": "docs/phase0/implementation-report.md", "effect": "lower sensitivity"},
        "severity": "rejects_true_positive"})
    store.record_limitation({
        "limitation_id": "reference-bls-post-detrending-injection", "method_id": "reference-bls",
        "applies_when": {"stage": "injection"},
        "statement": "The in-pipeline injection is applied after detrending, so it cannot "
                     "measure the sensitivity lost to the filter.",
        "measured": {"source": "ltd/science.py", "effect": "optimistic completeness"},
        "severity": "degrades_precision"})
    store.record_failure({
        "attempt_id": "inject-into-real-lightcurves",
        "method_id": "folded-chi2",
        "proposal": "Measure recovery by injecting transits into the real control light curves.",
        "measured": {"recovery": 0.0, "note": "statistic identical before and after injection"},
        "explanation": "The search returned the planet or binary already present in the curve, "
                       "so the recovery fraction measured the pre-existing signal.",
        "explanation_status": "measured",
        "worth_repeating_when": "The pre-existing signal is modelled and subtracted first."})

    record = {"schema": "ltd.registry-experiment/v1", "version": VERSION,
              "manifest_sha256": manifest["manifest_sha256"],
              "noise_ppm": round(sigma * 1e6, 1),
              "target_false_alarm": TARGET_FALSE_ALARM,
              "methods": {}, "pareto": None, "comparison": None}
    evaluations = {}
    for method_id, run in DETECTORS.items():
        started = time.perf_counter()
        evaluation = evaluate(run, curves, sigma)
        evaluations[method_id] = evaluation
        method = method_record(method_id, hypotheses[method_id])
        store.record_result(method, result_for(manifest, evaluation))
        for band in ("short", "medium", "long"):
            store.record_result(method, result_for(manifest, evaluation, band))
        record["methods"][method_id] = {
            "threshold": evaluation["threshold"],
            "recovery": evaluation["scored"].recovery,
            "recovery_interval_95": evaluation["scored"].summary()["recovery_interval_95"],
            "false_alarm_rate": evaluation["scored"].false_alarm_rate,
            "by_band": evaluation["by_band"],
            "known": evaluation["known"],
            "seconds_per_target": evaluation["seconds_per_target"],
            "wall_seconds": round(time.perf_counter() - started, 2)}
        print(method_id, record["methods"][method_id]["recovery"],
              record["methods"][method_id]["by_band"], flush=True)

    entries = [store.entry(method_id, "1.0.0") for method_id in DETECTORS]
    record["pareto"] = registry.pareto(entries)
    record["comparison"] = registry.compare(entries, manifest["manifest_sha256"])
    record["lineage"] = {method_id: store.lineage(method_id, "1.0.0") for method_id in DETECTORS}
    record["query_search_family"] = [entry["method"]["method_id"]
                                     for entry in store.query(family="search")]

    arguments.output.parent.mkdir(parents=True, exist_ok=True)
    arguments.output.write_text(json.dumps(record, indent=1, sort_keys=True, allow_nan=False) + "\n",
                                encoding="utf-8")
    print("comparison:", record["comparison"]["reading"])
    print("wrote", arguments.output)
    return 0


if __name__ == "__main__":
    sys.exit(main())
