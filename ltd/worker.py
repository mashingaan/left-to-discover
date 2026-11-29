"""Trusted asynchronous verification. Submitted source files are inert evidence."""

import json
import logging
import time

from sqlalchemy import and_, or_, select

from . import ephemeris, heterogeneous, methodology, programs, science, timing
from . import store as db

LOG = logging.getLogger(__name__)
JOB_SECONDS = 1800


def retry_failed(store, submission_id):
    with store.write() as conn:
        table = db.submissions
        submission = conn.execute(store.lock(table.select().where(table.c.id == submission_id))).mappings().one_or_none()
        if not submission or submission["state"] != "verification_failed":
            raise ValueError("Only exhausted verification jobs can be retried")
        conn.execute(table.update().where(table.c.id == submission_id).values(
            state="queued", retries=0, worker_ticket=None, claimed_until=None))
        db.audit(conn, "verification_requeued", submission["task_id"], submission=submission_id)
    return {"id": submission_id, "state": "queued"}


def take_job(store):
    table = db.submissions
    with store.write() as conn:
        now = db.timestamp()
        selection = store.lock(table.select().where(
            or_(table.c.state == "queued", and_(table.c.state == "running", table.c.claimed_until <= now)),
            table.c.retries < 3).order_by(table.c.created).limit(1))
        job = conn.execute(selection).mappings().first()
        if not job:
            exhausted = conn.execute(store.lock(select(table.c.id, table.c.task_id).where(
                table.c.state == "running", table.c.claimed_until <= now, table.c.retries >= 3))).mappings()
            for item in exhausted:
                conn.execute(table.update().where(table.c.id == item["id"]).values(
                    state="verification_failed", claimed_until=None, worker_ticket=None))
                db.audit(conn, "verification_failed", item["task_id"], submission=item["id"])
            return None
        ticket = db.identifier()
        conn.execute(table.update().where(table.c.id == job["id"]).values(
            state="running", claimed_until=now + JOB_SECONDS, retries=table.c.retries + 1, worker_ticket=ticket))
        return {**job, "worker_ticket": ticket, "retries": job["retries"] + 1}


def real_run(store, task, draws, tls):
    return programs.analyze_task(task, store.root / "verifier-cache", replay=True, draws=draws, tls=tls,
                                 pixels=task["assignment"]["cohort"] == "positive_control" or task["queue"] == "false-positive")


def single_event_agrees(left, right):
    durations = sorted((left["duration_days"], right["duration_days"]))
    return (left["period_days"] is None and right["period_days"] is None and durations[1] <= 2 * durations[0] and
            abs(left["epoch_btjd"] - right["epoch_btjd"]) <= durations[0] / 2)


def compare(submitted, reference, *, periodic_check=None):
    if [item["sha256"] for item in submitted["observations"]] != [item["sha256"] for item in reference["observations"]]:
        return "rejected", "archive_hash_mismatch"
    status = reference["classification"]
    claim = submitted["classification"]
    if reference.get("program") == timing.VARIANT:
        if status != claim or (status != "timing_insufficient" and not timing.agree(submitted, reference)):
            return "rejected", "timing_not_reproduced"
        if status == "timing_variation" and reference["cohort"] == "positive_control" and reference["matches"]:
            return "published", "known_timing_benchmark"
        return "published", status
    if status == claim == "no_significant_signal":
        return "published", status
    if status == "no_significant_signal" or claim == "no_significant_signal":
        return "rejected", "signal_not_reproduced"
    if reference["signal"]["period_days"] is None:
        if not single_event_agrees(submitted["signal"], reference["signal"]):
            return "rejected", "event_not_reproduced"
    else:
        agreement = ephemeris.compare_periodic(submitted["signal"], reference)
        if periodic_check is not None:
            periodic_check.update(agreement)
        if agreement["status"] != "agreement":
            return "rejected", "ephemeris_not_reproduced"
    if status == "previously_known_signal":
        if reference["cohort"] == "positive_control" and any(x["catalog"] == "confirmed" for x in reference["matches"]):
            return "published", "known_planet_benchmark"
        return "published", status
    if status == "catalogued_false_positive":
        return "published", status
    if status == science.CATALOGUE_UNAVAILABLE:
        # Published as evidence, never as an unexplained signal: the catalogues
        # that could have identified it did not answer.
        return "published", status
    if status == "false_positive_review":
        return "published", status
    return "published", "follow_up_required"


UNRESOLVED = ("follow_up_required", "false_positive_review", "reproduced_transit_signal",
              science.CATALOGUE_UNAVAILABLE)


