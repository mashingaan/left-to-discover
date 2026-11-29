"""Run the collective methodology loop end to end on real TESS photometry.

This is a reproducible demonstration, not a survey. It uses an isolated
database and evidence directory, seals the three evaluation splits, submits a
genuine alternative method through the public protocol, has the trusted worker
recompute it, requests independent replication, records an operator held-out
evaluation and prints the accumulated research memory.

    LTD_DATA=collective-demo LTD_DATABASE=sqlite:///collective-demo/network.sqlite \
        python scripts/collective_demo.py --output docs/collective-intelligence-results.json

A negative outcome is a valid result and is preserved unchanged.
"""

import argparse
import asyncio
import json
import sys
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ltd import evaluation, experiments, experiment_queue, registry, store as db, worker  # noqa: E402
from ltd.api import create_app  # noqa: E402

DEMO_SALT = "ltd-collective-demo-v1"
PROPOSAL = {
    "schema": experiments.SCHEMA,
    "title": "Transit-preserving Savitzky-Golay detrending",
    "hypothesis": (
        "A quadratic Savitzky-Golay trend refitted after in-transit samples are replaced by interpolation "
        "preserves shallow box depth that the reference 0.65-day median filter partly absorbs, so recovery "
        "of 300-2500 ppm injections should rise without adding false alarms on quiet controls."
    ),
    "baseline": experiments.BASELINE_METHOD,
    "pipeline": {"detrend": {"kind": "savgol", "window_days": 0.9, "transit_preserving": True}},
    "expected_improvement": "At least one additional recovered injection per split, with no new false alarms.",
    "experimental_design": {"dataset": "dev", "injections_per_target": 6,
                            "notes": "Fixed injection grid. Planet hosts have their known transits masked."},
    "failure_modes": [
        "The interpolation step may remove genuine ingress samples.",
        "A quadratic trend over 0.9 days can still track long transits.",
        "The dev split is too small to resolve a one-case change.",
    ],
    "reproduction": {"command": "ltd evaluate METHOD_ID --split dev",
                     "notes": "Deterministic given the pinned FITS bytes and library versions."},
}


def submission_for(store, task, cache):
    """What a contributor computes locally, using only the public assignment."""
    method = {"id": task["assignment"]["method_id"], "proposal": task["assignment"]["proposal"],
              "proposal_sha256": task["assignment"]["proposal_sha256"]}
    report, files = experiment_queue.analyze(task, cache, method)
    return {"report": report, "artifacts": {name: data.decode("utf-8") for name, data in files.items()}}


