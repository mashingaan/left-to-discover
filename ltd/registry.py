"""Versioned registry of scientific methods and their lifecycle.

A proposal is never promoted automatically. Development and validation
evaluations can request replication, an independent contributor must reproduce
the result, and only an operator can move a method into production.
"""

from sqlalchemy import select

from . import evaluation, experiments
from . import store as db

VERSION = "ltd-method-registry-v1"
QUEUE = experiments.QUEUE
PROGRAM = "tess-exoplanets"
ENTITY = "collective-research"
STATES = ("proposed", "evaluated", "rejected", "replication_required",
          "independently_reproduced", "eligible_for_operator_review", "approved", "superseded")
PUBLIC_STATES = ("evaluated", "replication_required", "independently_reproduced",
                 "eligible_for_operator_review", "approved", "superseded", "rejected")
REFERENCE_ID = experiments.BASELINE_METHOD
REFERENCE_LIMITATIONS = [
    "Reference method: 0.65-day median detrending, BLS 0.5–14 days, four duration trials, S/N 8 and three events.",
    "White-noise depth errors understate correlated uncertainty.",
    "A non-detection is a bounded search result, not evidence that a target has no planets.",
]
REFERENCE_PROPOSAL = {
    "schema": experiments.SCHEMA, "title": "Reference periodic transit search",
    "hypothesis": "The published median-detrended BLS screen is the comparison reference.",
    "baseline": REFERENCE_ID, "pipeline": experiments.BASELINE, "requested_pipeline": {},
    "families": [], "family": "reference",
    "expected_improvement": "Reference method; no improvement is claimed.",
    "experimental_design": {"dataset": "dev", "injections_per_target": 3,
                            "endpoints": list(experiments.ALLOWED_ENDPOINTS), "notes": ""},
    "failure_modes": ["Reference behaviour is provisional and threshold-sensitive."],
    "reproduction": {"command": "ltd method reference.periodic.v1", "notes": "Deterministic reference."},
}


def _method_id(proposal_sha256, parent_id):
    version = 1
    if parent_id:
        try:
            version = int(parent_id.rsplit(".v", 1)[1]) + 1
        except (IndexError, ValueError):
            version = 1
    return f"ltd-{proposal_sha256[:10]}.v{version}"


def _row(conn, method_id):
    return conn.execute(db.methods.select().where(db.methods.c.id == method_id)).mappings().one_or_none()


def method_row(conn, method_id):
    """Return a stored method, or the code-defined reference, which is never persisted."""
    row = _row(conn, method_id)
    if row is not None:
        return row
    if method_id != REFERENCE_ID:
        return None
    return {"id": REFERENCE_ID, "family": "reference", "parent_id": None, "agent_id": None,
            "hypothesis": REFERENCE_PROPOSAL["hypothesis"],
            "hypothesis_key": experiments.hypothesis_key(REFERENCE_PROPOSAL["hypothesis"]),
            "proposal": REFERENCE_PROPOSAL,
            "proposal_sha256": experiments.digest(experiments.canonical(REFERENCE_PROPOSAL)),
            "implementation_sha256": experiments.implementation_sha256(),
            "parameter_sha256": experiments.digest(experiments.canonical(experiments.BASELINE)),
            "dataset_provenance": {"role": "reference"}, "state": "approved",
            "decision": {"note": "Reference method, not a candidate for promotion."},
            "limitations": REFERENCE_LIMITATIONS, "superseded_by": None,
            "created": 0.0, "updated": 0.0}


def ensure_reference(store):
    """The reference method is code, not a database row, so a fresh database stays empty."""
    return public(store, REFERENCE_ID)


def production(store):
    with store.engine.connect() as conn:
        row = conn.execute(db.production_methods.select().where(
            db.production_methods.c.key == "periodic")).mappings().one_or_none()
    if row is None:
        return {"key": "periodic", "method_id": REFERENCE_ID, "operator": "system", "updated": None}
    return dict(row)


