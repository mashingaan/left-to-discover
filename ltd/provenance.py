"""Import prior research as declared provenance, never as new investigation.

An import records what an earlier study measured, with its repository, commit,
date and limitations. Imported rows are marked historical so they never count
as a new search, a new evaluation or an independent replication.
"""

import json
from pathlib import Path

from sqlalchemy import func, select

from . import store as db

SCHEMA = "ltd.external-provenance/v1"
KINDS = ("prior_validation", "historical_coverage", "channel_readiness", "method_transfer")
MAX_BUNDLE_BYTES = 512 * 1024
DEFAULT_BUNDLE = Path(__file__).with_name("data") / "external" / "tess-discovery-v1.json"


def load(path=DEFAULT_BUNDLE):
    path = Path(path)
    raw = path.read_bytes()
    if len(raw) > MAX_BUNDLE_BYTES:
        raise ValueError("Provenance bundle exceeds 512 KiB")
    bundle = json.loads(raw)
    if not isinstance(bundle, dict) or bundle.get("schema") != SCHEMA:
        raise ValueError(f"Expected a {SCHEMA} bundle")
    source = bundle.get("source") or {}
    for key in ("repository", "commit", "license"):
        if not source.get(key):
            raise ValueError(f"The provenance bundle must declare source.{key}")
    records = bundle.get("records")
    if not isinstance(records, list) or not records:
        raise ValueError("The provenance bundle has no records")
    for record in records:
        if (not isinstance(record, dict) or not record.get("id") or record.get("kind") not in KINDS
                or not record.get("title") or not record.get("conclusion")):
            raise ValueError("Every provenance record needs an id, a supported kind, a title and a conclusion")
        if not str(record["id"]).startswith("ext."):
            raise ValueError("Imported identifiers must use the ext. prefix")
    return path, bundle


def _row(record, source, visibility):
    payload = {key: value for key, value in record.items() if key not in ("id", "kind", "title")}
    payload["historical_import"] = True
    payload["source_license"] = source["license"]
    return {"id": record["id"], "kind": record["kind"], "title": str(record["title"])[:200],
            "source_repository": source["repository"], "source_commit": source["commit"],
            "source_artifact": str(record.get("artifact") or record.get("receipt") or "")[:300],
            "record_date": str(record.get("date") or ""), "visibility": visibility,
            "payload": payload, "payload_sha256": db.digest(db.canonical(payload)), "created": db.timestamp()}


def import_bundle(store, path=DEFAULT_BUNDLE, visibility="public"):
    """Idempotently record a bundle. Re-importing the same content is a no-op."""
    if visibility not in ("public", "operator"):
        raise ValueError("Visibility must be public or operator")
    path, bundle = load(path)
    source = bundle["source"]
    rows = [_row(record, source, visibility) for record in bundle["records"]]
    inserted, skipped = [], 0
    with store.write() as conn:
        for row in rows:
            if conn.execute(db.provenance_records.select().where(
                    db.provenance_records.c.id == row["id"])).first():
                skipped += 1
                continue
            conn.execute(db.provenance_records.insert().values(**row))
            inserted.append(row["id"])
        conn.execute(db.provenance_imports.insert().values(
            id=db.identifier(), bundle=path.name, bundle_sha256=db.digest(db.canonical(bundle)),
            records=len(inserted), skipped=skipped, created=db.timestamp()))
        db.audit(conn, "provenance_imported", bundle=path.name, records=len(inserted), skipped=skipped)
    return {"bundle": str(path), "source": source["repository"], "commit": source["commit"],
            "imported": inserted, "skipped": skipped,
            "note": "Imported records are historical provenance. They are not new investigations."}


def import_target_coverage(store, path):
    """Operator-only import of target-level coverage rows from a private registry.

    Rows are stored with operator visibility so the public API never returns them.
    """
    path = Path(path)
    count, skipped = 0, 0
    with store.write() as conn:
        for line in path.read_bytes().splitlines():
            if not line.strip():
                continue
            row = json.loads(line)
            tic = row.get("tic_id")
            if type(tic) is not int:
                raise ValueError("Coverage rows require an integer tic_id")
            record_id = f"ext.private-coverage.{tic}"
            if conn.execute(db.provenance_records.select().where(
                    db.provenance_records.c.id == record_id)).first():
                skipped += 1
                continue
            payload = {key: row.get(key) for key in
                       ("sectors", "verdict", "gates_passed", "failed_gates", "combined_bls_snr",
                        "best_period_d", "t0_btjd", "weighted_dip_ppm", "scanned_utc", "tmag",
                        "teff_k", "rad_rsun", "dist_pc", "loeo_mean_z", "loeo_min_z")}
            payload["historical_import"] = True
            payload["private_target"] = True
            conn.execute(db.provenance_records.insert().values(
                id=record_id, kind="historical_coverage", title=f"Private initial screen TIC {tic}",
                source_repository="https://github.com/mashingaan/tess-discovery",
                source_commit="c551f4038c0529d5e925aae1e07bbefaa55e2235",
                source_artifact="registry/scanned_targets.jsonl", record_date=str(row.get("scanned_utc") or ""),
                visibility="operator", payload=payload,
                payload_sha256=db.digest(db.canonical(payload)), created=db.timestamp()))
            count += 1
        db.audit(conn, "private_coverage_imported", records=count, skipped=skipped)
    return {"imported": count, "skipped": skipped, "visibility": "operator",
            "note": "Private target-level coverage is operator-only and is never returned by the public API."}


def public_records(store, kind=None, limit=50):
    with store.engine.connect() as conn:
        query = db.provenance_records.select().where(db.provenance_records.c.visibility == "public")
        if kind:
            query = query.where(db.provenance_records.c.kind == kind)
        rows = conn.execute(query.order_by(db.provenance_records.c.id).limit(limit)).mappings()
        return [{"id": row["id"], "kind": row["kind"], "title": row["title"],
                 "source_repository": row["source_repository"], "source_commit": row["source_commit"],
                 "source_artifact": row["source_artifact"], "record_date": row["record_date"],
                 "payload": row["payload"]} for row in rows]


def record(store, record_id):
    with store.engine.connect() as conn:
        row = conn.execute(db.provenance_records.select().where(
            db.provenance_records.c.id == record_id,
            db.provenance_records.c.visibility == "public")).mappings().one_or_none()
    if row is None:
        raise ValueError("Unknown provenance record")
    return {key: row[key] for key in ("id", "kind", "title", "source_repository", "source_commit",
                                      "source_artifact", "record_date", "payload")}


def summary(store):
    with store.engine.connect() as conn:
        rows = conn.execute(select(db.provenance_records.c.kind, db.provenance_records.c.visibility,
                                   func.count()).select_from(db.provenance_records).where(
            db.provenance_records.c.visibility == "public").group_by(
            db.provenance_records.c.kind, db.provenance_records.c.visibility)).all()
        imports = conn.execute(db.provenance_imports.select().order_by(
            db.provenance_imports.c.created.desc()).limit(5)).mappings().all()
    return {"by_kind": [{"kind": kind, "visibility": visibility, "records": count}
                        for kind, visibility, count in rows],
            "imports": [{"bundle": row["bundle"], "records": row["records"], "skipped": row["skipped"],
                         "created": row["created"]} for row in imports]}
