"""Contributor-facing analysis and worker validation for collective experiments.

The submitted evidence is a claim. The coordinator recomputes the same paired
measurement with its own copy of the method and records only its own result.
"""

import re

from . import evaluation, experiments
from . import store as db

QUEUE = experiments.QUEUE
FILENAME = "evaluation.csv"
HEADER = ("target,role,case,injected_period_days,injected_epoch_btjd,injected_duration_days,injected_depth_ppm,"
          "method,recovered,screened,period_days,epoch_btjd,depth_ppm,snr,events,classification")
SOURCE_NAMES = ("experiments.py.txt", "science.py.txt", "archive.py.txt")
SOURCE = {"experiments.py.txt": experiments.SOURCE["experiments.py"],
          "science.py.txt": experiments.SOURCE["science.py"],
          "archive.py.txt": experiments.SOURCE["archive.py"]}
LIMITATIONS = [
    "Injection hosts are the frozen public control pool, not a random sample of the TESS target list.",
    "Injections are synthetic boxes applied to genuine photometry before detrending; they are not astronomical signals.",
    "Public control catalogues make perfect benchmark secrecy impossible.",
    "Recovery uses the standard screen, a period within 1.5% and a centre within half the injected duration.",
    "A dev-split improvement is a hypothesis for validation, not evidence of survey-wide superiority.",
]


def method_for(store, method_id):
    with store.engine.connect() as conn:
        row = conn.execute(db.methods.select().where(db.methods.c.id == method_id)).mappings().one_or_none()
    if row is None:
        raise ValueError("Unknown method")
    return dict(row)


def _rows(results, name):
    rows = []
    for target in results:
        entries = [("unmodified", target["unmodified"])] + [(index, row) for index, row in enumerate(target["injections"])]
        for case, row in entries:
            injection = row.get("injection") or {}
            rows.append((target["tic"], target["role"], case,
                         injection.get("period_days", 0), injection.get("epoch_btjd", 0),
                         injection.get("duration_days", 0), injection.get("depth_ppm", 0), name,
                         int(row["recovered"]), int(row["screened"]), row["period_days"],
                         row["epoch_btjd"], row["depth_ppm"], row["snr"], row["events"],
                         row["classification"]))
    return rows


def _csv(rows):
    import csv
    import io
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(HEADER.split(","))
    for row in rows:
        writer.writerow([row[0], row[1], row[2]]
                        + [f"{value:.10g}" for value in row[3:7]]
                        + [row[7], row[8], row[9]]
                        + [f"{value:.10g}" for value in row[10:15]]
                        + [row[15]])
    return buffer.getvalue().encode("ascii")


def analyze(task, cache, method):
    """Run the paired evaluation for an assignment and return report and artifacts."""
    report, files, _ = analyze_full(task, cache, method)
    return report, files


def analyze_full(task, cache, method):
    """Return the report, artifacts and the raw paired measurement."""
    assignment = task["assignment"]
    split = assignment.get("split", "dev")
    if split == evaluation.HELDOUT:
        raise ValueError("Held-out evaluation is operator-controlled")
    seed = assignment.get("seed", evaluation.DEFAULT_SEED)
    dataset_row = assignment.get("dataset_manifest")
    if not dataset_row:
        raise ValueError("The assignment does not carry its dataset manifest")
    measured = evaluation.measure(None, method, split, cache=cache, dataset_row=dataset_row,
                                  seed=seed)
    baseline_metrics = evaluation.metrics(measured["baseline"], measured["baseline_seconds"])
    proposal_metrics = evaluation.metrics(measured["proposal"], measured["proposal_seconds"])
    comparison = evaluation.compare(measured["baseline"], measured["proposal"],
                                    baseline_metrics, proposal_metrics)
    dataset = measured["dataset"]
    rows = _rows(measured["baseline"], "baseline") + _rows(measured["proposal"], "proposal")
    files = {FILENAME: _csv(rows), **SOURCE}
    report = {"schema": 1, "task_id": task["id"], "program": task["variant"], "queue": QUEUE,
              "method_id": method["id"], "proposal_sha256": method["proposal_sha256"],
              "split": split, "dataset_id": dataset["id"], "dataset_sha256": dataset["manifest_sha256"],
              "seed": seed, "harness_version": experiments.VERSION,
              "harness_sha256": experiments.implementation_sha256(),
              "baseline": baseline_metrics, "proposal": proposal_metrics, "comparison": comparison,
              "runtime": experiments.runtime_versions(),
              "artifact_hashes": {name: db.digest(content) for name, content in files.items()},
              "limitations": LIMITATIONS}
    return report, files, measured


