"""Blind, target-split evaluation of declarative transit-search methods.

Development and validation manifests are public. The held-out manifest is
written only to the operator's data directory and is never serialised by the
HTTP API. Injections are applied to genuine photometry before detrending and
are labelled as synthetic in every result.
"""

import json
import secrets
import time
from pathlib import Path

import numpy as np
from scipy.stats import binomtest
from sqlalchemy import func, select

from . import archive, experiments, science
from . import store as db
from . import coverage as atlas
from . import memory as recall

VERSION = "ltd-tess-evaluation-v1"
SPLIT_VERSION = "ltd-tess-split-v1"
DEV = "dev"
VALIDATION = "validation"
HELDOUT = "held-out"
SPLITS = (DEV, VALIDATION, HELDOUT)
PUBLIC_SPLITS = (DEV, VALIDATION)
DEFAULT_SEED = 19351
INJECTIONS = (
    {"period_days": 1.733, "duration_days": 0.075, "depth_ppm": 1000},
    {"period_days": 2.401, "duration_days": 0.075, "depth_ppm": 500},
    {"period_days": 3.123, "duration_days": 0.125, "depth_ppm": 2500},
    {"period_days": 4.173, "duration_days": 0.125, "depth_ppm": 5000},
    {"period_days": 5.291, "duration_days": 0.125, "depth_ppm": 10000},
    {"period_days": 6.517, "duration_days": 0.185, "depth_ppm": 2500},
)
ENDPOINTS = ("injection_recovery", "known_planet_recovery", "false_alarm",
             "false_positive_rejection", "depth_accuracy")
NULL_TICS = (53841444, 140659172, 259861569)
BOOTSTRAP_DRAWS = 2000
HOLDOUT_FILE = "collective/held-out.json"


def _plan_path():
    return Path(__file__).with_name("data") / "control-study" / "plan.json"


def eligible_targets():
    """The public pool from which the frozen splits are drawn."""
    plan = json.loads(_plan_path().read_text(encoding="utf-8"))
    pool = []
    for target in plan["targets"]:
        report = json.loads((_plan_path().parent / f"tic-{target['tic']}.json").read_text(encoding="utf-8"))
        observation = report["observations"][0]
        signal = report["signal"]
        role = "planet" if target["kind"] == "planet" else "binary"
        catalog_hours = science.number((target.get("catalog_row") or {}).get("pl_trandur"))
        pool.append({"tic": target["tic"], "role": role, "label": target["label"],
                     "period_days": target["period_days"], "epoch_btjd": target["epoch_btjd"],
                     "duration_days": (catalog_hours / 24) if catalog_hours else signal["duration_days"],
                     "observations": [{**target["observations"][0], "sha256": observation["sha256"]}],
                     "mask": {"period_days": signal["period_days"], "epoch_btjd": signal["epoch_btjd"],
                              "duration_days": signal["duration_days"]},
                     "provenance": {"study": plan["study"], "report": f"tic-{target['tic']}.json"}})
    for tic in NULL_TICS:
        pool.append({"tic": tic, "role": "null", "label": f"TIC {tic} quiet control",
                     "period_days": None, "epoch_btjd": None, "duration_days": None,
                     "mask": None,
                     "observations": [], "provenance": {"study": "pilot-negative-controls"}})
    return pool


def allocate(salt):
    """Deterministic, role-stratified allocation by private salted hash rank."""
    import hashlib

    pool = eligible_targets()
    ranked = {}
    for target in pool:
        ranked.setdefault(target["role"], []).append(target)
    allocation = {split: [] for split in SPLITS}
    for role, targets in ranked.items():
        ordered = sorted(targets, key=lambda item: hashlib.sha256(
            f"{salt}|{role}|{item['tic']}".encode()).hexdigest())
        if role == "null":
            for split, target in zip(SPLITS, ordered):
                allocation[split].append(target)
        else:
            for index, split in enumerate((DEV, DEV, VALIDATION, VALIDATION, HELDOUT, HELDOUT)):
                allocation[split].append(ordered[index])
    return allocation


