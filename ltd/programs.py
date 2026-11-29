"""Dispatch for the single shipped program and its trusted verifier."""

import re
from pathlib import Path

import numpy as np
import requests

from . import literature, methodology, science, searchspace, single_transit, timing
from .archive import product_bytes, qlp_product, sector_products
from .sandbox import MAX_CODE, SOURCE_ARTIFACT
from .store import add_task, entities, native_insert, timestamp

PROGRAM = "tess-exoplanets"
VARIANTS = ("periodic", "residual", single_transit.VARIANT, timing.VARIANT)
QUEUES = ("discovery", "replication", "false-positive", "disagreement", methodology.QUEUE)
SERIES = {"lightcurve.csv": "btjd,normalized_flux,error,sector\n",
          "periodogram.csv": "period_days,bls_snr\n",
          "folded.csv": "phase_days,normalized_flux,error\n"}
SINGLE_SERIES = {"lightcurve.csv": SERIES["lightcurve.csv"], "scan.csv": "btjd,box_score\n",
                 "event.csv": "event_offset_days,normalized_flux,error\n"}
TIMING_SERIES = {"lightcurve.csv": SERIES["lightcurve.csv"], "timing.csv": timing.CSV_HEADER + "\n"}
SOURCE_FILES = {SOURCE_ARTIFACT, *(name + ".txt" for name in science.SOURCE)}
SIGNAL_FIELDS = ("period_days", "epoch_btjd", "duration_days", "depth", "snr")


def required_series(variant):
    if variant == timing.VARIANT:
        return TIMING_SERIES
    return SINGLE_SERIES if variant == single_transit.VARIANT else SERIES


def validate_submission(task, report, artifacts, hashes):
    if task["program"] != PROGRAM:
        raise ValueError("Unsupported discovery program")
    if task["queue"] == methodology.QUEUE:
        return methodology.validate_submission(task, report, artifacts, hashes)
    assignment = task["assignment"]
    if (type(report.get("tic")) is not int or report["tic"] != assignment["tic"]
            or report.get("cohort") != assignment["cohort"] or report.get("program") != task["variant"]):
        raise ValueError("Report identity or cohort does not match this task")
    observations = report.get("observations")
    if not isinstance(observations, list) or any(not isinstance(item, dict) for item in observations):
        raise ValueError("Observation provenance is required")
    expected = [entry["uri"] for entry in assignment["observations"]]
    if [entry.get("uri") for entry in observations] != expected or any(
        not re.fullmatch("[0-9a-f]{64}", str(item.get("sha256"))) for item in observations
    ):
        raise ValueError("Report must list the assigned observations and their SHA-256 values")
    series = required_series(task["variant"])
    if not series.keys() <= artifacts.keys() or set(artifacts) - series.keys() - SOURCE_FILES:
        raise ValueError("Supply the required CSVs for this search and supported source attachments")
    if SOURCE_ARTIFACT in artifacts and len(artifacts[SOURCE_ARTIFACT].encode("utf-8")) > MAX_CODE:
        raise ValueError("Custom source exceeds 256 KiB")
    for name, prefix in series.items():
        data = artifacts[name][len(prefix):]
        if not artifacts[name].startswith(prefix) or (not data and name != "timing.csv") or not re.fullmatch(r"[0-9eE.,+\-\r\n]*", data):
            raise ValueError(f"Invalid numeric artifact {name}")
    report_hashes = report.get("artifact_hashes")
    if not isinstance(report_hashes, dict) or any(checksum != report_hashes.get(name) for name, checksum in hashes.items()):
        raise ValueError("Artifact hash mismatch")
    signal = report.get("signal")
    if not isinstance(signal, dict) or not all(key in signal for key in SIGNAL_FIELDS):
        raise ValueError("Signal parameters must be numeric")
    if any(type(signal[key]) not in (int, float) or not -1e7 <= signal[key] <= 1e7 for key in SIGNAL_FIELDS[1:]):
        raise ValueError("Signal parameters must be finite measurements")
    period = signal["period_days"]
    timed = task["variant"] == timing.VARIANT
    period_low, period_high = (0.25, 366) if timed else (0.5, 14)
    period_ok = (period is None if task["variant"] == single_transit.VARIANT else
                 type(period) in (int, float) and period_low <= period <= period_high)
    max_duration = 0.676 if timed else 0.5
    if not (period_ok and 0 < signal["duration_days"] < max_duration
            and 0 <= signal["depth"] <= 1 and 0 <= signal["snr"] <= 1e7):
        raise ValueError("Signal parameters fall outside this program")
    if not all(isinstance(report.get(key), dict) for key in ("runtime", "source_sha256", "diagnostics", "catalogs")):
        raise ValueError("Dependency versions, code provenance, diagnostics and catalog results are required")
    outcomes = timing.OUTCOMES if timed else {
        "no_significant_signal", "catalogued_false_positive", "previously_known_signal",
        "false_positive_review", "transit_like_signal", science.CATALOGUE_UNAVAILABLE
    }
    if report.get("classification") not in outcomes:
        raise ValueError("Unknown analysis classification")
    if timed:
        if report.get("timing_seed") != assignment["timing_seed"]:
            raise ValueError("Timing report must pin the assignment's seed ephemeris")
        timing.validate_events(report)
    summary = {"cohort": report["cohort"], "variant": task["variant"],
               "signal": {key: signal[key] for key in SIGNAL_FIELDS}}
    if "literature_leads" in report:
        summary["literature_leads"] = literature.citation_leads(report["literature_leads"])
    return summary