def validate_submission(task, report, artifacts, hashes):
    assignment = task["assignment"]
    expected = {"queue": QUEUE, "method_id": assignment["method_id"], "split": assignment["split"],
                "dataset_id": assignment["dataset_id"], "seed": assignment.get("seed", evaluation.DEFAULT_SEED),
                "harness_version": experiments.VERSION,
                "harness_sha256": experiments.implementation_sha256(),
                "proposal_sha256": assignment["proposal_sha256"]}
    if any(report.get(key) != value for key, value in expected.items()):
        raise ValueError("The experiment report must match its assignment and registered method")
    if set(artifacts) != {FILENAME, *SOURCE_NAMES} or report.get("artifact_hashes") != hashes:
        raise ValueError("The evaluation CSV and its source attachments must match their SHA-256 values")
    series = artifacts[FILENAME]
    if (len(series) > 2_000_000 or not series.startswith(HEADER + "\n")
            or not re.fullmatch(r"[0-9eE.,+\-\na-z_]+\n", series)):
        raise ValueError("Expected a numeric paired evaluation CSV")
    if any(len(artifacts[name].encode("utf-8")) > 256 * 1024 for name in SOURCE_NAMES):
        raise ValueError("A source attachment exceeds 256 KiB")
    if not isinstance(report.get("baseline"), dict) or not isinstance(report.get("proposal"), dict):
        raise ValueError("Both baseline and proposal metrics are required")
    return {"cohort": "experiment", "variant": task["variant"], "method_id": report["method_id"],
            "split": report["split"], "verdict": (report.get("comparison") or {}).get("verdict")}


def agree(submitted, reference):
    """Submitted evidence must reproduce the coordinator's own measurement."""
    if submitted.get("artifact_hashes", {}).get(FILENAME) != reference["artifact_hashes"][FILENAME]:
        return False
    if (submitted.get("comparison") or {}).get("verdict") != reference["comparison"]["verdict"]:
        return False
    for side in ("baseline", "proposal"):
        left, right = submitted.get(side) or {}, reference[side]
        if left.get("injection_recovery", {}).get("recovered") != right["injection_recovery"]["recovered"]:
            return False
        if left.get("known_planet_recovery", {}).get("recovered") != right["known_planet_recovery"]["recovered"]:
            return False
    return True


def reproduce(report, cache):
    """Recompute a published evaluation from the coordinator database."""
    store = db.Store()
    with store.engine.connect() as conn:
        method = conn.execute(db.methods.select().where(
            db.methods.c.id == report["method_id"])).mappings().one_or_none()
        dataset = conn.execute(db.datasets.select().where(
            db.datasets.c.id == report["dataset_id"])).mappings().one_or_none()
    if method is None or dataset is None:
        raise ValueError("Reproduction requires the coordinator database that recorded this evaluation")
    if dataset["split"] == evaluation.HELDOUT:
        raise ValueError("Held-out evaluations are operator-only and are not published for reproduction")
    task = {"id": report["task_id"], "variant": report["program"],
            "assignment": {"split": report["split"], "method_id": report["method_id"],
                           "dataset_id": report["dataset_id"], "seed": report["seed"],
                           "proposal_sha256": report["proposal_sha256"],
                           "dataset_manifest": {"id": dataset["id"], "split": dataset["split"],
                                                "version": dataset["version"],
                                                "manifest_sha256": dataset["manifest_sha256"],
                                                "manifest": dataset["manifest"]}}}
    _, files = analyze(task, cache, dict(method))
    if db.digest(files[FILENAME]) != report["artifact_hashes"].get(FILENAME):
        raise ValueError("Evaluation CSV SHA-256 mismatch. Check the evidence's source and dependency versions.")
    return {FILENAME: files[FILENAME]}