def _null_observations(tic, cache, sectors=(1, 2)):
    for sector in sectors:
        inventory = archive.sector_products(sector)
        record = inventory.get(tic)
        if record is None:
            continue
        payload = archive.product_bytes(record, tic, cache)
        raw, meta = science.read_product(payload, tic, sector, record["pipeline"])
        return {**record, "sha256": archive.digest(payload)}, raw, meta
    raise ValueError(f"TIC {tic} has no SPOC product in sectors {list(sectors)}")


def build_split(allocation, cache):
    """Pin every observation, verify FITS identity and record scheduling metadata."""
    built = {}
    for split, targets in allocation.items():
        records = []
        for target in targets:
            observations = target["observations"]
            metadata = None
            if target["role"] == "null":
                record, raw, metadata = _null_observations(target["tic"], cache)
                observations = [record]
            verified = []
            for observation in observations:
                payload = archive.product_bytes(observation, target["tic"], cache)
                checksum = archive.digest(payload)
                if "sha256" in observation and observation["sha256"] != checksum:
                    raise ValueError(f"Pinned FITS SHA-256 mismatch for TIC {target['tic']}")
                raw, meta = science.read_product(payload, target["tic"], observation["sector"], observation["pipeline"])
                metadata = metadata or meta
                verified.append({**observation, "sha256": checksum})
            records.append({**target, "observations": verified, "metadata": metadata,
                            "scheduling_photometry": None})
        built[split] = records
    return built


def manifest(split, targets, commitment):
    return {"version": SPLIT_VERSION, "split": split, "commitment": commitment,
            "injection_grid": list(INJECTIONS), "created": archive.now_iso(),
            "targets": [{key: target.get(key) for key in
                         ("tic", "role", "label", "period_days", "epoch_btjd", "duration_days",
                          "observations", "metadata", "provenance", "mask")} for target in targets]}


def manifest_sha256(document):
    """Content identity of a split, excluding the sealing timestamp."""
    return archive.digest(db.canonical({key: value for key, value in document.items() if key != "created"}))


def seal(store, cache, salt=None):
    """Freeze all three splits once. Re-running is refused."""
    with store.engine.connect() as conn:
        if conn.execute(db.datasets.select().limit(1)).first() is not None:
            raise ValueError("Datasets are already sealed for this coordinator")
    salt = salt or secrets.token_hex(32)
    allocation = allocate(salt)
    built = build_split(allocation, cache)
    commitment = archive.digest(db.canonical({split: [target["tic"] for target in targets]
                                              for split, targets in built.items()}))
    rows = []
    with store.write() as conn:
        for split, targets in built.items():
            document = manifest(split, targets, commitment)
            document_sha256 = manifest_sha256(document)
            dataset_id = f"{SPLIT_VERSION}-{split}"
            conn.execute(db.datasets.insert().values(
                id=dataset_id, name=f"TESS control {split}", split=split, version=SPLIT_VERSION,
                manifest=document, manifest_sha256=document_sha256,
                sealed=1 if split == HELDOUT else 0, created=db.timestamp()))
            rows.append({"split": split, "dataset_id": dataset_id, "targets": len(targets),
                         "manifest_sha256": document_sha256})
    private = store.root / HOLDOUT_FILE
    private.parent.mkdir(parents=True, exist_ok=True)
    private.write_bytes(db.canonical({"commitment": commitment, "salt": salt,
                                      "manifest": manifest(HELDOUT, built[HELDOUT], commitment)}))
    private.chmod(0o600)
    return {"commitment": commitment, "splits": rows, "held_out_file": str(private)}


SALT_PUBLICATION = "collective/held-out-public.json"


