"""Reassess archived periodic reports with the current transit-window rule."""

import io
import json
import re

import numpy as np

from . import ephemeris, science, store as db

KIND = "ephemeris_audited"


def audit_id(submission_id):
    return db.digest(db.canonical([KIND, ephemeris.METHOD, submission_id]))[:32]


def public_audit(conn, submission_id):
    row = db.row(conn, db.history, audit_id(submission_id))
    return {**row["data"], "reviewed_at": row["created"]} if row else None


def object_bytes(store, checksum):
    data = db.object_path(store.root, checksum).read_bytes()
    if db.digest(data) != checksum:
        raise ValueError("Archived evidence hash mismatch")
    return data


def restore_centers(reference, series):
    times = np.loadtxt(io.BytesIO(series), delimiter=",", skiprows=1, usecols=(0,), ndmin=1)
    for mask in reference.get("masked_ephemerides", []):
        times = times[np.abs(science.phase(times, mask["period"], mask["epoch"])) > mask["duration"] * 0.85]
    signal = reference["signal"]
    period, epoch = signal["period_days"], signal["epoch_btjd"]
    inside = np.abs(science.phase(times, period, epoch)) < signal["duration_days"] / 2
    orbits, counts = np.unique(np.rint((times[inside] - epoch) / period).astype(int), return_counts=True)
    centers = (epoch + period * orbits[counts >= 3]).tolist()
    if len(centers) != reference["diagnostics"]["events"]:
        raise ValueError("Archived cadence precision cannot recover the original coverage count")
    reference["diagnostics"]["covered_transit_centers_btjd"] = centers


def observations(report):
    return [(item["uri"], item["sha256"]) for item in report["observations"]]


def review(store, submission_id):
    if not re.fullmatch(r"[a-f0-9]{32}", submission_id):
        raise ValueError("Invalid submission identifier")
    with store.engine.connect() as conn:
        recorded = public_audit(conn, submission_id)
        if recorded:
            return recorded
        report = db.row(conn, db.submissions, submission_id)
        if not report or report["state"] not in ("published", "rejected"):
            raise ValueError("An archived review requires a completed submission")
        task = db.row(conn, db.tasks, report["task_id"])
        verdict = report["verdict"]
        follow_up = verdict.get("follow_up")
        source = db.row(conn, db.submissions, follow_up["source_id"]) if follow_up else None
    if task["variant"] not in ("periodic", "residual") or task["queue"] == "methodology":
        raise ValueError("Transit-window audits apply to periodic or residual searches")
    evidence = dict(submitted_sha256=report["summary"]["report_sha256"], verifier_sha256=verdict["report_sha256"])
    submitted = json.loads(object_bytes(store, evidence["submitted_sha256"]))
    verified = json.loads(object_bytes(store, evidence["verifier_sha256"]))
    if "no_significant_signal" in (submitted["classification"], verified["classification"]):
        raise ValueError("This review does not contain two significant periodic measurements")
    if observations(submitted) != observations(verified):
        raise ValueError("The report and verifier used different archived observations")
    evidence["lightcurve_sha256"] = verdict["files"]["lightcurve.csv"]
    restore_centers(verified, object_bytes(store, evidence["lightcurve_sha256"]))
    comparison = ephemeris.compare_periodic(submitted["signal"], verified)
    result = dict(submission_id=submission_id, historical_classification=verdict["classification"],
                  contributor_comparison=comparison, evidence=evidence)
    changed = comparison["status"] != "agreement"
    if source:
        source_hash = source["verdict"]["report_sha256"]
        original = json.loads(object_bytes(store, source_hash))
        if observations(original) == observations(verified) and original["classification"] != "no_significant_signal":
            comparison = ephemeris.compare_periodic(original["signal"], verified)
            result["source_comparison"] = comparison
            result["source_id"] = source["id"]
            evidence["source_verifier_sha256"] = source_hash
            changed = changed or comparison["status"] != "agreement"
    result["disagrees_with_published_review"] = report["state"] == "published" and changed
    with store.write() as conn:
        table = db.history
        conn.execute(db.native_insert(conn, table).values(id=audit_id(submission_id), kind=KIND,
                     task_id=report["task_id"], data=result, created=db.timestamp()).on_conflict_do_nothing(index_elements=[table.c.id]))
        return public_audit(conn, submission_id)
