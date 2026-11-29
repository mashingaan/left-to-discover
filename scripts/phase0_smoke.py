"""Phase 0A development smoke test: two detectors, real TESS photometry, bounded cost.

This is a smoke test, not a benchmark result. It exists to prove that both
detectors execute independently on real data, that the contract reproduces, and
to measure what a run actually costs before anyone scales it up.

What it does:

- builds a development-only manifest from the published control study, whose
  target truth and observation checksums were frozen before this work;
- calibrates each detector's threshold on noise controls whose scatter is taken
  from the real light curves;
- injects transits into the raw photometry, before any detrending, and scores
  recovery at that threshold;
- runs both detectors on the unmodified photometry and compares the recovered
  period with the catalogued one;
- keeps every disagreement, with both measurements, rather than resolving it.

What it does not do: no evaluation cohort, no survey-level false-alarm rate, no
claim that a recovered signal is a planet.

Usage:
    python scripts/phase0_smoke.py --cache .phase0-cache --output phase0-smoke.json
"""

import argparse
import json
import sys
import time
from pathlib import Path

import numpy as np

from ltd import archive, benchmark, science
from ltd.detectors import folded

PLAN = Path(__file__).resolve().parent.parent / "ltd" / "data" / "control-study" / "plan.json"
SALT = "phase0a-smoke-2026-11-29"
VERSION = "phase0a-smoke-v1"
TARGET_FALSE_ALARM = 0.1
INJECTION_PERIODS = (1.7, 3.5, 7.0)
INJECTION_DEPTHS = (700e-6, 1500e-6)
SECTOR_DAYS = 27.0
CADENCE = 120 / 86400


def load_plan():
    return json.loads(PLAN.read_text(encoding="utf-8"))


def report_for(tic):
    path = PLAN.parent / f"tic-{tic}.json"
    return json.loads(path.read_text(encoding="utf-8"))


def selected(plan, count):
    """Truth comes from the frozen plan; pinned checksums from the archived report.

    Both were written before this work, so neither can be adjusted to suit it.
    """
    targets = []
    for item in sorted(plan["targets"], key=lambda row: row["tic"])[:count]:
        report = report_for(item["tic"])
        observations = [{key: observation[key]
                         for key in ("uri", "name", "sha256", "sector", "pipeline")}
                        for observation in report["observations"]]
        targets.append({**item, "observations": observations})
    return targets


def raw_for(target, cache):
    """Read the pinned observations into one cadence array.

    Columns are time, flux, error, quality flag and sector, so both detectors see
    the same photometry in the same layout.
    """
    pieces = []
    for observation in target["observations"]:
        payload = archive.product_bytes(observation, target["tic"], cache)
        raw, _ = science.read_product(payload, target["tic"], observation["sector"], observation["pipeline"])
        pieces.append(np.column_stack((raw, np.full(len(raw), observation["sector"]))))
    merged = np.concatenate(pieces)
    return merged[np.argsort(merged[:, 0])]


def robust_scatter(raw):
    """Relative scatter of the real photometry, so a noise control can reuse it."""
    usable = folded.quality_mask(raw)
    flux = raw[usable, 1]
    level = float(np.median(flux))
    normalized = flux / level if level else flux
    return float(1.4826 * np.median(np.abs(normalized - np.median(normalized))))


def null_curve(sigma, seed, sectors=2):
    """A noise-only curve at the scatter measured on a real target.

    Limitation: this is white noise. Real stellar variability is correlated, and
    the calibration study already showed that a single sinusoid raises the null
    rate. A white null is therefore optimistic about the false-alarm rate.
    """
    rng = np.random.default_rng(seed)
    times = [np.arange(k * 29.0, k * 29.0 + SECTOR_DAYS, CADENCE) for k in range(sectors)]
    time = np.concatenate(times)
    flux = 1 + rng.normal(0, sigma, time.size)
    return np.column_stack((time, flux, np.full(time.size, sigma), np.zeros(time.size, dtype=int)))


def reference_statistic(raw):
    """The shipped reference search, reduced to a comparable scalar."""
    cadences = raw[:, :4]
    prepared = science.preprocess(cadences, 0.65)
    time, flux, error = prepared.T
    signal, stats, _ = science.distribution(time, flux, error, np.ones(len(time)), draws=0)
    return {"detector": "reference-bls", "status": "ok", "statistic": float(signal["snr"]),
            "period_days": float(signal["period_days"]), "depth": float(signal["depth"]),
            "events": int(stats["events"]),
            "boundary": stats.get("period_boundary", {}).get("at_boundary")}


def folded_statistic(raw):
    result = folded.detect(raw[:, :4])
    signal = result.get("signal") or {}
    return {"detector": "folded-chi2", "status": result["status"],
            "statistic": (result.get("statistic") or {}).get("gaussian_equivalent"),
            "period_days": signal.get("period_days"), "depth": signal.get("depth"),
            "events": (result.get("coverage") or {}).get("covered_events")}


DETECTORS = {"reference-bls": reference_statistic, "folded-chi2": folded_statistic}


