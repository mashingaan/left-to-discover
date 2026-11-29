"""Measure what the adaptive search policy changes on real archived photometry.

Reads the three control FITS files committed to the repository, so the run needs
no network and no download. Reports, per target and per policy: the selected
period, the searched interval, whether the peak is at an edge, whether it sits on
a spacecraft periodicity, and the measured red-noise ratio.

Usage:
    python scripts/searchspace_probe.py --cache control-fits --output docs/research/searchspace-probe.json
"""

import argparse
import json
import sys
import time
from pathlib import Path

import numpy as np

from ltd import archive, science, searchspace

REPORT = Path(__file__).resolve().parent.parent / "ltd" / "data" / "control-study"
TARGETS = (147131974, 279569718, 307490686)


def observation_for(tic):
    """The pinned observation record, straight from the archived report."""
    report = json.loads((REPORT / f"tic-{tic}.json").read_text(encoding="utf-8"))
    return report["observations"], report


def load_raw(tic, cache):
    observations, report = observation_for(tic)
    pieces = []
    for observation in observations:
        payload = archive.product_bytes(observation, tic, cache)
        checksum = archive.digest(payload)
        if checksum != observation["sha256"]:
            raise ValueError(f"{tic}: FITS does not match the pinned digest")
        raw, _ = science.read_product(payload, tic, observation["sector"], observation["pipeline"])
        pieces.append(raw)
    return np.concatenate(pieces), report


def analyse(raw, policy, budget):
    processed = science.preprocess(raw, 0.9)
    time, flux, error = processed.T
    signal, stats, spectrum = science.distribution(
        time, flux, error, np.ones(len(time)), draws=0,
        policy=policy, trial_budget=budget)
    return {
        "policy": policy,
        "period_days": signal["period_days"],
        "duration_days": signal["duration_days"],
        "depth_ppm": signal["depth"] * 1e6,
        "snr": signal["snr"],
        "events": stats["events"],
        "searched_days": stats["search"]["searched_days"],
        "resolution_ratio": stats["search"]["resolution_ratio"],
        "at_boundary": stats["period_boundary"]["at_boundary"],
        "boundary_edge": stats["period_boundary"]["edge"],
        "harmonic_ambiguous": stats["harmonic_ambiguity"].get("ambiguous"),
        "harmonic_strongest": (stats["harmonic_ambiguity"].get("strongest") or {}).get("ratio"),
        "instrumental": stats["instrumental_period"]["suspect"],
        "instrumental_label": (stats["instrumental_period"]["nearest"] or {}).get("label"),
        "red_noise_ratio": stats["red_noise"].get("red_noise_ratio"),
        "lag1": stats["red_noise"].get("lag1"),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", type=Path, default=Path("control-fits"))
    parser.add_argument("--output", type=Path, default=Path("docs/research/searchspace-probe.json"))
    arguments = parser.parse_args()

    record = {"schema": "ltd.searchspace-probe/v1",
              "policies": [searchspace.LEGACY_POLICY, searchspace.POLICY_VERSION],
              "trial_budget": searchspace.LEGACY_TRIAL_BUDGET,
              "detrend_days": 0.9,
              "targets": {}}
    for tic in TARGETS:
        raw, archived = load_raw(tic, arguments.cache)
        entry = {"catalogued_period_days": archived["signal"]["period_days"],
                 "archived_classification": archived["classification"],
                 "archived_searched_days": (archived["diagnostics"].get("period_boundary") or {}).get("searched_days"),
                 "runs": {}}
        for policy in record["policies"]:
            started = time.perf_counter()
            entry["runs"][policy] = analyse(raw, policy, record["trial_budget"])
            entry["runs"][policy]["seconds"] = round(time.perf_counter() - started, 3)
        record["targets"][str(tic)] = entry
        print(tic, {policy: (round(run["period_days"], 4), run["at_boundary"],
                             run["instrumental"], run["red_noise_ratio"])
                    for policy, run in entry["runs"].items()}, flush=True)

    arguments.output.parent.mkdir(parents=True, exist_ok=True)
    arguments.output.write_text(json.dumps(record, indent=1, sort_keys=True, allow_nan=False) + "\n",
                                encoding="utf-8")
    print("wrote", arguments.output)
    return 0


if __name__ == "__main__":
    sys.exit(main())