def salt_reproduces(salt, commitment):
    """Recompute the split allocation from a salt and check it against the commitment.

    The commitment is a digest over every split's TIC list, so this needs no
    photometry and no database: it is the check anyone can run once the salt is
    published.
    """
    allocation = allocate(salt)
    rebuilt = {split: [target["tic"] for target in targets]
               for split, targets in allocation.items()}
    return archive.digest(db.canonical(rebuilt)) == commitment


def publish_salt(store, retire=False):
    """Publish the held-out salt so a sealed evaluation can be checked by anyone.

    While an evaluation is open the salt stays private, which is what makes the
    held-out split held out. Once the cohort is retired, publishing it is what
    makes the number reproducible: without it, only the operator can ever confirm
    that the published splits came from the committed allocation, and losing the
    private file would destroy the evidence permanently.

    Retirement is explicit. This refuses to run without it, so a salt cannot leak
    from a routine call.
    """
    if not retire:
        raise ValueError("Publishing the held-out salt retires the cohort; pass retire=True to confirm")
    private = store.root / HOLDOUT_FILE
    if not private.exists():
        raise ValueError("No sealed held-out record exists for this coordinator")
    sealed = json.loads(private.read_bytes())
    salt, commitment = sealed.get("salt"), sealed.get("commitment")
    if not salt or not commitment:
        raise ValueError("The sealed held-out record is incomplete")
    if not salt_reproduces(salt, commitment):
        raise ValueError("The stored salt does not reproduce the committed allocation")
    allocation = allocate(salt)
    public = {"version": SPLIT_VERSION, "commitment": commitment, "salt": salt,
              "published": archive.now_iso(),
              "splits": {split: [target["tic"] for target in targets]
                         for split, targets in allocation.items()},
              "verification": "salt_reproduces(salt, commitment) is True",
              "note": ("The held-out split is retired. Any sealed evaluation can now be "
                       "reproduced by recomputing allocate(salt) and comparing the TIC lists.")}
    destination = store.root / SALT_PUBLICATION
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_bytes(db.canonical(public))
    return {"commitment": commitment, "path": str(destination),
            "reproducible": True, "splits": {split: len(items) for split, items in public["splits"].items()}}


def dataset(store, split):
    with store.engine.connect() as conn:
        rows = conn.execute(db.datasets.select().where(db.datasets.c.split == split)).mappings().all()
    if not rows:
        raise ValueError("Seal the evaluation datasets first with ltd dataset seal")
    return rows[0]


def public_datasets(store):
    with store.engine.connect() as conn:
        rows = conn.execute(db.datasets.select().order_by(db.datasets.c.created)).mappings().all()
    result = []
    for row in rows:
        manifest = row["manifest"]
        result.append({"id": row["id"], "split": row["split"], "version": row["version"],
                       "targets": len(manifest["targets"]), "commitment": manifest["commitment"],
                       "manifest_sha256": row["manifest_sha256"], "sealed": bool(row["sealed"]),
                       "populations": {role: sum(1 for item in manifest["targets"] if item["role"] == role)
                                       for role in sorted({item["role"] for item in manifest["targets"]})},
                       "targets_visible": row["split"] in PUBLIC_SPLITS})
        if row["split"] in PUBLIC_SPLITS:
            result[-1]["target_list"] = [{"tic": item["tic"], "role": item["role"], "label": item["label"]}
                                         for item in manifest["targets"]]
    return result


# --- harness -----------------------------------------------------------------

def _injection_epoch(raw, index, period, seed):
    """Place the first transit inside the first orbit, deterministically per seed.

    A replication uses a different seed, so it injects at different epochs and is a
    new realization rather than a replay of the same measurement.
    """
    first = float(np.nanmin(raw[:, 0]))
    rng = np.random.default_rng((int(seed) + 7919 * index) % (2 ** 63))
    return round(first + float(rng.uniform(0.08, 0.92)) * period, 6)