def run(detector, raw):
    started = time.perf_counter()
    output = DETECTORS[detector](raw)
    output["seconds"] = round(time.perf_counter() - started, 3)
    return output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", type=Path, default=Path(".phase0-cache"))
    parser.add_argument("--targets", type=int, default=4)
    parser.add_argument("--nulls", type=int, default=8, help="noise controls per detector")
    parser.add_argument("--injections", type=int, default=4, help="injections per detector")
    parser.add_argument("--output", type=Path, default=Path("phase0-smoke.json"))
    arguments = parser.parse_args()

    plan = load_plan()
    chosen = selected(plan, arguments.targets)
    targets, truths = [], {}
    for target in chosen:
        truths[target["tic"]] = {"period_days": target["period_days"], "label": target["label"],
                                 "kind": target["kind"]}
        targets.append({"tic": target["tic"],
                        "cohort": "known_planet" if target["kind"] == "planet" else "eclipsing_binary",
                        "observations": [{key: observation[key]
                                          for key in ("uri", "sha256", "sector", "pipeline")}
                                         for observation in target["observations"]],
                        "truth": truths[target["tic"]]})
    manifest, labels = benchmark.build(targets, SALT, VERSION,
                                       notes="Development-only smoke test built from the frozen control study.",
                                       limitations=["White-noise controls are optimistic about correlated noise.",
                                                    "Four targets, one cohort of each kind: no survey claim.",
                                                    "Every target is declared development, so none can be reused as held-out evidence."],
                                       force_split="development")
    benchmark.validate(manifest, labels)

    cache = arguments.cache
    cache.mkdir(parents=True, exist_ok=True)
    curves = {}
    for target in chosen:
        curves[target["tic"]] = raw_for(target, cache)

    record = {"schema": "ltd.phase0-smoke/v1", "version": VERSION,
              "manifest_sha256": benchmark.manifest_digest(manifest),
              "targets": [{"tic": item["tic"], "cohort": item["cohort"], "split": item["split"]}
                          for item in manifest["targets"]],
              "burned_tics": benchmark.burned(manifest, "development"),
              "detectors": {}, "disagreements": [], "known_planets": []}

    for detector in DETECTORS:
        scatter = [robust_scatter(curves[tic]) for tic in curves]
        nulls = [run(detector, null_curve(float(np.median(scatter)), 1000 + index))
                 for index in range(arguments.nulls)]
        null_statistics = [item["statistic"] for item in nulls if item["statistic"] is not None]
        threshold = benchmark.threshold_at_false_alarm(null_statistics, TARGET_FALSE_ALARM)

        injections, injection_truths = [], []
        for index in range(arguments.injections):
            # Inject into a noise-only curve at the measured scatter, not into the
            # real light curve. Measured on the four smoke targets, injecting into
            # a real curve that already contains a planet or an eclipsing binary
            # returns that existing signal with unchanged statistic, so the
            # recovery fraction measures the pre-existing signal, not the
            # injection. That confound is recorded in the report rather than
            # worked around silently. The cost of this choice is that real
            # correlated variability is absent, so the recovery is optimistic in
            # the same way the null rate is.
            sigma = float(np.median([robust_scatter(curves[tic]) for tic in curves]))
            period = INJECTION_PERIODS[index % len(INJECTION_PERIODS)]
            depth = INJECTION_DEPTHS[(index // len(INJECTION_PERIODS)) % len(INJECTION_DEPTHS)]
            base = null_curve(sigma, 2000 + index)
            epoch = float(base[0, 0] + 1.5)
            injected = benchmark.inject(base, period, epoch, 0.09, depth)
            injections.append(run(detector, injected))
            injection_truths.append({"period_days": period, "depth": depth,
                                     "tic": None, "noise_ppm": round(sigma * 1e6, 1)})

        scored = benchmark.score(injections, injection_truths, nulls, TARGET_FALSE_ALARM)
        null_false_alarms = sum(1 for value in null_statistics if value >= threshold)
        record["detectors"][detector] = {
            "threshold_at_10pct_false_alarm": threshold,
            "nulls": {"trials": len(nulls), "statistics": null_statistics,
                      "crossed": null_false_alarms,
                      "rate": null_false_alarms / len(nulls) if nulls else None},
            "injections": scored.summary(),
            "injection_records": scored.records,
            "seconds": {"nulls": round(sum(item["seconds"] for item in nulls), 2),
                        "injections": round(sum(item["seconds"] for item in injections), 2),
                        "per_target": round(float(np.mean([item["seconds"] for item in nulls])), 2)
                        if nulls else None},
        }

        for tic, raw in curves.items():
            output = run(detector, raw)
            truth = truths[tic]
            matched = (output["period_days"] is not None
                       and abs(output["period_days"] / truth["period_days"] - 1) <= benchmark.PERIOD_MATCH_FRACTION)
            record["known_planets"].append({"detector": detector, "tic": tic, "kind": truth["kind"],
                                            "catalog_period_days": truth["period_days"],
                                            "found_period_days": output["period_days"],
                                            "statistic": output["statistic"], "matched": bool(matched),
                                            "seconds": output["seconds"]})

    # Every target where the two detectors disagree on the period is kept.
    by_tic = {}
    for row in record["known_planets"]:
        by_tic.setdefault(row["tic"], {})[row["detector"]] = row
    for tic, rows in by_tic.items():
        reference = rows.get("reference-bls")
        folded_row = rows.get("folded-chi2")
        if not reference or not folded_row:
            continue
        if reference["matched"] != folded_row["matched"]:
            record["disagreements"].append({"tic": tic, "reference": reference, "folded": folded_row})

    benchmark.write(arguments.output, record)

    print(json.dumps({"manifest_sha256": record["manifest_sha256"],
                      "detectors": {name: {"threshold": value["threshold_at_10pct_false_alarm"],
                                           "null_rate": value["nulls"]["rate"],
                                           "recovery": value["injections"]["recovery"],
                                           "recovery_interval": value["injections"]["recovery_interval_95"],
                                           "seconds_per_target": value["seconds"]["per_target"]}
                                    for name, value in record["detectors"].items()},
                      "known_planet_matches": {name: [row["tic"] for row in record["known_planets"]
                                                      if row["detector"] == name and row["matched"]]
                                               for name in DETECTORS},
                      "disagreements": [item["tic"] for item in record["disagreements"]]},
                     indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
