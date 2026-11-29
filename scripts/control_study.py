"""Freeze catalog-selected controls, then score the baseline without catalog vetoes."""

import argparse
import hashlib
import json
from pathlib import Path

from ltd import archive, science
from ltd.store import canonical


SECTORS = (1, 2)
PERIOD_RANGES = ((0.5, 2.5), (2.5, 5), (5, 8))
PER_STRATUM = 2
SNR_GRID = (6, 8, 10, 12)
SALT = "ltd-control-study-1"
PILOT_TICS = {261136679, 53841444, 140659172, 51910111, 167601498, 259861569, 303911833, 389750989}
PLANET_COLUMNS = ("tic_id", "pl_name", "pl_orbper", "pl_tranmid", "pl_trandur", "pl_tranmid_systemref")
PLANET_QUERY = (f"select {','.join(PLANET_COLUMNS)} from pscomppars where tran_flag=1 "
                "and pl_orbper>=0.5 and pl_orbper<8 and tic_id is not null and pl_tranmid is not null")


def rank(tic):
    return hashlib.sha256(f"{SALT}|{tic}".encode()).hexdigest()


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2, allow_nan=False) + "\n", encoding="utf-8")


def prepare(cache):
    cache.mkdir(parents=True, exist_ok=True)
    planets, nasa_hash = archive.tap(archive.NASA, PLANET_QUERY, set(PLANET_COLUMNS))
    eb_path = cache / "tess-ebs-v1.csv"
    eb_data = eb_path.read_bytes() if eb_path.is_file() else archive.fetch(archive.EB)
    binaries = archive.csv_rows(eb_data, {"tess_id", "signal_id", "period", "bjd0", "sectors"})
    archive.cached_write(eb_path, eb_data)
    products = {}
    manifests = {}
    for sector in SECTORS:
        inventory = archive.sector_products(sector)
        sample = next(iter(inventory.values()))
        manifests[sector] = {"url": sample["manifest"], "sha256": sample["manifest_sha256"]}
        for tic, record in inventory.items():
            products.setdefault(tic, []).append(record)

    candidates = {"planet": [], "binary": []}
    any_planet_host = {int(row["tic_id"].removeprefix("TIC ")) for row in planets}
    any_binary_host = {int(row["tess_id"]) for row in binaries}
    planet_counts = {}
    for row in planets:
        tic = int(row["tic_id"].removeprefix("TIC "))
        planet_counts[tic] = planet_counts.get(tic, 0) + 1
    for row in planets:
        tic = int(row["tic_id"].removeprefix("TIC "))
        scale = row["pl_tranmid_systemref"].upper()
        epoch = float(row["pl_tranmid"]) - science.BTJD
        if (tic in products and tic not in any_binary_host and planet_counts[tic] == 1
                and "BJD" in scale and "TDB" in scale and -10000 < epoch < 10000):
            candidates["planet"].append({"tic": tic, "label": row["pl_name"], "epoch_btjd": epoch,
                                         "period_days": float(row["pl_orbper"]), "catalog_row": row})
    for row in binaries:
        tic = int(row["tess_id"])
        observed = {int(sector) for sector in row["sectors"].split(",") if sector.strip()}
        if (tic in products and tic not in any_planet_host and row["signal_id"] == "1"
                and observed.intersection(SECTORS) and row["period"] and row["bjd0"]):
            candidates["binary"].append({"tic": tic, "label": f"TESS EB {tic}", "epoch_btjd": float(row["bjd0"]),
                                          "period_days": float(row["period"]), "catalog_row": row})

    selected = []
    counts = {}
    for kind, rows in candidates.items():
        for low, high in PERIOD_RANGES:
            eligible = sorted((row for row in rows if row["tic"] not in PILOT_TICS
                               and low <= row["period_days"] < high), key=lambda row: rank(row["tic"]))
            stratum = f"{kind}/{low:g}-{high:g}"
            counts[stratum] = len(eligible)
            if len(eligible) < PER_STRATUM:
                raise ValueError(f"Only {len(eligible)} eligible targets in {stratum}")
            for row in eligible[:PER_STRATUM]:
                selected.append({**row, "kind": kind, "stratum": stratum, "observations": products[row["tic"]]})
    return {"study": SALT, "frozen_at": archive.now_iso(), "period_ranges_days": PERIOD_RANGES,
            "selected_per_stratum": PER_STRATUM, "eligible_counts": counts, "pilot_tics_excluded": sorted(PILOT_TICS),
            "screen": {"snr_grid": SNR_GRID, "min_events": science.MIN_EVENTS, "period_relative_tolerance": 0.015,
                       "planet_phase_tolerance_days": 0.12, "detrend_mode": "replay", "catalogs_in_search": False},
            "sources": {"manifest": manifests, "nasa": {"url": archive.NASA, "query": PLANET_QUERY, "sha256": nasa_hash},
                        "binary": {"url": archive.EB, "sha256": archive.digest(eb_data)}}, "targets": selected}