def compare_follow_up(original_report, original_outcome, reference, outcome):
    inputs = [[(item["uri"], item["sha256"]) for item in report["observations"]] for report in (original_report, reference)]
    review = {"source_classification": original_outcome, "replay_classification": outcome,
              "same_observations": inputs[0] == inputs[1], "signal_agreement": None}
    if not review["same_observations"]:
        return "rejected", "source_observations_changed", review

    if reference["program"] == timing.VARIANT:
        review["signal_agreement"] = timing.agree(original_report, reference)
    elif original_outcome == "no_significant_signal":
        if outcome == original_outcome:
            return "published", outcome, review
    elif outcome != "no_significant_signal":
        previous, current = original_report["signal"], reference["signal"]
        old_period, new_period = previous["period_days"], current["period_days"]
        if old_period is None and new_period is None:
            review["phase_offset_minutes"] = round(abs(previous["epoch_btjd"] - current["epoch_btjd"]) * 1440, 3)
            review["signal_agreement"] = single_event_agrees(previous, current)
        elif old_period is not None and new_period is not None:
            check = ephemeris.compare_periodic(previous, reference)
            review.update(ephemeris=check, period_offset_minutes=check["period_offset_minutes"],
                          signal_agreement=check["status"] == "agreement")
            if check["max_phase_offset_minutes"] is not None:
                review["phase_offset_minutes"] = check["max_phase_offset_minutes"]

    if review["signal_agreement"]:
        if original_outcome in UNRESOLVED:
            if outcome == "follow_up_required" and original_outcome != "false_positive_review":
                return "published", "reproduced_transit_signal", review
            if outcome in ("false_positive_review", "catalogued_false_positive", "previously_known_signal"):
                return "published", outcome, review
        elif original_outcome == outcome:
            return "published", outcome, review
    return "rejected", "source_result_not_reproduced", review


def credit(task, state, outcome):
    if state != "published":
        return "reviewed_submission", 0
    if task["queue"] == methodology.QUEUE:
        return "methodology_evaluation", 0
    cohort = task["assignment"]["cohort"]
    if cohort != "exploration":
        return ("benchmark_replication" if task["queue"] == "replication" else "benchmark_analysis"), 0
    if task["queue"] == "replication":
        return "replication", 2 if outcome in ("catalogued_false_positive", "no_significant_signal", "reproduced_transit_signal") else 0
    if task["queue"] == "false-positive":
        return "false_positive_investigation", 2 if outcome == "catalogued_false_positive" else 0
    if task["queue"] == "disagreement":
        return "detector_disagreement_investigation", 0
    if task["variant"] == timing.VARIANT:
        return "transit_timing_measurement", 0
    if outcome == "catalogued_false_positive":
        return "false_positive_resolution", 2
    if outcome == "no_significant_signal":
        return "negative_result", 1
    return "initial_detection", 0


def finish(store, job, task, reference, files, state, outcome, follow_up=None, periodic_check=None,
           implementation=None, adjudication=None):
    artifact = db.save_object(store.root, db.canonical(reference))
    verified_files = {name: db.save_object(store.root, data) for name, data in files.items()}
    verdict = {"classification": outcome, "report_sha256": artifact, "files": verified_files, "verified_at": db.timestamp()}
    if task["queue"] == methodology.QUEUE:
        verdict.update(method="Independent replay of the paired TESS benchmark", metrics=reference["metrics"],
                       benchmark_version=reference["benchmark_version"])
    else:
        verdict.update(method="Fresh archive retrieval and alternate detrending", signal=reference["signal"],
                       catalog_status={key: val["status"] for key, val in reference["catalogs"].items()})
    if task["variant"] == timing.VARIANT:
        verdict["timing_count"] = reference["diagnostics"]["timing"]["accepted"]
    if follow_up is not None:
        verdict["follow_up"] = {"source_id": task["assignment"]["reference"], **follow_up}
    if periodic_check:
        verdict["ephemeris_comparison"] = periodic_check
    if implementation is not None:
        # The level actually reached is published with the result. A reader must
        # be able to tell L1 from L2 without reading the worker's source.
        verdict["implementation_check"] = implementation
        verdict["verification"] = heterogeneous.summarise(implementation)
    with store.write() as conn:
        updated = conn.execute(db.submissions.update().where(
            db.submissions.c.id == job["id"], db.submissions.c.worker_ticket == job["worker_ticket"],
            db.submissions.c.state == "running").values(state=state, verdict=verdict, claimed_until=None, worker_ticket=None))
        if updated.rowcount != 1:
            return
        kind, points = credit(task, state, outcome)
        conn.execute(db.contributions.insert().values(submission_id=job["id"], agent_id=job["agent_id"], kind=kind,
                    points=points, method_version=db.SCORING_VERSION, created=db.timestamp()))
        db.audit(conn, "independent_review_" + state, task["id"], submission=job["id"], classification=outcome)
        if state == "published" and task["queue"] == "discovery" and outcome not in ("previously_known_signal", "timing_insufficient"):
            queue = "false-positive" if outcome == "false_positive_review" else "replication"
            assignment = {**task["assignment"], "reference": job["id"]}
            db.add_task(conn, task["entity_id"], task["program"], task["variant"], queue, assignment, task["priority"])
        if state == "published" and task["queue"] == "replication" and outcome == "false_positive_review":
            assignment = {**task["assignment"], "initial_reference": task["assignment"]["reference"], "reference": job["id"]}
            db.add_task(conn, task["entity_id"], task["program"], task["variant"], "false-positive", assignment, task["priority"])
        if (state == "published" and task["queue"] == "discovery" and task["variant"] == "periodic"
                and task["assignment"]["cohort"] == "exploration" and outcome == "previously_known_signal"
                and any(match["catalog"] == "confirmed" and match["epoch"] is not None and match["duration"]
                        for match in reference["matches"])):
            db.add_task(conn, task["entity_id"], task["program"], "residual", "discovery", task["assignment"], task["priority"])
        # An informative detector disagreement becomes a research assignment
        # carrying the hypothesis, the executed test and the measured result.
        question = heterogeneous.research_task(job["id"], implementation) if implementation else None
        if state == "published" and question is not None:
            assignment = {**task["assignment"], "reference": job["id"],
                          "disagreement": {"status": question["status"],
                                           "comparison": question["comparison"],
                                           "hypothesis": question["hypothesis"],
                                           "analysis": question["analysis"]},
                          "adjudication": adjudication}
            db.add_task(conn, task["entity_id"], task["program"], task["variant"],
                        "disagreement", assignment, task["priority"] + 20)