def import_tess(store, sectors, targets, cache, variant="periodic", cohort="exploration", pipeline="SPOC", timing_seed=None):
    sectors = sorted(set(sectors))
    if len(sectors) > 12:
        raise ValueError("Use at most twelve TESS sectors per task")
    if not targets or not sectors or variant not in VARIANTS:
        raise ValueError("Supply TICs, sectors, and a supported search")
    if variant == timing.VARIANT:
        if len(set(targets)) != 1:
            raise ValueError("A timing ephemeris applies to one target")
        timing.validate_seed(timing_seed)
    elif timing_seed is not None:
        raise ValueError("Supply a timing ephemeris with --variant transit-timing")
    inventory = [sector_products(sector) for sector in sectors] if pipeline == "SPOC" else []
    prepared = []
    for tic in sorted(set(targets)):
        products = [records[tic] for records in inventory if tic in records]
        if pipeline == "QLP":
            for sector in sectors:
                product = qlp_product(sector, tic)
                try:
                    product_bytes(product, tic, cache)
                except requests.HTTPError as error:
                    if error.response.status_code == 404:
                        continue
                    raise
                products.append(product)
        if not products:
            raise ValueError(f"TIC {tic} has no matching {pipeline} light curve in the supplied sectors")
        first = products[0]
        payload = product_bytes(first, tic, cache)
        raw, meta = science.read_product(payload, tic, first["sector"], first["pipeline"])
        meta["catalog_id"] = str(tic)
        meta["catalog"] = "TIC"
        meta["first_btjd"] = float(min(v for v in raw[:, 0] if science.number(v) is not None))
        meta["scheduling_photometry"] = scheduling_photometry(raw)
        prepared.append((tic, products, meta))
    result = []
    with store.write() as conn:
        for tic, products, meta in prepared:
            entity_id = f"tic-{tic}"
            entity = native_insert(conn, entities).values(id=entity_id, kind="star", label=f"TIC {tic}",
                                                          metadata_json=meta, created=timestamp())
            conn.execute(entity.on_conflict_do_nothing(index_elements=[entities.c.id]))
            assignment = {"tic": tic, "observations": products, "cohort": cohort}
            if timing_seed is not None:
                assignment["timing_seed"] = timing_seed
            priority = target_priority(meta, products, variant)
            result.append(add_task(conn, entity_id, PROGRAM, variant, "discovery", assignment, priority))
    return result


