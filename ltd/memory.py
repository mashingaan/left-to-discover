"""Persistent, machine-readable memory of recorded scientific work.

Rows are written only from reviewed submissions and trusted evaluations. A
memory entry is never inferred from a proposal, a checkpoint or an agent's
claim.
"""

import json

from sqlalchemy import select

from . import store as db

MAX_ROWS = 200
SEARCH_METHOD = "reference.{variant}.v1"


def canonical(value):
    return json.dumps(value, allow_nan=False, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def _dedupe(*parts):
    return db.digest(canonical(parts))


def _insert(conn, **values):
    key = values.pop("dedupe_key")
    existing = conn.execute(select(db.research_memory.c.id).where(
        db.research_memory.c.dedupe_key == key)).scalar_one_or_none()
    if existing:
        return existing
    row_id = db.identifier()
    conn.execute(db.research_memory.insert().values(id=row_id, dedupe_key=key, created=db.timestamp(), **values))
    return row_id


def _sectors(observations):
    return sorted({int(item["sector"]) for item in observations if item.get("sector") is not None})


def record_submission(conn, task, submission, report, verdict, state="published"):
    """Record one independently reviewed discovery or follow-up report."""
    if not verdict or verdict.get("classification") is None:
        return None
    published = state == "published"
    tic = task["assignment"].get("tic")
    observations = report.get("observations") or []
    signal = report.get("signal") or {}
    return _insert(
        conn, dedupe_key=_dedupe("submission", submission["id"]),
        entity_id=task["entity_id"], tic=tic, sectors=_sectors(observations),
        kind="search" if published else "rejected_review",
        method_id=SEARCH_METHOD.format(variant=task["variant"]), method_version="v1",
        hypothesis_key=db.digest(b"reference periodic transit search"),
        outcome=verdict["classification"],
        signal={key: signal.get(key) for key in ("period_days", "epoch_btjd", "duration_days", "depth", "snr")},
        data_sha256=[item.get("sha256") for item in observations],
        limitations=report.get("limitations") or [],
        follow_up=verdict.get("follow_up") or {},
        evidence={"submission_id": submission["id"], "task_id": task["id"], "queue": task["queue"]})


def record_evaluation(conn, method, dataset_row, metrics, comparison, checksum):
    """Record a trusted experiment. Held-out evidence stays aggregate-only."""
    split = dataset_row["split"]
    common = dict(
        method_id=method["id"], method_version=method["id"].rsplit(".", 1)[-1],
        hypothesis_key=method["hypothesis_key"], outcome=comparison["verdict"],
        limitations=method.get("limitations") or [],
        follow_up={"replicate": comparison["verdict"] in ("improved", "inconclusive_underpowered"),
                   "operator_review": comparison["verdict"] == "improved"},
        evidence={"sha256": checksum, "dataset_id": dataset_row["id"], "split": split,
                  "underpowered": comparison["underpowered"]})
    if split == "held-out":
        return _insert(conn, dedupe_key=_dedupe("evaluation", checksum), entity_id=None, tic=None,
                       sectors=[], kind="experiment_held_out", signal={}, data_sha256=[], **common)
    written = []
    for target in metrics.get("per_target") or []:
        signal = target.get("unmodified") or {}
        written.append(_insert(
            conn, dedupe_key=_dedupe("evaluation", checksum, target["tic"]),
            entity_id=f"tic-{target['tic']}", tic=target["tic"],
            sectors=sorted({int(item["sector"]) for item in _target_observations(dataset_row, target["tic"])}),
            kind="experiment",
            signal={"period_days": signal.get("period_days"), "depth_ppm": signal.get("depth_ppm"),
                    "snr": signal.get("snr"), "classification": signal.get("classification"),
                    "injection_recovered": sum(1 for row in target.get("injections", []) if row["recovered"]),
                    "injection_attempted": len(target.get("injections", []))},
            data_sha256=[item["sha256"] for item in _target_observations(dataset_row, target["tic"])],
            **common))
    return written


def _target_observations(dataset_row, tic):
    for target in dataset_row["manifest"]["targets"]:
        if target["tic"] == tic:
            return target.get("observations") or []
    return []


def public_row(row):
    return {"id": row["id"], "tic": row["tic"], "entity_id": row["entity_id"], "sectors": row["sectors"],
            "kind": row["kind"], "method_id": row["method_id"], "method_version": row["method_version"],
            "hypothesis_key": row["hypothesis_key"], "outcome": row["outcome"], "signal": row["signal"],
            "data_sha256": row["data_sha256"], "limitations": row["limitations"],
            "follow_up": row["follow_up"], "evidence": row["evidence"], "created": row["created"]}


def query(conn, *, tic=None, sector=None, method_id=None, outcome=None, hypothesis=None,
          kind=None, limit=50):
    query = db.research_memory.select()
    if tic is not None:
        query = query.where(db.research_memory.c.tic == tic)
    if method_id is not None:
        query = query.where(db.research_memory.c.method_id == method_id)
    if outcome is not None:
        query = query.where(db.research_memory.c.outcome == outcome)
    if kind is not None:
        query = query.where(db.research_memory.c.kind == kind)
    if hypothesis is not None:
        query = query.where(db.research_memory.c.hypothesis_key == db.digest(
            " ".join(hypothesis.lower().split()).encode()))
    query = query.order_by(db.research_memory.c.created.desc()).limit(MAX_ROWS)
    rows = [dict(row) for row in conn.execute(query).mappings()]
    if sector is not None:
        rows = [row for row in rows if sector in row["sectors"]]
    return rows[:max(1, min(int(limit), MAX_ROWS))]


def summary_for_task(conn, task):
    """Compact prior-work digest returned with an assignment."""
    tic = task["assignment"].get("tic")
    if tic is None:
        return {"prior_findings": 0, "findings": [], "note": "No target identifier on this assignment."}
    rows = query(conn, tic=tic, limit=5)
    return {"prior_findings": len(rows), "findings": [public_row(row) for row in rows],
            "note": ("Prior work exists for this target. Repeating a recorded search is only useful as an "
                     "intentional replication." if rows else "No recorded prior work for this target.")}