def _injection_cases(target, raw, count, seed):
    """Fixed injection grid; periods too close to a known signal are skipped."""
    cases = []
    for index, template in enumerate(INJECTIONS[:count]):
        period = template["period_days"]
        if target.get("period_days"):
            ratio = period / target["period_days"]
            if min(abs(ratio - 1), abs(ratio - 2), abs(ratio - 0.5)) < 0.08:
                continue
        cases.append({**template, "epoch_btjd": _injection_epoch(raw, index, period, seed)})
    return cases


def _mask_known(raw, target):
    """Mask the known transit window measured in the archived report for this star."""
    mask = target.get("mask")
    if target["role"] != "planet" or not mask or not mask.get("period_days"):
        return raw
    masked = raw.copy()
    window = np.abs(science.phase(masked[:, 0], mask["period_days"], mask["epoch_btjd"]))
    masked[window < mask["duration_days"] * 0.9, 1] = np.nan
    return masked


def default_loader(observation, tic, cache):
    payload = archive.product_bytes(observation, tic, cache)
    if "sha256" in observation and archive.digest(payload) != observation["sha256"]:
        raise ValueError(f"Assigned FITS SHA-256 mismatch for TIC {tic}")
    raw, _ = science.read_product(payload, tic, observation["sector"], observation["pipeline"])
    return raw


def _run_config(target, raws, config, count, seed=DEFAULT_SEED):
    start = time.perf_counter()
    unmodified = experiments.measure_case(raws, config, None,
                                          [target] if config["residual"]["mask_known"] else None)
    cases = []
    if target["role"] in ("planet", "null"):
        base = _mask_known(raws[0][0], target)
        prepared = [(base, raws[0][1])]
        for injection in _injection_cases(target, base, count, seed):
            cases.append(experiments.measure_case(prepared, config, injection))
    elapsed = time.perf_counter() - start
    return {"unmodified": unmodified, "injections": cases, "seconds": elapsed}


def run_split(targets, config, loader=default_loader, cache=None, count=3, seed=DEFAULT_SEED):
    """Measure one method on one split. Pure function of inputs and configuration."""
    results = []
    for target in targets:
        raws = [(loader(observation, target["tic"], cache), observation["sector"])
                for observation in target["observations"]]
        measured = _run_config(target, raws, config, count, seed)
        results.append({"tic": target["tic"], "role": target["role"], "label": target["label"],
                        "tessmag": (target.get("metadata") or {}).get("tessmag"),
                        "period_days": target.get("period_days"), "epoch_btjd": target.get("epoch_btjd"),
                        "duration_days": target.get("duration_days"), **measured})
    return results


def _rate(rows):
    return (sum(1 for row in rows if row) / len(rows)) if rows else None


def _percentile(values, low=2.5, high=97.5):
    if not values:
        return None
    return [float(np.percentile(values, low)), float(np.percentile(values, high))]


def _cluster_bootstrap(results, value, rng, draws=BOOTSTRAP_DRAWS):
    """Resample whole targets to respect within-target correlation."""
    groups = [value(target) for target in results]
    if not groups or any(item is None for item in groups):
        return None
    estimates = []
    for _ in range(draws):
        index = rng.integers(0, len(groups), len(groups))
        pooled = [entry for position in index for entry in groups[position]]
        if pooled:
            estimates.append(float(np.mean(pooled)))
    return _percentile(estimates)


def _holm(p_values):
    ordered = sorted(enumerate(p_values), key=lambda item: item[1])
    adjusted = [None] * len(p_values)
    running = 0.0
    for position, (index, value) in enumerate(ordered):
        running = max(running, min(1.0, (len(p_values) - position) * value))
        adjusted[index] = running
    return adjusted