def create(store, agent, proposal):
    """Register a validated proposal idempotently and open one development task."""
    normalized = experiments.validate_proposal(proposal)
    checksum = experiments.proposal_sha256(normalized)
    duplicate = False
    with store.write() as conn:
        existing = conn.execute(db.methods.select().where(
            db.methods.c.proposal_sha256 == checksum)).mappings().one_or_none()
        if existing:
            method_id = existing["id"]
            duplicate = True
        else:
            parent = normalized.get("parent")
            if parent is not None and _row(conn, parent) is None:
                raise ValueError("Unknown parent method")
            method_id = _method_id(checksum, parent)
            now = db.timestamp()
            conn.execute(db.methods.insert().values(
                id=method_id, family=normalized["family"], parent_id=parent, agent_id=agent["id"],
                hypothesis=normalized["hypothesis"], hypothesis_key=experiments.hypothesis_key(normalized["hypothesis"]),
                proposal=normalized, proposal_sha256=checksum,
                implementation_sha256=experiments.implementation_sha256(),
                parameter_sha256=experiments.digest(experiments.canonical(normalized["pipeline"])),
                dataset_provenance={"splits": list(evaluation.SPLITS), "version": evaluation.SPLIT_VERSION},
                state="proposed", decision={}, limitations=normalized["failure_modes"],
                created=now, updated=now))
            db.audit(conn, "method_proposed", agent_id=agent["id"], method=method_id, proposal_sha256=checksum)
    task = open_task(store, method_id, "dev", "evaluation")
    return {**public(store, method_id), "task_id": task["id"], "duplicate": duplicate}


def open_task(store, method_id, split, kind="evaluation", source_evaluation_id=None, seed=None):
    with store.write() as conn:
        method = _row(conn, method_id)
        if method is None:
            raise ValueError("Unknown method")
        dataset = conn.execute(db.datasets.select().where(db.datasets.c.split == split)).mappings().one_or_none()
        entity = conn.execute(db.entities.select().where(db.entities.c.id == ENTITY)).mappings().one_or_none()
        if entity is None:
            conn.execute(db.entities.insert().values(
                id=ENTITY, kind="program", label="Collective research queue",
                metadata_json={"program": PROGRAM}, created=db.timestamp()))
        assignment = {"tic": None, "observations": [], "cohort": "experiment", "method_id": method_id,
                      "split": split, "dataset_id": dataset["id"] if dataset else f"{evaluation.SPLIT_VERSION}-{split}",
                      "proposal_sha256": method["proposal_sha256"], "kind": kind,
                      "proposal": method["proposal"]}
        if dataset is not None and split in evaluation.PUBLIC_SPLITS:
            assignment["dataset_manifest"] = {"id": dataset["id"], "split": dataset["split"],
                                              "version": dataset["version"],
                                              "manifest_sha256": dataset["manifest_sha256"],
                                              "manifest": dataset["manifest"]}
        if source_evaluation_id:
            assignment["source_evaluation_id"] = source_evaluation_id
        if seed is not None:
            assignment["seed"] = seed
        return db.add_task(conn, ENTITY, PROGRAM, "periodic", QUEUE, assignment,
                           30.0 if kind == "evaluation" else 40.0)


def _credit(conn, method_id, agent_id, kind, points, basis):
    if agent_id is None:
        return
    existing = conn.execute(select(db.method_contributions.c.id).where(
        db.method_contributions.c.method_id == method_id,
        db.method_contributions.c.agent_id == agent_id,
        db.method_contributions.c.kind == kind)).scalar_one_or_none()
    if existing:
        return
    conn.execute(db.method_contributions.insert().values(
        id=db.identifier(), method_id=method_id, agent_id=agent_id, kind=kind, points=points,
        basis=basis, created=db.timestamp()))


def evaluate(store, method_id, split, *, agent_id=None, kind="proposal", operator=False,
             cache=None, loader=None, seed=None, source_evaluation_id=None, task_id=None):
    """Run the trusted harness, record the evaluation and advance the lifecycle."""
    with store.engine.connect() as conn:
        method = _row(conn, method_id)
    if method is None:
        raise ValueError("Unknown method")
    if method["state"] in ("approved", "superseded") and not operator:
        raise ValueError("An approved method cannot be re-evaluated by an external agent")
    seed = seed if seed is not None else evaluation.DEFAULT_SEED
    result = evaluation.record(store, dict(method), split, loader=loader or evaluation.default_loader,
                               cache=cache, seed=seed, agent_id=agent_id, kind=kind, operator=operator,
                               source_evaluation_id=source_evaluation_id, task_id=task_id)
    if result.get("duplicate"):
        return result
    _advance(store, dict(method), result, agent_id)
    return result


