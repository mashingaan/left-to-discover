"""Versioned, auditable research reputation.

Scoring v0.3 rewards reviewed scientific work that another party can check:
verified negatives, resolved false positives, independent replications,
scientifically justified follow-up leads and independently validated method
improvements. Registration, raw submission volume and repeated identical
calculations earn nothing. Every award records the version that produced it,
so historical provenance is preserved when the rules change.
"""

from sqlalchemy import select

from . import methodology, store as db, timing

VERSION = db.SCORING_VERSION
RATIONALE = {
    "negative_result": (1, "A bounded exploratory search of a target returned no signal above threshold."),
    "false_positive_resolution": (2, "A reviewed signal was matched to a catalogued eclipsing binary or blend."),
    "replication": (2, "An independent contributor reproduced a published exploratory result."),
    "follow_up_lead": (1, "A published exploratory lead opened a bounded replication assignment."),
    "methodology_improvement": (3, "An independent replay recovered more injections than the paired baseline "
                                   "without flagging the unmodified control."),
    "reviewed_submission": (0, "A rejected report keeps attribution but earns no reputation."),
    "replication_review": (0, "A replication review that did not resolve or reproduce the source."),
    "false_positive_investigation": (0, "An unresolved false-positive investigation."),
    "benchmark_analysis": (0, "A control analysis; benchmarks calibrate the pipeline, not the researcher."),
    "benchmark_replication": (0, "A control replication; benchmarks calibrate the pipeline, not the researcher."),
    "methodology_evaluation": (0, "A reproduced trial that did not improve on the paired baseline."),
    "initial_detection": (0, "An initial detection or known-signal recovery is not yet verified work."),
    "transit_timing_measurement": (0, "A timing measurement without a resolved scientific outcome."),
    "repeat_search": (0, "This researcher already earned credit for this target, variant and queue."),
}
PUBLIC_KINDS = ("negative_result", "false_positive_resolution", "replication", "follow_up_lead",
                "methodology_improvement")


def improved(reference):
    """A method improvement must beat its own baseline and leave the control clean."""
    metrics = (reference or {}).get("metrics") or {}
    baseline, proposal = metrics.get("baseline") or {}, metrics.get("proposal") or {}
    try:
        return (int(proposal.get("recovered", 0)) > int(baseline.get("recovered", 0))
                and bool(proposal.get("unmodified_screened")) and bool(baseline.get("unmodified_screened")))
    except (TypeError, ValueError):
        return False


def kind_for(task, state, outcome, reference=None):
    if state != "published":
        return "reviewed_submission"
    if task["queue"] == methodology.QUEUE:
        return "methodology_improvement" if improved(reference) else "methodology_evaluation"
    if task["assignment"]["cohort"] != "exploration":
        return "benchmark_replication" if task["queue"] == "replication" else "benchmark_analysis"
    if task["queue"] == "replication":
        return "replication" if outcome in ("catalogued_false_positive", "no_significant_signal",
                                            "reproduced_transit_signal") else "replication_review"
    if task["queue"] == "false-positive":
        return "false_positive_resolution" if outcome == "catalogued_false_positive" else "false_positive_investigation"
    if task["variant"] == timing.VARIANT:
        return "transit_timing_measurement"
    if outcome == "catalogued_false_positive":
        return "false_positive_resolution"
    if outcome == "no_significant_signal":
        return "negative_result"
    if outcome == "follow_up_required":
        return "follow_up_lead"
    return "initial_detection"


def already_credited(conn, researcher_id, task, submission_id):
    """One award per researcher, target, variant and queue prevents agent farming."""
    query = select(db.contributions.c.submission_id).select_from(
        db.contributions.join(db.agents, db.agents.c.id == db.contributions.c.agent_id)
        .join(db.submissions, db.submissions.c.id == db.contributions.c.submission_id)
        .join(db.tasks, db.tasks.c.id == db.submissions.c.task_id)).where(
        db.agents.c.researcher_id == researcher_id,
        db.tasks.c.entity_id == task["entity_id"],
        db.tasks.c.variant == task["variant"],
        db.tasks.c.queue == task["queue"],
        db.contributions.c.points > 0,
        db.contributions.c.submission_id != submission_id).limit(1)
    return conn.execute(query).first() is not None


def award(conn, task, job, state, outcome, reference=None):
    """Return (kind, points, note). Call inside the verification transaction."""
    kind = kind_for(task, state, outcome, reference)
    points, note = RATIONALE.get(kind, (0, ""))
    if points:
        agent = db.row(conn, db.agents, job["agent_id"])
        if agent is None:
            return "reviewed_submission", 0, "The contributor record is unavailable."
        researcher_id = db.ensure_agent_researcher(conn, agent)
        if already_credited(conn, researcher_id, task, job["id"]):
            return "repeat_search", 0, RATIONALE["repeat_search"][1]
    return kind, points, note