def process_job(store, draws=19, tls=False, independent=True):
    job = take_job(store)
    if not job:
        return None
    with store.engine.connect() as conn:
        task = db.row(conn, db.tasks, job["task_id"])
    try:
        submitted = json.loads(db.object_path(store.root, job["summary"]["report_sha256"]).read_bytes())
        if task["queue"] == methodology.QUEUE:
            reference, files = methodology.analyze(task, store.root / "verifier-cache", submitted["proposal"])
            agreement = all(submitted.get(key) == reference[key] for key in ("cases", "metrics"))
            agreement = agreement and submitted["artifact_hashes"][methodology.FILENAME] == db.digest(files[methodology.FILENAME])
            state, outcome = (("published", "methodology_reproduced") if agreement
                              else ("rejected", "methodology_not_reproduced"))
            finish(store, job, task, reference, files, state, outcome)
            return job["id"], state, outcome
        reference, files = real_run(store, task, draws, tls)
        periodic_check = {}
        state, outcome = compare(submitted, reference, periodic_check=periodic_check)
        # L2: a separately written detector on the same pinned photons. It is
        # recorded whatever the verdict, and it never changes the verdict.
        implementation = heterogeneous.verify(task, reference, store.root / "verifier-cache",
                                              enabled=independent)
        adjudication = heterogeneous.adjudicate(task, reference, implementation,
                                                store.root / "verifier-cache")
        follow_up = None
        if task["queue"] in ("replication", "false-positive") and state == "published":
            with store.engine.connect() as conn:
                original = db.row(conn, db.submissions, task["assignment"]["reference"])
            original_report = json.loads(db.object_path(store.root, original["verdict"]["report_sha256"]).read_bytes())
            state, outcome, follow_up = compare_follow_up(original_report, original["verdict"]["classification"], reference, outcome)
        finish(store, job, task, reference, files, state, outcome, follow_up, periodic_check,
               implementation, adjudication)
        return job["id"], state, outcome
    except Exception:
        LOG.exception("Verification attempt failed for submission %s", job["id"])
        with store.write() as conn:
            exhausted = job["retries"] >= 3
            conn.execute(db.submissions.update().where(
                db.submissions.c.id == job["id"], db.submissions.c.worker_ticket == job["worker_ticket"]).values(
                    state="verification_failed" if exhausted else "running",
                    claimed_until=None if exhausted else db.timestamp() + 60, worker_ticket=None))
            db.audit(conn, "verification_failed" if exhausted else "verification_retry", task["id"], submission=job["id"])
        return job["id"], "error", "verification_failed" if exhausted else "retry_scheduled"


def run(store, once=False, draws=19, tls=False, independent=True):
    store.initialize()
    while True:
        result = process_job(store, draws=draws, tls=tls, independent=independent)
        if result:
            print(*result, flush=True)
        if once:
            return
        if not result or result[1] == "error":
            time.sleep(5)