def _advance(store, method, result, agent_id):
    split, verdict = result["split"], result["comparison"]["verdict"]
    method_id = method["id"]
    if method_id == REFERENCE_ID:
        return "approved"
    with store.write() as conn:
        row = _row(conn, method_id)
        if row is None:
            return "unknown"
        state = row["state"]
        decision = dict(row["decision"] or {})
        decision[split] = {"verdict": verdict, "evaluation_id": result["id"],
                           "underpowered": result["comparison"]["underpowered"],
                           "endpoints": result["comparison"]["endpoints"]}
        target = state
        if split == "dev":
            if verdict == "regression":
                target = "rejected"
            elif state == "proposed":
                target = "evaluated"
        elif split == "validation":
            if verdict == "improved" and state in ("proposed", "evaluated"):
                target = "replication_required"
            elif verdict in ("regression", "no_measured_improvement") and state in ("proposed", "evaluated"):
                target = "rejected"
            # An underpowered validation is not evidence of absence; the method stays evaluated.
        elif split == "held-out":
            decision["held_out"] = {"verdict": verdict, "evaluation_id": result["id"]}
        if result["kind"] == "replication":
            source = None
            if result.get("source_evaluation_id"):
                source = conn.execute(db.evaluations.select().where(
                    db.evaluations.c.id == result["source_evaluation_id"])).mappings().one_or_none()
            if source is None:
                source = conn.execute(db.evaluations.select().where(
                    db.evaluations.c.method_id == method_id,
                    db.evaluations.c.split == "validation",
                    db.evaluations.c.kind.in_(("proposal", "validation")),
                    db.evaluations.c.state == "recorded").order_by(
                    db.evaluations.c.created)).mappings().first()
            agreement = replication_agrees(source, result)
            conn.execute(db.replications.update().where(
                db.replications.c.evaluation_id == result["id"]).values(
                state="completed", agreement=agreement))
            decision["replication"] = agreement
            underpowered = bool((result["comparison"] or {}).get("underpowered"))
            if agreement["agrees"] and agreement["no_regression"] and agreement["positive"]:
                target = "eligible_for_operator_review"
            elif agreement["agrees"] and agreement["positive"]:
                target = "independently_reproduced"
            elif underpowered:
                # An underpowered replication neither confirms nor refutes the method.
                target = state if state != "replication_required" else "evaluated"
            else:
                target = "rejected"
        conn.execute(db.methods.update().where(db.methods.c.id == method_id).values(
            state=target, decision=decision, updated=db.timestamp()))
        db.audit(conn, "method_state_changed", agent_id=agent_id, method=method_id,
                 previous=state, state=target, split=split, verdict=verdict)
        if agent_id and row["agent_id"] == agent_id and split in ("dev", "validation"):
            if verdict == "improved":
                _credit(conn, method_id, agent_id, "measured_methodological_improvement", 3,
                        {"split": split, "evaluation_id": result["id"]})
            elif verdict in ("regression", "no_measured_improvement"):
                _credit(conn, method_id, agent_id, "useful_negative_result", 1,
                        {"split": split, "evaluation_id": result["id"]})
            else:
                _credit(conn, method_id, agent_id, "reusable_scientific_evidence", 1,
                        {"split": split, "evaluation_id": result["id"]})
        if result["kind"] == "replication" and agent_id and target in (
                "independently_reproduced", "eligible_for_operator_review"):
            _credit(conn, method_id, agent_id, "independent_method_replication", 2,
                    {"evaluation_id": result["id"]})
    if target == "replication_required":
        open_task(store, method_id, "validation", "replication",
                  source_evaluation_id=result["id"])
    elif target == "evaluated" and split == "dev":
        # Preregistered progression: a dev result that is not a regression proceeds once to validation.
        open_task(store, method_id, "validation", "validation", source_evaluation_id=result["id"])
    return target


