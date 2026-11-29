"""Re-examine archived signals against the adaptive search policy.

Two questions, asked separately and answered with measurements:

1. **Was the old 14-day ceiling binding?** For each archived periodic report, how
   much period range did the fixed grid actually cover, and how far was the
   selected peak from that edge?
2. **Does the peak survive when the range is derived from the observations
   instead of from a constant?** A peak that moves when the grid changes was a
   grid artifact. A peak that stays is a property of the photometry, which is a
   different and stronger statement.

The archived reports are read, never modified. This script writes a new record.

Usage:
    python scripts/boundary_recheck.py --cache .boundary-cache --output docs/research/boundary-recheck.json
"""

import argparse
import json
import sys
from pathlib import Path

import numpy as np

from ltd import archive, science, searchspace

STUDY = Path(__file__).resolve().parent.parent / "ltd" / "data" / "control-study"
# The archived reports that are actually in the repository. The exploratory leads
# from docs/pilot.md (TIC 51910111 and others) are not, and the script reports
# that rather than pretending to re-examine them.
TARGETS = (118327550, 147131974, 155540827, 201248411, 231663901, 231670397,
           231702397, 279569718, 299799658, 307490686, 309146836, 358108063)
PILOT_LEADS = (51910111, 167601498, 259861569, 303911833, 389750989, 261136679)
BUDGETS = (18000, 60000)


def archived_report(tic):
    return json.loads((STUDY / f"tic-{tic}.json").read_text(encoding="utf-8"))


def observations_for(tic):
    """Prefer the frozen control-study record; fall back to the pilot's own URIs."""
    path = STUDY / f"tic-{tic}.json"
    if path.exists():
        report = json.loads(path.read_text(encoding="utf-8"))
        return [{key: item[key] for key in ("uri", "name", "sha256", "sector", "pipeline")}
                for item in report["observations"]], report
    return None, None


def load(tic, cache):
    observations, report = observations_for(tic)
    if observations is None:
        return None, None
    pieces = []
    for observation in observations:
        payload = archive.product_bytes(observation, tic, cache)
        if archive.digest(payload) != observation["sha256"]:
            raise ValueError(f"{tic}: FITS does not match the pinned digest")
        raw, _ = science.read_product(payload, tic, observation["sector"], observation["pipeline"])
        pieces.append(raw)
    merged = np.concatenate(pieces)
    return merged[np.argsort(merged[:, 0])], report


def run(raw, policy, budget):
    processed = science.preprocess(raw, 0.9)
    time, flux, error = processed.T
    signal, stats, _ = science.distribution(time, flux, error, np.ones(len(time)), draws=0,
                                            policy=policy, trial_budget=budget)
    return {
        "policy": policy, "trial_budget": budget,
        "period_days": signal["period_days"], "duration_days": signal["duration_days"],
        "depth_ppm": round(signal["depth"] * 1e6, 1), "snr": round(signal["snr"], 3),
        "events": stats["events"],
        "searched_days": stats["search"]["searched_days"],
        "resolution_ratio": stats["search"]["resolution_ratio"],
        "uncovered": stats["search"]["uncovered"],
        "at_boundary": stats["period_boundary"]["at_boundary"],
        "boundary_edge": stats["period_boundary"]["edge"],
        "harmonic_ambiguous": stats["harmonic_ambiguity"].get("ambiguous"),
        "harmonic_ratio": (stats["harmonic_ambiguity"].get("strongest") or {}).get("ratio"),
        "instrumental": stats["instrumental_period"]["suspect"],
        "instrumental_label": (stats["instrumental_period"]["nearest"] or {}).get("label"),
        "red_noise_ratio": stats["red_noise"].get("red_noise_ratio"),
        "lag1": stats["red_noise"].get("lag1")}


def classify_change(legacy, adaptive):
    """Did the peak move when the grid changed, and by how much?"""
    a, b = legacy["period_days"], adaptive["period_days"]
    if a is None or b is None:
        return {"status": "no_peak"}
    ratio = b / a
    if abs(ratio - 1) <= 0.015:
        return {"status": "stable", "ratio": round(ratio, 6)}
    harmonic = min((0.5, 1 / 3, 2.0, 3.0), key=lambda value: abs(ratio / value - 1))
    if abs(ratio / harmonic - 1) <= 0.02:
        return {"status": "harmonic_shift", "ratio": round(ratio, 6), "harmonic": harmonic}
    return {"status": "moved", "ratio": round(ratio, 6)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", type=Path, default=Path(".boundary-cache"))
    parser.add_argument("--output", type=Path, default=Path("docs/research/boundary-recheck.json"))
    arguments = parser.parse_args()

    record = {"schema": "ltd.boundary-recheck/v1",
              "question": ("Was the 14-day ceiling binding, and does the peak survive a "
                           "search range derived from the observations?"),
              "note": ("Archived reports are read, never modified. A peak that moves when "
                       "the grid changes was a grid artifact."),
              "targets": {}, "skipped": []}
    for tic in PILOT_LEADS:
        # Stated explicitly: the evidence for these is not in this repository, so
        # the boundary question cannot be answered for them from committed data.
        record["skipped"].append({
            "tic": tic,
            "reason": "the exploratory report and its photometry are not in this repository",
            "consequence": ("the 14-day-ceiling hypothesis for these leads cannot be tested "
                            "from committed evidence; it needs the pilot snapshot or a fresh "
                            "download of the same sectors")})
    for tic in TARGETS:
        raw, archived = load(tic, arguments.cache)
        if raw is None:
            record["skipped"].append({"tic": tic, "reason": "no archived observations in the repository"})
            continue
        entry = {"archived_classification": archived.get("classification"),
                 "archived_period_days": archived["signal"]["period_days"],
                 "archived_searched_days": (archived["diagnostics"].get("period_boundary") or {}).get("searched_days"),
                 "runs": {}}
        for policy in (searchspace.LEGACY_POLICY, searchspace.POLICY_VERSION):
            for budget in (BUDGETS if policy == searchspace.POLICY_VERSION else (18000,)):
                key = f"{policy}@{budget}"
                entry["runs"][key] = run(raw, policy, budget)
        legacy = entry["runs"][f"{searchspace.LEGACY_POLICY}@18000"]
        for budget in BUDGETS:
            adaptive = entry["runs"][f"{searchspace.POLICY_VERSION}@{budget}"]
            adaptive["change_from_legacy"] = classify_change(legacy, adaptive)
        record["targets"][str(tic)] = entry
        print(tic, entry["archived_period_days"],
              {key: (round(run["period_days"], 4), run["at_boundary"], run["instrumental"])
               for key, run in entry["runs"].items()}, flush=True)

    arguments.output.parent.mkdir(parents=True, exist_ok=True)
    arguments.output.write_text(json.dumps(record, indent=1, sort_keys=True, allow_nan=False) + "\n",
                                encoding="utf-8")
    print("wrote", arguments.output)
    return 0


if __name__ == "__main__":
    sys.exit(main())
