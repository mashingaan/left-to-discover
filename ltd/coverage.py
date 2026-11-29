"""What the network has actually searched, and what it has not.

Coverage is a record of bounded searches, not a claim that a target has no
planets. Sensitivity is recorded only where injection-recovery calibrated it.
"""

import json

from sqlalchemy import select

from . import store as db

METHOD = "reference.{variant}.v1"
PROGRAM_PERIOD_MAX = 14.0
INTERPRETATION = "bounded_search_negative_is_not_absence"


def canonical(value):
    return json.dumps(value, allow_nan=False, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def _unsearched(period_min, period_max, baseline_days):
    gaps = []
    if period_min > 0.5:
        gaps.append({"period_days": [0.5, round(period_min, 3)], "reason": "below the configured grid"})
    if period_max < PROGRAM_PERIOD_MAX:
        gaps.append({"period_days": [round(period_max, 3), PROGRAM_PERIOD_MAX],
                     "reason": "beyond the searched baseline"})
    reachable = min(PROGRAM_PERIOD_MAX, baseline_days / 2.3) if baseline_days else period_max
    if reachable < PROGRAM_PERIOD_MAX:
        gaps.append({"period_days": [round(reachable, 3), PROGRAM_PERIOD_MAX],
                     "reason": "requires a longer photometric baseline"})
    return gaps


def _upsert(conn, values):
    existing = conn.execute(db.search_coverage.select().where(
        db.search_coverage.c.entity_id == values["entity_id"],
        db.search_coverage.c.method_id == values["method_id"])).mappings().one_or_none()
    if existing:
        sectors = sorted(set(existing["sectors"]) | set(values["sectors"]))
        merged = {**dict(existing), **values, "sectors": sectors,
                  "period_min_days": min(existing["period_min_days"], values["period_min_days"]),
                  "period_max_days": max(existing["period_max_days"], values["period_max_days"]),
                  "duration_min_days": min(existing["duration_min_days"], values["duration_min_days"]),
                  "duration_max_days": max(existing["duration_max_days"], values["duration_max_days"]),
                  "unsearched": _unsearched(min(existing["period_min_days"], values["period_min_days"]),
                                            max(existing["period_max_days"], values["period_max_days"]),
                                            max(existing["baseline_days"], values["baseline_days"]))}
        conn.execute(db.search_coverage.update().where(
            db.search_coverage.c.entity_id == values["entity_id"],
            db.search_coverage.c.method_id == values["method_id"]).values(**merged))
        return
    conn.execute(db.search_coverage.insert().values(**values))


def record_submission(conn, task, report, verdict):
    settings = report.get("settings") or {}
    range_ = settings.get("searched_period_range_days")
    durations = settings.get("duration_grid_days") or []
    observations = report.get("observations") or []
    if not range_ or not observations:
        return None
    starts = [item.get("start_btjd") for item in observations if item.get("start_btjd") is not None]
    ends = [item.get("end_btjd") for item in observations if item.get("end_btjd") is not None]
    baseline = (max(ends) - min(starts)) if starts and ends else 0.0
    values = {"entity_id": task["entity_id"], "method_id": METHOD.format(variant=task["variant"]),
              "tic": task["assignment"]["tic"],
              "sectors": sorted({int(item["sector"]) for item in observations}),
              "baseline_days": round(float(baseline), 4),
              "period_min_days": round(float(range_[0]), 4), "period_max_days": round(float(range_[1]), 4),
              "duration_min_days": round(float(min(durations)), 4) if durations else 0.0,
              "duration_max_days": round(float(max(durations)), 4) if durations else 0.0,
              "threshold_snr": float(settings.get("minimum_score") or settings.get("minimum_snr") or 8.0),
              "sensitivity": {"status": "not_calibrated", "note": "No injection-recovery estimate for this search."},
              "limitations": report.get("limitations") or [],
              "unsearched": _unsearched(float(range_[0]), float(range_[1]), float(baseline)),
              "interpretation": INTERPRETATION, "updated": db.timestamp()}
    _upsert(conn, values)
    return values["entity_id"]


def record_evaluation(conn, method, dataset_row, results, metrics, checksum):
    if dataset_row["split"] == "held-out":
        # Held-out targets stay operator-only; only the aggregate evaluation is stored.
        return None
    search = method["proposal"]["pipeline"]["search"]
    for target in results:
        recovered = sum(1 for row in target["injections"] if row["recovered"])
        attempted = len(target["injections"])
        baseline = float(target["unmodified"].get("baseline_days") or 0)
        reachable = min(search["period_max_days"], baseline / 2.3) if baseline else search["period_max_days"]
        values = {"entity_id": f"tic-{target['tic']}", "method_id": method["id"], "tic": target["tic"],
                  "sectors": sorted({int(item["sector"]) for item in _observations(dataset_row, target["tic"])}),
                  "baseline_days": round(baseline, 4),
                  "period_min_days": float(search["period_min_days"]),
                  "period_max_days": round(float(reachable), 4),
                  "duration_min_days": float(min(search["durations_days"])),
                  "duration_max_days": float(max(search["durations_days"])),
                  "threshold_snr": float(method["proposal"]["pipeline"]["rejection"]["min_snr"]),
                  "sensitivity": {"status": "calibrated" if attempted else "not_calibrated",
                                  "injection_attempted": attempted, "injection_recovered": recovered,
                                  "rate": (recovered / attempted) if attempted else None,
                                  "method_id": method["id"], "evidence_sha256": checksum},
                  "limitations": method.get("limitations") or [],
                  "unsearched": _unsearched(float(search["period_min_days"]), float(reachable), baseline),
                  "interpretation": INTERPRETATION, "updated": db.timestamp()}
        _upsert(conn, values)


def _observations(dataset_row, tic):
    for target in dataset_row["manifest"]["targets"]:
        if target["tic"] == tic:
            return target.get("observations") or []
    return []


def public_row(row):
    return {"entity_id": row["entity_id"], "tic": row["tic"], "method_id": row["method_id"],
            "sectors": row["sectors"], "baseline_days": row["baseline_days"],
            "period_range_days": [row["period_min_days"], row["period_max_days"]],
            "duration_range_days": [row["duration_min_days"], row["duration_max_days"]],
            "threshold_snr": row["threshold_snr"], "sensitivity": row["sensitivity"],
            "limitations": row["limitations"], "unsearched": row["unsearched"],
            "interpretation": row["interpretation"], "updated": row["updated"]}


def query(conn, *, tic=None, method_id=None, limit=50):
    query = db.search_coverage.select()
    if tic is not None:
        query = query.where(db.search_coverage.c.tic == tic)
    if method_id is not None:
        query = query.where(db.search_coverage.c.method_id == method_id)
    rows = conn.execute(query.order_by(db.search_coverage.c.updated.desc()).limit(limit)).mappings()
    return [public_row(row) for row in rows]


def gaps(conn, limit=25):
    """Rank recorded gaps in what has actually been searched."""
    targets = conn.execute(select(db.entities.c.id, db.entities.c.label).where(
        db.entities.c.kind == "star")).mappings().all()
    rows = conn.execute(db.search_coverage.select()).mappings().all()
    by_entity = {}
    for row in rows:
        by_entity.setdefault(row["entity_id"], []).append(row)
    leads = {row["tic"] for row in conn.execute(select(db.research_memory.c.tic).where(
        db.research_memory.c.outcome.in_(("follow_up_required", "reproduced_transit_signal",
                                          "false_positive_review")))).mappings() if row["tic"] is not None}
    result = []
    for entity in targets:
        tic = int(entity["id"].removeprefix("tic-")) if entity["id"].startswith("tic-") else None
        covered = by_entity.get(entity["id"], [])
        if not covered:
            result.append({"entity_id": entity["id"], "label": entity["label"], "tic": tic,
                           "gap": "never_searched", "reason": "No recorded search coverage.",
                           "score": 40 + (20 if tic in leads else 0)})
            continue
        for row in covered:
            for missing in row["unsearched"]:
                span = missing["period_days"][1] - missing["period_days"][0]
                result.append({"entity_id": entity["id"], "label": entity["label"], "tic": tic,
                               "gap": "unsearched_period_range", "period_days": missing["period_days"],
                               "reason": missing["reason"], "method_id": row["method_id"],
                               "score": round(span + (10 if tic in leads else 0), 3)})
    result.sort(key=lambda item: (-item["score"], item["entity_id"]))
    return result[:max(1, min(int(limit), 100))]