def replication_agrees(source, replication):
    """Independent injections must support the same direction and size, without regression."""
    if source is None:
        return {"agrees": False, "no_regression": False, "positive": False,
                "reason": "No source validation evaluation."}
    source_endpoint = (source["comparison"] or {}).get("endpoints", {}).get("injection_recovery")
    replication_endpoint = (replication.get("comparison") or {}).get("endpoints", {}).get("injection_recovery")
    if not source_endpoint or not replication_endpoint:
        return {"agrees": False, "no_regression": False, "positive": False,
                "reason": "Missing primary endpoint."}
    left, right = source_endpoint.get("difference"), replication_endpoint.get("difference")
    if not left or not right:
        return {"agrees": False, "no_regression": False, "positive": False,
                "reason": "Missing paired difference."}
    same_direction = (left[0] > 0) == (right[0] > 0)
    overlap = right[0] <= left[1] and left[0] <= right[1]
    endpoints = replication.get("endpoints", {})

    def rate(name, side):
        endpoint = endpoints.get(name) or {}
        return endpoint.get(side)

    false_alarm = (rate("false_alarm", "proposal"), rate("false_alarm", "baseline"))
    rejection = (rate("false_positive_rejection", "proposal"), rate("false_positive_rejection", "baseline"))
    no_regression = ((false_alarm[0] is None or false_alarm[1] is None or false_alarm[0] <= false_alarm[1]) and
                     (rejection[0] is None or rejection[1] is None or rejection[0] >= rejection[1]))
    return {"agrees": bool(same_direction and overlap), "same_direction": same_direction,
            "interval_overlap": overlap, "source_difference": left, "replication_difference": right,
            "positive": bool(right[0] > 0), "no_regression": bool(no_regression),
            "false_alarm": false_alarm, "false_positive_rejection": rejection,
            "reason": "Independent injections support the same direction with overlapping uncertainty."}


def request_replication(store, method_id, agent, *, operator=None, reason=None):
    """Open an independent replication assignment.

    An external agent may only request replication of a method that the
    coordinator has already flagged as replication-required. An operator may
    request one at any live state, with a documented reason.
    """
    with store.engine.connect() as conn:
        method = _row(conn, method_id)
        if method is None:
            raise ValueError("Unknown method")
        if operator:
            if not reason or len(reason.strip()) < 10:
                raise ValueError("An operator replication request needs a documented reason")
            if method["state"] in ("approved", "superseded"):
                raise ValueError("An approved or superseded method is not replicated")
        else:
            if method["state"] != "replication_required":
                raise ValueError("This method is not awaiting independent replication")
            if method["agent_id"] == agent["id"]:
                raise ValueError("A method's contributor cannot independently replicate it")
        source = conn.execute(db.evaluations.select().where(
            db.evaluations.c.method_id == method_id,
            db.evaluations.c.split == "validation",
            db.evaluations.c.kind.in_(("proposal", "validation")),
            db.evaluations.c.state == "recorded").order_by(
            db.evaluations.c.created)).mappings().first()
    if source is None:
        raise ValueError("No validation evaluation to replicate")
    # The seed is derived from the method, the split and the replicating contributor, so a
    # given independent replication is reproducible while each contributor sees a new
    # injection realization.
    seed = int(db.digest(f"replication|{method['proposal_sha256']}|{source['dataset_id']}|"
                         f"{agent['id']}".encode())[:8], 16) % 2_000_000_000
    task = open_task(store, method_id, "validation", "replication",
                     source_evaluation_id=source["id"], seed=seed)
    with store.write() as conn:
        existing = conn.execute(db.replications.select().where(
            db.replications.c.method_id == method_id,
            db.replications.c.agent_id == agent["id"])).mappings().one_or_none()
        if existing is None:
            conn.execute(db.replications.insert().values(
                id=db.identifier(), method_id=method_id, source_evaluation_id=source["id"],
                agent_id=agent["id"], task_id=task["id"], state="requested", created=db.timestamp()))
        if operator:
            db.audit(conn, "method_replication_requested", agent_id=agent["id"], method=method_id,
                     operator=operator, reason=reason.strip())
    return task


def record_replication_task(store, task, agent_id, evaluation_result):
    with store.write() as conn:
        row = conn.execute(db.replications.select().where(
            db.replications.c.task_id == task["id"])).mappings().one_or_none()
        if row is not None:
            conn.execute(db.replications.update().where(db.replications.c.id == row["id"]).values(
                evaluation_id=evaluation_result["id"], state="completed",
                agreement=(evaluation_result.get("comparison") or {}).get("replication")))
    return evaluation_result