def metrics(results, seconds=0.0):
    injections = [row for target in results for row in target["injections"]]
    planets = [target for target in results if target["role"] == "planet"]
    binaries = [target for target in results if target["role"] == "binary"]
    nulls = [target for target in results if target["role"] == "null"]
    rng = np.random.default_rng(DEFAULT_SEED)

    def injection_rate(target):
        return [int(row["recovered"]) for row in target["injections"]] or None

    def planet_rate(target):
        signal = target["unmodified"]
        matched = (signal["screened"] and target["period_days"] and
                   abs(signal["period_days"] / target["period_days"] - 1) <= 0.015 and
                   abs(float(science.phase(signal["epoch_btjd"], target["period_days"],
                                           target["epoch_btjd"]))) <= 0.12)
        return [int(matched)]

    def null_alarm(target):
        return [int(target["unmodified"]["screened"])]

    def binary_reject(target):
        return [int(target["unmodified"]["classification"] == "false_positive_review")]

    def depth_ratio(target):
        return [row["depth_ratio"] for row in target["injections"] if row.get("depth_ratio") is not None] or None

    recovered = [row for row in injections if row["recovered"]]
    ratios = [row["depth_ratio"] for row in injections if row.get("depth_ratio") is not None]
    result = {
        "n_targets": len(results),
        "populations": {"planet": len(planets), "binary": len(binaries), "null": len(nulls)},
        "injection_recovery": {
            "attempted": len(injections), "recovered": len(recovered),
            "rate": _rate([row["recovered"] for row in injections]),
            "ci": _cluster_bootstrap([target for target in results if target["injections"]],
                                     injection_rate, rng),
            "period_error_days_median": float(np.median([abs(row["period_error_days"]) for row in injections]))
            if injections else None,
            "phase_error_days_median": float(np.median([abs(row["phase_error_days"]) for row in injections]))
            if injections else None,
        },
        "known_planet_recovery": {
            "targets": len(planets),
            "recovered": sum(1 for target in planets if planet_rate(target)[0]),
            "rate": _rate([planet_rate(target)[0] for target in planets]),
            "ci": _cluster_bootstrap(planets, planet_rate, rng),
        },
        "false_alarm": {
            "targets": len(nulls),
            "screened": sum(1 for target in nulls if null_alarm(target)[0]),
            "rate": _rate([null_alarm(target)[0] for target in nulls]),
            "ci": _cluster_bootstrap(nulls, null_alarm, rng),
        },
        "false_positive_rejection": {
            "targets": len(binaries),
            "rejected": sum(1 for target in binaries if binary_reject(target)[0]),
            "rate": _rate([binary_reject(target)[0] for target in binaries]),
            "ci": _cluster_bootstrap(binaries, binary_reject, rng),
        },
        "depth_accuracy": {
            "median_ratio": float(np.median(ratios)) if ratios else None,
            "ci": _cluster_bootstrap([target for target in results if target["injections"]],
                                     depth_ratio, rng),
        },
        "computational_cost": {"seconds": round(seconds, 3),
                               "runs": sum(1 + len(target["injections"]) for target in results),
                               "seconds_per_run": round(seconds / max(1, sum(1 + len(target["injections"])
                                                                              for target in results)), 3),
                               "grid_cells": sum(target["unmodified"]["grid_cells"] for target in results)},
        "robustness": {
            "by_role": {role: {"targets": sum(1 for target in results if target["role"] == role),
                               "injections": sum(len(target["injections"]) for target in results
                                                 if target["role"] == role),
                               "recovered": sum(1 for target in results if target["role"] == role
                                                for row in target["injections"] if row["recovered"])}
                        for role in ("planet", "binary", "null")},
            "by_depth_ppm": {str(depth): {"attempted": sum(1 for row in injections
                                                          if row["injection"]["depth_ppm"] == depth),
                                          "recovered": sum(1 for row in injections
                                                           if row["injection"]["depth_ppm"] == depth and row["recovered"])}
                             for depth in sorted({row["injection"]["depth_ppm"] for row in injections})},
        },
        "per_target": [{key: target[key] for key in
                        ("tic", "role", "label", "tessmag", "period_days", "unmodified", "seconds")}
                       | {"injections": target["injections"]} for target in results],
    }
    return result