async def run(store, output):
    cache = store.root / "demo-fits"
    app = create_app(store)
    transcript = {"steps": []}
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
            async def register(name):
                response = await client.post("/api/v1/register", json={
                    "identity": name, "agent": "collective demo", "model": "deterministic"})
                response.raise_for_status()
                info = response.json()
                return info["id"], {"Authorization": "Bearer " + info["token"]}

            author_id, author = await register("Collective demo author")
            replica_id, replicator = await register("Collective demo replicator")

            sealed = evaluation.seal(store, cache, salt=DEMO_SALT)
            # The worker normally downloads its own copies from MAST. The demo reuses the
            # sealed bytes to keep network use modest; the SHA-256 pin is still enforced.
            verifier = store.root / "verifier-cache"
            verifier.mkdir(parents=True, exist_ok=True)
            for item in cache.glob("*.fits"):
                target = verifier / item.name
                if not target.exists():
                    target.write_bytes(item.read_bytes())
            transcript["splits"] = sealed["splits"]
            transcript["steps"].append({"step": "seal", **sealed})

            created = await client.post("/api/v1/methods", json={"proposal": PROPOSAL}, headers=author)
            created.raise_for_status()
            method = created.json()
            transcript["method"] = {"id": method["id"], "state": method["state"],
                                    "proposal_sha256": method["proposal_sha256"]}

            async def execute(headers, task_id, label):
                path = "/api/v1/tasks/" + task_id
                claimed = await client.post(path + "/claim", headers=headers)
                claimed.raise_for_status()
                task = claimed.json()
                body = submission_for(store, task, cache)
                receipt = await client.post(path + "/submit", headers=headers, json=body)
                receipt.raise_for_status()
                outcome = worker.process_job(store)
                state = (await client.get("/api/v1/methods/" + method["id"])).json()
                record = {"step": label, "task_id": task_id, "split": task["assignment"]["split"],
                          "kind": task["assignment"]["kind"], "verdict": body["report"]["comparison"]["verdict"],
                          "worker": {"state": outcome[1], "disposition": outcome[2]},
                          "method_state": state["state"]}
                transcript["steps"].append(record)
                return state

            state = await execute(author, method["task_id"], "development evaluation")
            validation_task = None
            with store.engine.connect() as conn:
                row = conn.execute(db.tasks.select().where(
                    db.tasks.c.queue == experiments.QUEUE, db.tasks.c.state == "open").order_by(
                    db.tasks.c.created)).mappings().first()
            if row is not None and row["assignment"].get("split") == "validation":
                validation_task = row["id"]
                state = await execute(author, validation_task, "validation evaluation")

            replication = None
            if state["state"] == "replication_required":
                requested = await client.post("/api/v1/methods/" + method["id"] + "/replicate",
                                              json={"note": ""}, headers=replicator)
                requested.raise_for_status()
                replication = requested.json()["task"]["id"]
                state = await execute(replicator, replication, "independent replication")
            else:
                # The method did not earn a replication through validation. The operator still
                # asks for one independent recomputation, and it is recorded as operator-initiated.
                task = registry.request_replication(
                    store, method["id"], {"id": replica_id},
                    operator="demo operator",
                    reason="Demonstrate the independent replication path on real TIC photometry.")
                replication = task["id"]
                state = await execute(replicator, replication, "operator-initiated independent replication")
                transcript["steps"][-1]["operator_initiated"] = True

            held_out = registry.evaluate(store, method["id"], evaluation.HELDOUT, operator=True,
                                        cache=cache, kind="held_out")
            transcript["steps"].append({"step": "operator held-out evaluation", "split": evaluation.HELDOUT,
                                        "verdict": held_out["comparison"]["verdict"],
                                        "evidence_sha256": held_out["evidence_sha256"]})
            state = (await client.get("/api/v1/methods/" + method["id"])).json()

            approved = None
            if state["state"] == "eligible_for_operator_review":
                decision = registry.approve(store, method["id"], "demo operator",
                                            "Independent replication agreed with the validation direction and "
                                            "no false-alarm or false-positive regression was measured.")
                approved = decision["state"]
                transcript["steps"].append({"step": "operator approval", "state": approved})
                rolled = registry.rollback(store, "demo operator",
                                           "Demonstration rollback: the reference method is restored and history kept.")
                transcript["steps"].append({"step": "operator rollback", "state": rolled["state"]})

            memory = await client.get("/api/v1/memory", params={"tic": 231663901})
            coverage = await client.get("/api/v1/coverage")
            gaps = await client.get("/api/v1/coverage/gaps")
            # Step 7: a later research task retrieves what this network already recorded.
            _, later = await register("Collective demo later task")
            with store.write() as conn:
                dev_targets = evaluation.dataset(store, "dev")["manifest"]["targets"]
                target = next(item for item in dev_targets if item["role"] == "planet")
                conn.execute(db.native_insert(conn, db.entities).values(
                    id=f"tic-{target['tic']}", kind="star", label=target["label"],
                    metadata_json=target.get("metadata") or {}, created=db.timestamp()
                ).on_conflict_do_nothing(index_elements=[db.entities.c.id]))
                db.add_task(conn, f"tic-{target['tic']}", "tess-exoplanets", "periodic", "discovery",
                            {"tic": target["tic"], "observations": target["observations"],
                             "cohort": "exploration"}, 12)
            follow_on = (await client.get("/api/v1/next", headers=later)).json()
            transcript["follow_on_task"] = {
                "task_id": follow_on["task"]["id"],
                "tic": follow_on["task"]["assignment"]["tic"],
                "prior_research": follow_on["task"]["prior_research"],
                "priority_evaluation": follow_on["task"]["priority_evaluation"],
            }
            final = await client.get("/api/v1/methods/" + method["id"])
            transcript["final_state"] = final.json()["state"]
            transcript["production"] = final.json()["production"]
            transcript["evaluations"] = [{"split": row["split"], "verdict": row["comparison"]["verdict"],
                                          "underpowered": row["comparison"]["underpowered"],
                                          "evidence_sha256": row["evidence_sha256"]}
                                         for row in final.json()["evaluations"]]
            transcript["credits"] = final.json()["credits"]
            transcript["memory_sample"] = memory.json()["findings"][:3]
            transcript["coverage_sample"] = coverage.json()["coverage"][:3]
            transcript["gaps_sample"] = gaps.json()["gaps"][:3]
            transcript["contributors"] = {"author": author_id, "replicator": replica_id}
    if output is not None:
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(transcript, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    return transcript


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    store = db.Store()
    store.initialize()
    registry.ensure_reference(store)
    transcript = asyncio.run(run(store, args.output))
    print(json.dumps({key: transcript[key] for key in
                      ("final_state", "production", "evaluations", "credits")}, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