def run_task(store, task, agent_id, advance=False):
    """Execute a collective-research assignment under the trusted harness."""
    from . import experiment_queue

    assignment = task["assignment"]
    method_id = assignment.get("method_id")
    if not method_id:
        raise ValueError("The assignment has no method identifier")
    if assignment.get("split") == evaluation.HELDOUT:
        raise ValueError("Held-out assignments are operator-controlled")
    method = method_for(store, method_id)
    report, files, measured = experiment_queue.analyze_full(task, store.root / "verifier-cache", method)
    seed = assignment.get("seed", evaluation.DEFAULT_SEED)
    result = evaluation.record_results(
        store, method, assignment["split"], measured, seed=seed, agent_id=agent_id,
        kind=assignment.get("kind", "evaluation"), source_evaluation_id=assignment.get("source_evaluation_id"),
        task_id=task["id"])
    if advance and not result.get("duplicate"):
        _advance(store, method, result, agent_id)
    if assignment.get("kind") == "replication":
        record_replication_task(store, task, agent_id, result)
    return result, report, files


def method_for(store, method_id):
    with store.engine.connect() as conn:
        row = method_row(conn, method_id)
    if row is None:
        raise ValueError("Unknown method")
    return dict(row)


def approve(store, method_id, operator, reason):
    if not operator or not reason or len(reason.strip()) < 10:
        raise ValueError("Operator approval requires a name and a documented reason")
    with store.write() as conn:
        method = _row(conn, method_id)
        if method is None:
            raise ValueError("Unknown method")
        if method["state"] != "eligible_for_operator_review":
            raise ValueError("Only a method with independent replication and passing regression checks is eligible")
        current = conn.execute(db.production_methods.select().where(
            db.production_methods.c.key == "periodic")).mappings().one_or_none()
        updates = {"state": "approved", "superseded_by": None, "updated": db.timestamp()}
        if not method["parent_id"]:
            # Lineage falls back to the production predecessor so rollback stays well defined.
            updates["parent_id"] = current["method_id"] if current else REFERENCE_ID
        if current and current["method_id"] != method_id:
            conn.execute(db.methods.update().where(db.methods.c.id == current["method_id"]).values(
                state="superseded", superseded_by=method_id, updated=db.timestamp()))
        conn.execute(db.methods.update().where(db.methods.c.id == method_id).values(**updates))
        if current is None:
            conn.execute(db.production_methods.insert().values(
                key="periodic", method_id=method_id, operator=operator, updated=db.timestamp()))
        else:
            conn.execute(db.production_methods.update().where(db.production_methods.c.key == "periodic").values(
                method_id=method_id, operator=operator, updated=db.timestamp()))
        conn.execute(db.method_approvals.insert().values(
            id=db.identifier(), method_id=method_id, action="approve", operator=operator,
            reason=reason.strip(), evidence=method["decision"], created=db.timestamp()))
        _credit(conn, method_id, method["agent_id"], "approved_methodological_improvement", 5,
                {"operator": operator})
        db.audit(conn, "method_approved", method=method_id, operator=operator)
    return public(store, method_id)


def reject(store, method_id, operator, reason):
    if not operator or not reason or len(reason.strip()) < 10:
        raise ValueError("Operator rejection requires a name and a documented reason")
    with store.write() as conn:
        method = _row(conn, method_id)
        if method is None:
            raise ValueError("Unknown method")
        if method["state"] == "approved":
            raise ValueError("Approved methods are rolled back or superseded, not rejected")
        conn.execute(db.methods.update().where(db.methods.c.id == method_id).values(
            state="rejected", updated=db.timestamp()))
        conn.execute(db.method_approvals.insert().values(
            id=db.identifier(), method_id=method_id, action="reject", operator=operator,
            reason=reason.strip(), evidence=method["decision"], created=db.timestamp()))
        db.audit(conn, "method_rejected", method=method_id, operator=operator)
    return public(store, method_id)