def _endpoint_vectors(results, endpoint):
    vectors = []
    for target in results:
        if endpoint == "injection_recovery":
            values = [int(row["recovered"]) for row in target["injections"]]
        elif endpoint == "known_planet_recovery" and target["role"] == "planet":
            signal = target["unmodified"]
            values = [int(bool(signal["screened"] and target["period_days"] and
                               abs(signal["period_days"] / target["period_days"] - 1) <= 0.015 and
                               abs(float(science.phase(signal["epoch_btjd"], target["period_days"],
                                                       target["epoch_btjd"]))) <= 0.12))]
        elif endpoint == "false_alarm" and target["role"] == "null":
            values = [int(target["unmodified"]["screened"])]
        elif endpoint == "false_positive_rejection" and target["role"] == "binary":
            values = [int(target["unmodified"]["classification"] == "false_positive_review")]
        else:
            continue
        if values:
            vectors.append(values)
    return vectors


def _paired_difference(baseline, proposal, endpoint, rng, draws=BOOTSTRAP_DRAWS):
    left = _endpoint_vectors(baseline, endpoint)
    right = _endpoint_vectors(proposal, endpoint)
    if len(left) != len(right) or not left:
        return None
    estimates = []
    for _ in range(draws):
        index = rng.integers(0, len(left), len(left))
        base = [value for position in index for value in left[position]]
        test = [value for position in index for value in right[position]]
        estimates.append(float(np.mean(test)) - float(np.mean(base)))
    return _percentile(estimates)


def _endpoint_test(baseline, proposal, endpoint):
    left = [value for vector in _endpoint_vectors(baseline, endpoint) for value in vector]
    right = [value for vector in _endpoint_vectors(proposal, endpoint) for value in vector]
    if len(left) != len(right) or not left:
        return {"p_value": None, "proposal_only": 0, "baseline_only": 0, "discordant": 0}
    b = sum(1 for a, c in zip(left, right) if not a and c)
    c = sum(1 for a, d in zip(left, right) if a and not d)
    discordant = b + c
    p = 1.0 if not discordant else float(binomtest(min(b, c), discordant, 0.5).pvalue)
    return {"proposal_only": b, "baseline_only": c, "discordant": discordant, "p_value": p}


def compare(baseline_results, proposal_results, baseline_metrics, proposal_metrics):
    rng = np.random.default_rng(DEFAULT_SEED)
    endpoints = {}
    for name in ENDPOINTS:
        if name == "depth_accuracy":
            continue
        endpoints[name] = {
            "baseline": baseline_metrics[name]["rate"], "proposal": proposal_metrics[name]["rate"],
            "difference": _paired_difference(baseline_results, proposal_results, name, rng),
            "test": _endpoint_test(baseline_results, proposal_results, name),
        }
    names = list(endpoints)
    p_values = [endpoints[name]["test"]["p_value"] for name in names
                if endpoints[name]["test"]["p_value"] is not None]
    adjusted = _holm(p_values)
    for name, value in zip([name for name in names if endpoints[name]["test"]["p_value"] is not None], adjusted):
        endpoints[name]["test"]["holm_p_value"] = value
    injections = sum(len(target["injections"]) for target in proposal_results)
    discordant = endpoints["injection_recovery"]["test"]["discordant"]
    underpowered = injections < 9 or len(proposal_results) < 3 or discordant < 5
    difference = endpoints["injection_recovery"]["difference"]
    false_alarm = endpoints["false_alarm"]["difference"]
    rejection = endpoints["false_positive_rejection"]["difference"]
    regression = bool((difference and difference[1] < 0) or (false_alarm and false_alarm[0] > 0)
                      or (rejection and rejection[1] < 0))
    improved = bool(difference and difference[0] > 0 and not underpowered and not regression)
    if improved:
        verdict = "improved"
    elif regression:
        verdict = "regression"
    elif underpowered:
        verdict = "inconclusive_underpowered"
    else:
        verdict = "no_measured_improvement"
    return {"primary_endpoint": "injection_recovery", "endpoints": endpoints, "verdict": verdict,
            "underpowered": underpowered, "regression": regression,
            "multiple_comparisons": {"method": "holm", "family_size": len(p_values)},
            "injections_attempted": injections, "discordant_pairs": discordant,
            "notes": ["Paired injections are applied to genuine photometry before detrending.",
                      "Injection hosts are quiet controls and planet hosts with known transits masked as missing data.",
                      "Recovery requires the standard screen, a period within 1.5% and a centre within half the injected duration.",
                      "Target-level bootstrap intervals account for repeated injections within a star.",
                      "A verdict of improved still requires independent replication and operator approval."]}


