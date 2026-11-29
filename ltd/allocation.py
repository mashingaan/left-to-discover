"""Prioritize trusted archive assignments using current investigation history."""

from sqlalchemy import case, func, select

from . import store as db

VERSION = "2"
LEAD_STATES = ("follow_up_required", "reproduced_transit_signal", "timing_variation")


def ranked(query):
    task = db.tasks
    previous = task.alias("previous_task")
    evidence = db.submissions.alias("previous_review")
    outcome = evidence.c.verdict["classification"].as_string()
    reviewed = select(evidence.c.id).join(previous, previous.c.id == evidence.c.task_id).where(
        previous.c.entity_id == task.c.entity_id, previous.c.program == task.c.program,
        previous.c.queue == "discovery", evidence.c.state.in_(("published", "rejected")))
    same_variant = (reviewed.where(previous.c.variant == task.c.variant)
                    .with_only_columns(func.count(evidence.c.id)).correlate(task).scalar_subquery())
    known_system = reviewed.where(outcome.in_(("previously_known_signal", "known_planet_benchmark")))
    known_system = known_system.correlate(task).exists()
    source = db.submissions.alias("assignment_reference")
    source_outcome = (select(source.c.verdict["classification"].as_string())
                      .where(source.c.id == task.c.assignment["reference"].as_string(), source.c.state == "published")
                      .correlate(task).scalar_subquery())
    discovery = task.c.queue == "discovery"
    control = task.c.assignment["cohort"].as_string().in_(("positive_control", "negative_control"))
    review_discount = case((discovery, -7 * case((same_variant > 3, 3), else_=same_variant)), else_=0)
    information_value = case(
        (discovery & (task.c.variant == "residual") & known_system, 12),
        (task.c.queue.in_(("replication", "false-positive")) & ~control & source_outcome.in_(LEAD_STATES), 24),
        ((task.c.queue == "false-positive") & (source_outcome == "false_positive_review"), 18),
        else_=0,
    )
    control_discount = case((control, -18), else_=0)
    retry_discount = -2 * case((task.c.attempts > 6, 6), else_=task.c.attempts)
    # Collective research: replication and a never-searched target are worth more than a
    # repeated identical evaluation. Detection outcomes are not an input.
    experiment = task.c.queue == "experiment"
    replication = experiment & (task.c.assignment["kind"].as_string() == "replication")
    collective_value = case((replication, 10), else_=0)
    covered = (select(db.search_coverage.c.entity_id)
               .where(db.search_coverage.c.entity_id == task.c.entity_id)
               .correlate(task).exists())
    coverage_value = case((discovery & (task.c.assignment["cohort"].as_string() == "exploration") & ~covered, 6),
                          else_=0)
    effective = (task.c.priority + review_discount + information_value + control_discount + retry_discount
                 + collective_value + coverage_value).label("effective_priority")
    return query.add_columns(effective, review_discount.label("review_discount"),
                             information_value.label("information_value"),
                             control_discount.label("control_discount"),
                             retry_discount.label("retry_discount"),
                             collective_value.label("collective_value"),
                             coverage_value.label("coverage_value")).order_by(
        effective.desc(), task.c.created, task.c.id)


def priority_breakdown(task):
    return {"version": VERSION, "base": round(task["priority"], 3), "effective": round(task["effective_priority"], 3),
            **{key: task[key] for key in ("review_discount", "information_value", "control_discount",
                                          "retry_discount", "collective_value", "coverage_value")},
            "calibration": ("Declared, explainable weights. No calibrated information-gain claim is made.")}