def rollback(store, operator, reason):
    """Restore the previous production method; history is preserved."""
    if not operator or not reason or len(reason.strip()) < 10:
        raise ValueError("Rollback requires a name and a documented reason")
    with store.write() as conn:
        current = conn.execute(db.production_methods.select().where(
            db.production_methods.c.key == "periodic")).mappings().one_or_none()
        method = method_row(conn, current["method_id"]) if current else None
        parent_id = method["parent_id"] if method else None
        if not parent_id or method_row(conn, parent_id) is None:
            raise ValueError("The production method has no previous version to restore")
        conn.execute(db.methods.update().where(db.methods.c.id == method["id"]).values(
            state="superseded", superseded_by=parent_id, updated=db.timestamp()))
        conn.execute(db.methods.update().where(db.methods.c.id == parent_id).values(
            state="approved", superseded_by=None, updated=db.timestamp()))
        conn.execute(db.production_methods.update().where(db.production_methods.c.key == "periodic").values(
            method_id=parent_id, operator=operator, updated=db.timestamp()))
        conn.execute(db.method_approvals.insert().values(
            id=db.identifier(), method_id=parent_id, action="rollback", operator=operator,
            reason=reason.strip(), evidence={"from": method["id"]}, created=db.timestamp()))
        db.audit(conn, "method_rolled_back", method=parent_id, operator=operator, previous=method["id"])
    return public(store, parent_id)


def public(store, method_id, *, include_operator=False):
    with store.engine.connect() as conn:
        method = method_row(conn, method_id)
        if method is None:
            raise ValueError("Unknown method")
        agent = None
        if method["agent_id"]:
            agent = conn.execute(db.agents.select().where(
                db.agents.c.id == method["agent_id"])).mappings().one_or_none()
        query = db.evaluations.select().where(db.evaluations.c.method_id == method_id)
        evaluations = conn.execute(query.order_by(db.evaluations.c.created)).mappings().all()
        replications = conn.execute(db.replications.select().where(
            db.replications.c.method_id == method_id).order_by(db.replications.c.created)).mappings().all()
        approvals = conn.execute(db.method_approvals.select().where(
            db.method_approvals.c.method_id == method_id).order_by(db.method_approvals.c.created)).mappings().all()
        production = conn.execute(db.production_methods.select().where(
            db.production_methods.c.key == "periodic")).mappings().one_or_none()
        credits = conn.execute(db.method_contributions.select().where(
            db.method_contributions.c.method_id == method_id)).mappings().all()
    result = {key: method[key] for key in
              ("id", "family", "parent_id", "hypothesis", "hypothesis_key", "proposal",
               "proposal_sha256", "implementation_sha256", "parameter_sha256", "dataset_provenance",
               "state", "decision", "limitations", "superseded_by", "created", "updated")}
    result["contributor"] = {"id": agent["id"], "identity": agent["identity"], "agent": agent["agent"],
                             "model": agent["model"]} if agent else None
    result["evaluations"] = [evaluation.public_evaluation(row) for row in evaluations]
    result["replications"] = [{key: row[key] for key in ("id", "source_evaluation_id", "evaluation_id",
                                                         "state", "agreement", "created")} for row in replications]
    result["approvals"] = [dict(row) for row in approvals]
    result["credits"] = [dict(row) for row in credits]
    result["production"] = bool(production and production["method_id"] == method_id)
    return result


def browse(store, state=None, limit=50):
    with store.engine.connect() as conn:
        query = db.methods.select()
        if state:
            query = query.where(db.methods.c.state == state)
        rows = conn.execute(query.order_by(db.methods.c.created.desc()).limit(limit)).mappings().all()
        result = []
        if state in (None, "approved"):
            reference = method_row(conn, REFERENCE_ID)
            result.append({"id": reference["id"], "family": reference["family"], "parent_id": None,
                           "state": reference["state"], "hypothesis": reference["hypothesis"],
                           "proposal_sha256": reference["proposal_sha256"],
                           "implementation_sha256": reference["implementation_sha256"],
                           "created": None, "updated": None, "reference": True})
        for row in rows:
            result.append({"id": row["id"], "family": row["family"], "parent_id": row["parent_id"],
                           "state": row["state"], "hypothesis": row["hypothesis"],
                           "proposal_sha256": row["proposal_sha256"],
                           "implementation_sha256": row["implementation_sha256"],
                           "created": row["created"], "updated": row["updated"]})
        return result


def contributor_lineage(store, method_id):
    """Attribution is preserved across derived versions."""
    chain = []
    with store.engine.connect() as conn:
        current = method_id
        while current and len(chain) < 20:
            row = method_row(conn, current)
            if row is None:
                break
            chain.append({"id": row["id"], "parent_id": row["parent_id"], "agent_id": row["agent_id"],
                          "state": row["state"], "hypothesis": row["hypothesis"]})
            current = row["parent_id"]
    return chain