def measure(store, method, split, loader=default_loader, cache=None, dataset_row=None,
            seed=DEFAULT_SEED):
    """Paired baseline/proposal measurement on one split. Pure given its inputs."""
    if split not in SPLITS:
        raise ValueError("Unknown evaluation split")
    row = dataset_row if dataset_row is not None else dataset(store, split)
    targets = row["manifest"]["targets"]
    count = method["proposal"]["experimental_design"]["injections_per_target"]
    started = time.perf_counter()
    baseline_results = run_split(targets, experiments.BASELINE, loader, cache, count, seed)
    baseline_seconds = time.perf_counter() - started
    started = time.perf_counter()
    proposal_results = run_split(targets, method["proposal"]["pipeline"], loader, cache, count, seed)
    proposal_seconds = time.perf_counter() - started
    return {"dataset": row, "baseline": baseline_results, "proposal": proposal_results,
            "baseline_seconds": baseline_seconds, "proposal_seconds": proposal_seconds}


def record_results(store, method, split, measured, seed=DEFAULT_SEED, agent_id=None,
                   kind="proposal", operator=False, source_evaluation_id=None, task_id=None):
    """Store a measurement that was already computed by trusted code."""
    if split == HELDOUT and not operator:
        raise ValueError("Held-out evaluation is operator-controlled")
    row = measured["dataset"]
    with store.engine.connect() as conn:
        existing = conn.execute(select(db.evaluations).where(
            db.evaluations.c.method_id == method["id"], db.evaluations.c.dataset_id == row["id"],
            db.evaluations.c.seed == seed, db.evaluations.c.state == "recorded")).mappings().one_or_none()
    if existing:
        return {**dict(existing), "duplicate": True}
    baseline_results, proposal_results = measured["baseline"], measured["proposal"]
    baseline_metrics = metrics(baseline_results, measured["baseline_seconds"])
    proposal_metrics = metrics(proposal_results, measured["proposal_seconds"])
    comparison = compare(baseline_results, proposal_results, baseline_metrics, proposal_metrics)
    comparison["adaptive"] = _adaptive(store, row["id"])
    evidence = {"schema": "ltd.evaluation/v1", "harness_version": experiments.VERSION,
                "harness_sha256": experiments.implementation_sha256(), "split": split,
                "dataset_id": row["id"], "dataset_sha256": row["manifest_sha256"],
                "seed": seed, "method_id": method["id"], "proposal_sha256": method["proposal_sha256"],
                "source_evaluation_id": source_evaluation_id, "task_id": task_id,
                "baseline": baseline_metrics, "proposal": proposal_metrics, "comparison": comparison,
                "injections": "synthetic boxes applied to genuine photometry before detrending",
                "runtime": experiments.runtime_versions(), "created": archive.now_iso()}
    checksum = db.save_object(store.root, db.canonical(evidence))
    operator_only = int(split == HELDOUT)
    evaluation_id = db.identifier()
    with store.write() as conn:
        conn.execute(db.evaluations.insert().values(
            id=evaluation_id, method_id=method["id"], dataset_id=row["id"], split=split, kind=kind,
            agent_id=agent_id, seed=seed, harness_version=experiments.VERSION, metrics=proposal_metrics,
            comparison=comparison, evidence_sha256=checksum, state="recorded",
            operator_only=operator_only, created=db.timestamp()))
        baseline_row = conn.execute(select(db.evaluations.c.id).where(
            db.evaluations.c.method_id == experiments.BASELINE_METHOD,
            db.evaluations.c.dataset_id == row["id"], db.evaluations.c.seed == seed,
            db.evaluations.c.kind == "baseline")).scalar_one_or_none()
        if baseline_row is None:
            conn.execute(db.evaluations.insert().values(
                id=db.identifier(), method_id=experiments.BASELINE_METHOD, dataset_id=row["id"],
                split=split, kind="baseline", agent_id=None, seed=seed,
                harness_version=experiments.VERSION, metrics=baseline_metrics, comparison=None,
                evidence_sha256=checksum, state="recorded", operator_only=operator_only,
                created=db.timestamp()))
        db.audit(conn, "experiment_evaluated", agent_id=agent_id, method=method["id"], split=split,
                 verdict=comparison["verdict"], evidence=checksum)
        recall.record_evaluation(conn, method, row, proposal_metrics, comparison, checksum)
        atlas.record_evaluation(conn, method, row, proposal_results, proposal_metrics, checksum)
    return {"id": evaluation_id, "method_id": method["id"], "split": split, "dataset_id": row["id"],
            "metrics": proposal_metrics, "comparison": comparison, "evidence_sha256": checksum,
            "operator_only": bool(operator_only), "created": db.timestamp(), "task_id": task_id,
            "source_evaluation_id": source_evaluation_id, "kind": kind}