def score(plan, cache, output):
    screen = plan["screen"]
    blank_catalogs = {kind: {"status": "withheld", "rows": []} for kind in ("confirmed", "toi", "eb", "exofop", "gaia")}
    measured = []
    for target in plan["targets"]:
        report, _ = science.analyze({**target, "program": "periodic"}, cache, mode=screen["detrend_mode"],
                                    catalog_snapshot=blank_catalogs)
        signal = report["signal"]
        diagnostics = report["diagnostics"]
        period_ratio = signal["period_days"] / target["period_days"]
        phase_offset = abs(float(science.phase(signal["epoch_btjd"], target["period_days"], target["epoch_btjd"])))
        direct_match = abs(period_ratio - 1) <= screen["period_relative_tolerance"]
        recovered = direct_match and phase_offset <= screen["planet_phase_tolerance_days"]
        gates = {}
        for snr in screen["snr_grid"]:
            disposition = science.classify(signal, diagnostics, [], min_snr=snr, min_events=screen["min_events"])
            gates[str(snr)] = "below_screen" if disposition == "no_significant_signal" else disposition
        write_json(output / f"tic-{target['tic']}.json", report)
        measured.append({"tic": target["tic"], "stratum": target["stratum"], "label": target["label"], "kind": target["kind"],
                         "catalog_period_days": target["period_days"], "recovered_period_days": signal["period_days"],
                         "phase_offset_days_at_peak": phase_offset, "ratio_to_catalog_period": period_ratio,
                         "direct_ephemeris_match": recovered, "snr": signal["snr"], "events": diagnostics["events"],
                         "screen_by_snr": gates})
        print(target["tic"], target["kind"], gates[str(science.MIN_SNR)], flush=True)

    summary = {}
    for snr in screen["snr_grid"]:
        positives = [row for row in measured if row["kind"] == "planet"]
        negatives = [row for row in measured if row["kind"] == "binary"]
        summary[str(snr)] = {
            "planets_total": len(positives), "binaries_total": len(negatives),
            "planet_ephemerides_passing": sum(row["direct_ephemeris_match"] and row["screen_by_snr"][str(snr)] == "transit_like_signal" for row in positives),
            "binary_targets_passing": sum(row["screen_by_snr"][str(snr)] == "transit_like_signal" for row in negatives),
        }
    return {"study": plan["study"], "control_plan_sha256": archive.digest(canonical(plan)),
            "completed_at": archive.now_iso(), "screen_summary": summary, "measurements": measured}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("prepare", "score"))
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--cache", type=Path, required=True)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if args.action == "prepare":
        if args.plan.exists():
            parser.error("The control plan already exists")
        plan = prepare(args.cache)
        write_json(args.plan, plan)
        print(len(plan["targets"]), "targets frozen", archive.digest(canonical(plan)))
    else:
        if not args.output:
            parser.error("--output is required when scoring")
        plan = json.loads(args.plan.read_text(encoding="utf-8"))
        write_json(args.output / "summary.json", score(plan, args.cache, args.output))


if __name__ == "__main__":
    main()