def scheduling_photometry(raw):
    valid = np.isfinite(raw[:, :4]).all(axis=1) & (raw[:, 3] == 0) & (raw[:, 1] > 0) & (raw[:, 2] > 0)
    time, flux = raw[valid, :2].T
    if len(time) < 50:
        return None
    delta = np.diff(time)
    cadence = np.median(delta)
    if cadence <= 0:
        return None
    adjacent = (delta > 0) & (delta <= 1.2 * cadence)
    if np.count_nonzero(adjacent) < 30:
        return None
    differences = np.diff(flux)[adjacent] / np.median(flux)
    scatter = np.median(np.abs(differences - np.median(differences))) * 1.4826 / np.sqrt(2)
    return {"adjacent_pair_noise_ppm": float(scatter * 1e6),
            "cadence_minutes": float(cadence * 1440), "quality_cadence_fraction": float(np.mean(valid))}


def target_priority(meta, products, variant):
    sector_value = min(len(products), 5) * 9
    magnitude = meta.get("tessmag")
    photometry = meta.get("scheduling_photometry")
    if photometry:
        noise = photometry["adjacent_pair_noise_ppm"] * np.sqrt(photometry["cadence_minutes"] / 2)
        precision = 20 * 1800 / (1800 + noise)
        coverage = 8 * photometry["quality_cadence_fraction"]
    else:
        precision = max(0, min(20, 2.5 * (14 - magnitude))) if magnitude is not None else 0
        coverage = 0
    radius = meta.get("radius")
    compactness = min(14, 9 / radius) if radius and radius > 0 else 0
    crowding = 10 * (meta.get("crowdsap") or 0)
    residual_interest = 6 if variant == "residual" else 0
    cost = len(products) * (2.5 if variant == "periodic" or variant == "residual" else 2)
    return round(float(sector_value + precision + coverage + compactness + crowding + residual_interest - cost), 3)


def analyze_task(task, cache, *, replay=False, draws=0, tls=False, pixels=False, catalog_snapshot=None,
                 search_policy=None):
    if task["program"] != PROGRAM:
        raise ValueError("Unsupported discovery program")
    assignment = task["assignment"]
    result, files = science.analyze({**assignment, "program": task["variant"]}, Path(cache),
                                    mode="replay" if replay else "discovery", draws=draws,
                                    use_tls=tls, pixel_vetting=pixels, catalog_snapshot=catalog_snapshot,
                                    search_policy=search_policy)
    result["task_id"] = task["id"]
    result["cohort"] = assignment["cohort"]
    return result, files


def reproduce_series(report, cache):
    if report.get("schema") != 1 or report.get("program") not in VARIANTS:
        raise ValueError("Expected a supported TESS evidence report")
    if report.get("queue") == methodology.QUEUE:
        return methodology.reproduce(report, cache)
    mode = report.get("mode")
    if mode not in ("discovery", "replay"):
        raise ValueError("The report must identify the original detrending mode")
    observations = report["observations"]
    if not 1 <= len(observations) <= 12 or any(
        not re.fullmatch(r"[a-f0-9]{64}", str(item.get("sha256"))) for item in observations
    ):
        raise ValueError("The report must pin every assigned FITS product with SHA-256")
    # Optional searches and diagnostics do not change the baseline series.
    # A report written before the search policy existed records none, and its
    # published series must still regenerate, so the legacy grid is the default.
    policy = (report.get("engine") or {}).get("search_policy", searchspace.LEGACY_POLICY)
    budget = (report.get("engine") or {}).get("trial_budget") or searchspace.LEGACY_TRIAL_BUDGET
    if policy in ("not_applicable", None):
        policy = searchspace.LEGACY_POLICY
    replayed, artifacts = science.analyze(report, cache, mode=mode, catalog_snapshot=report["catalogs"],
                                          search_policy=policy, trial_budget=budget)
    series = required_series(report["program"])
    mismatches = [name for name in series
                  if replayed["artifact_hashes"][name] != report["artifact_hashes"].get(name)]
    if mismatches:
        raise ValueError("Series SHA-256 mismatch for " + ", ".join(mismatches) +
                         ". Check the evidence's source and dependency versions.")
    return {name: artifacts[name] for name in series}