def mark_claim(store, evaluation_id, state):
    """Flag a stored measurement whose submitted evidence did not reproduce."""
    if state not in ("recorded", "rejected_claim"):
        raise ValueError("Unsupported evaluation state")
    with store.write() as conn:
        conn.execute(db.evaluations.update().where(db.evaluations.c.id == evaluation_id).values(state=state))
        db.audit(conn, "experiment_claim_" + state, evaluation=evaluation_id)


def record(store, method, split, loader=default_loader, cache=None, seed=DEFAULT_SEED,
           agent_id=None, kind="proposal", operator=False, source_evaluation_id=None, task_id=None):
    """Measure and store one paired evaluation. Held-out requires an operator."""
    if split == HELDOUT and not operator:
        raise ValueError("Held-out evaluation is operator-controlled")
    measured = measure(store, method, split, loader, cache, seed=seed)
    return record_results(store, method, split, measured, seed=seed, agent_id=agent_id, kind=kind,
                          operator=operator, source_evaluation_id=source_evaluation_id, task_id=task_id)


def _adaptive(store, dataset_id):
    with store.engine.connect() as conn:
        count = conn.execute(select(func.count()).select_from(db.evaluations).where(
            db.evaluations.c.dataset_id == dataset_id,
            db.evaluations.c.kind != "baseline")).scalar_one()
    return {"evaluations_on_dataset": count,
            "repeated_looks": count > 0,
            "note": ("This dataset has already been used for other methods. Repeated evaluation "
                     "raises the chance of an adaptive false positive; validation and replication remain required.")
            if count else "First recorded evaluation on this dataset."}


def public_evaluation(row, include_targets=False):
    metrics = row["metrics"]
    if row["operator_only"]:
        metrics = {key: value for key, value in metrics.items() if key != "per_target"}
    result = {"id": row["id"], "method_id": row["method_id"], "dataset_id": row["dataset_id"],
              "split": row["split"], "kind": row["kind"], "seed": row["seed"],
              "harness_version": row["harness_version"], "metrics": metrics,
              "comparison": row["comparison"], "evidence_sha256": row["evidence_sha256"],
              "created": row["created"]}
    if include_targets and not row["operator_only"]:
        result["per_target"] = metrics.get("per_target")
    return result
