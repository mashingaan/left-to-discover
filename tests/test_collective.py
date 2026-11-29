"""Collective research: schema, harness, lifecycle, memory, coverage and security."""

import asyncio
import json
import os
import uuid

import httpx
import numpy as np
import pytest

from ltd import (coverage, evaluation, experiment_queue, experiments, memory, provenance,
                 registry, store)
from ltd.api import create_app


@pytest.fixture
def network(tmp_path):
    pg = os.environ.get("LTD_TEST_DATABASE")
    if not pg:
        yield store.Store("sqlite:///" + (tmp_path / "db.sqlite").as_posix(), tmp_path)
        return
    schema = "t_" + uuid.uuid4().hex
    engine = store.engine_for(pg)
    with engine.begin() as conn:
        conn.exec_driver_sql(f"CREATE SCHEMA {schema}")
    separator = "&" if "?" in pg else "?"
    try:
        yield store.Store(f"{pg}{separator}options=-csearch_path%3D{schema}", tmp_path)
    finally:
        with engine.begin() as conn:
            conn.exec_driver_sql(f"DROP SCHEMA {schema} CASCADE")
        engine.dispose()


PROPOSAL = {
    "schema": experiments.SCHEMA,
    "title": "Transit-preserving Savitzky-Golay detrending",
    "hypothesis": ("Masking in-transit samples before refitting a quadratic trend preserves shallow box depth "
                   "that a median filter absorbs."),
    "baseline": experiments.BASELINE_METHOD,
    "pipeline": {"detrend": {"kind": "savgol", "window_days": 0.9, "transit_preserving": True}},
    "expected_improvement": "One more recovered injection per split.",
    "experimental_design": {"dataset": "dev", "injections_per_target": 6},
    "failure_modes": ["Interpolation removes ingress samples", "The trend still tracks long transits"],
    "reproduction": {"command": "ltd evaluate METHOD --split dev", "notes": "Deterministic"},
}


def test_proposal_schema_is_closed():
    normalized = experiments.validate_proposal(PROPOSAL)
    assert normalized["family"] == "combined"
    assert normalized["families"] == ["detrending", "transit_preserving"]
    assert normalized["experimental_design"]["dataset"] == "dev"
    assert experiments.proposal_sha256(normalized) == experiments.proposal_sha256(
        experiments.validate_proposal(PROPOSAL))

    def reject(mutate, message):
        broken = json.loads(json.dumps(PROPOSAL))
        mutate(broken)
        with pytest.raises(ValueError, match=message):
            experiments.validate_proposal(broken)

    reject(lambda p: p.update(extra=1), "Unknown proposal keys")
    reject(lambda p: p.update(schema="v1"), "schema must be")
    reject(lambda p: p.update(baseline="other"), "improve the reference")
    reject(lambda p: p["pipeline"]["detrend"].update(window_days=9), "window_days")
    reject(lambda p: p["pipeline"]["detrend"].update(kind="magic"), "Unsupported detrender")
    reject(lambda p: p["pipeline"].update(search={"durations_days": [0.05]}), "published duration grid")
    reject(lambda p: p["pipeline"].update(rejection={"min_snr": 1}), "min_snr")
    reject(lambda p: p["pipeline"].update(noise={"jitter_ppm": 100}), "requires the jitter model")
    reject(lambda p: p["experimental_design"].update(dataset="held-out"), "development split")
    reject(lambda p: p["experimental_design"].update(injections_per_target=99), "injections_per_target")
    reject(lambda p: p.update(failure_modes=[]), "failure_modes")
    reject(lambda p: p.update(hypothesis="short"), "hypothesis")
    with pytest.raises(ValueError, match="must differ"):
        experiments.validate_proposal({**PROPOSAL, "pipeline": {"detrend": dict(experiments.BASELINE["detrend"])}})


def test_reference_configuration_matches_shipped_preprocessing():
    rng = np.random.default_rng(7)
    time = 1325.0 + np.arange(6000) * (2 / 1440)
    flux = 1 + rng.normal(0, 4e-4, len(time))
    flux[::400] -= 0.004
    raw = np.column_stack((time, flux, np.full(len(time), 4e-4), np.zeros(len(time)), flux))
    labelled = np.column_stack((raw, np.ones(len(raw))))
    baseline = experiments.prepare(labelled, experiments.BASELINE)
    shipped = __import__("ltd.science", fromlist=["preprocess"]).preprocess(raw, 0.65)
    assert baseline.shape[0] == shipped.shape[0]
    assert np.allclose(baseline[:, :3], shipped)

    strict = experiments.prepare(labelled, {**experiments.BASELINE,
                                            "quality": {**experiments.BASELINE["quality"],
                                                        "sigma_clip": 3.0}})
    assert len(strict) <= len(baseline)


def _injection(index, recovered):
    return {"injection": {"period_days": 3.123, "epoch_btjd": 1400.0, "duration_days": 0.125,
                          "depth_ppm": 2000},
            "recovered": recovered, "screened": True, "period_days": 3.123, "epoch_btjd": 1400.0,
            "depth_ppm": 2000, "snr": 12.0, "events": 4, "classification": "transit_like_signal",
            "period_error_days": 0.0, "phase_error_days": 0.0, "depth_ratio": 1.0,
            "grid_cells": 100, "cadences": 1000, "baseline_days": 27.0}


def _target(tic, role, recovered, screened=False):
    unmodified = {"injection": None, "recovered": False, "screened": screened,
                  "period_days": 3.0, "epoch_btjd": 1400.0, "depth_ppm": 1000.0, "snr": 9.0,
                  "events": 4, "classification": "transit_like_signal" if screened else "no_significant_signal",
                  "grid_cells": 100, "cadences": 1000, "baseline_days": 27.0}
    injections = [_injection(index, recovered) for index in range(6)] if role in ("planet", "null") else []
    return {"tic": tic, "role": role, "label": f"TIC {tic}", "tessmag": 11.0,
            "period_days": 3.0 if role == "planet" else None,
            "epoch_btjd": 1400.0 if role == "planet" else None,
            "duration_days": 0.125 if role == "planet" else None,
            "unmodified": unmodified, "injections": injections, "seconds": 0.1}


def synthetic_split(planets=3):
    targets = [_target(1000 + index, "planet", True, screened=True) for index in range(planets)]
    targets.append(_target(2000, "binary", True))
    targets.append(_target(3000, "null", True))
    return targets


def test_metrics_and_comparison_policy():
    baseline = synthetic_split()
    for target in baseline:
        for row in target["injections"]:
            row["recovered"] = False
    proposal = json.loads(json.dumps(baseline))
    for target in proposal:
        for row in target["injections"]:
            row["recovered"] = True
    baseline_metrics = evaluation.metrics(baseline, 1.0)
    proposal_metrics = evaluation.metrics(proposal, 2.0)
    comparison = evaluation.compare(baseline, proposal, baseline_metrics, proposal_metrics)
    assert comparison["verdict"] == "improved"
    assert comparison["underpowered"] is False
    assert comparison["endpoints"]["injection_recovery"]["difference"] == [1.0, 1.0]
    assert comparison["endpoints"]["injection_recovery"]["test"]["holm_p_value"] < 0.01
    assert proposal_metrics["computational_cost"]["seconds"] == 2.0

    regressed = json.loads(json.dumps(baseline))
    for target in regressed:
        target["unmodified"]["screened"] = True
    regressed_metrics = evaluation.metrics(regressed, 1.0)
    verdict = evaluation.compare(proposal, regressed, proposal_metrics, regressed_metrics)
    assert verdict["verdict"] == "regression"
    assert verdict["endpoints"]["false_alarm"]["difference"][0] > 0

    tiny = evaluation.compare(baseline[:1], proposal[:1],
                              evaluation.metrics(baseline[:1]), evaluation.metrics(proposal[:1]))
    assert tiny["verdict"] == "inconclusive_underpowered"


def test_provenance_import_is_historical_and_idempotent(network):
    network.initialize()
    first = provenance.import_bundle(network)
    assert first["imported"] and first["skipped"] == 0
    second = provenance.import_bundle(network)
    assert second["imported"] == [] and second["skipped"] == len(first["imported"])
    records = provenance.public_records(network)
    assert {row["kind"] for row in records} >= {"prior_validation", "historical_coverage", "channel_readiness"}
    calibration = provenance.record(network, "ext.bls-gate-calibration.v1")
    assert calibration["payload"]["historical_import"] is True
    assert calibration["payload"]["commit"] == "ad545b93ec0ebc9e333136dc222ed7a2a947fcc0"
    assert "179 of 300" in json.dumps(calibration["payload"]["findings"])
    assert all(not str(row["payload"]).count("tic_id") for row in records)

    private = network.root / "scanned.jsonl"
    private.write_text(json.dumps({"tic_id": 123456789, "sectors": [1, 2],
                                   "verdict": "REJECTED_BY_FALSIFICATION", "gates_passed": 7,
                                   "failed_gates": ["gate4_leave_one_epoch_out"],
                                   "combined_bls_snr": 7.1, "best_period_d": 2.5}) + "\n")
    assert provenance.import_target_coverage(network, private)["imported"] == 1
    assert all(row["id"] != "ext.private-coverage.123456789" for row in provenance.public_records(network))
    assert provenance.summary(network)["imports"]


def test_memory_and_coverage_records():
    conn = _connection()
    task = {"id": "t" * 32, "entity_id": "tic-42", "queue": "discovery", "variant": "periodic",
            "assignment": {"tic": 42, "cohort": "exploration"}}
    submission = {"id": "s" * 32, "task_id": task["id"]}
    report = {"observations": [{"sector": 1, "sha256": "a" * 64, "start_btjd": 1325.0, "end_btjd": 1352.0}],
              "signal": {"period_days": 3.1, "epoch_btjd": 1400.0, "duration_days": 0.1, "depth": 0.001, "snr": 9},
              "settings": {"searched_period_range_days": [0.5, 11.7], "duration_grid_days": [0.045, 0.185]},
              "limitations": ["Photometric triage only"]}
    verdict = {"classification": "no_significant_signal"}
    memory.record_submission(conn, task, submission, report, verdict)
    memory.record_submission(conn, task, submission, report, verdict)
    rows = memory.query(conn, tic=42)
    assert len(rows) == 1 and rows[0]["outcome"] == "no_significant_signal"
    assert memory.query(conn, sector=1)[0]["tic"] == 42
    assert memory.query(conn, hypothesis="nothing like this") == []
    assert memory.summary_for_task(conn, task)["prior_findings"] == 1

    coverage.record_submission(conn, task, report, verdict)
    coverage.record_submission(conn, task, report, verdict)
    atlas = coverage.query(conn, tic=42)
    assert len(atlas) == 1 and atlas[0]["interpretation"] == coverage.INTERPRETATION
    assert atlas[0]["period_range_days"] == [0.5, 11.7]
    assert atlas[0]["sensitivity"]["status"] == "not_calibrated"
    assert any(gap["reason"] == "beyond the searched baseline" for gap in atlas[0]["unsearched"])


def _connection():
    from sqlalchemy import create_engine
    from ltd.store import schema
    engine = create_engine("sqlite://", poolclass=__import__("sqlalchemy").pool.StaticPool)
    schema.create_all(engine)
    return engine.connect()


def test_lifecycle_reaches_operator_review_and_rolls_back(network, monkeypatch):
    network.initialize()
    registry.ensure_reference(network)
    monkeypatch.setattr(evaluation, "build_split", lambda allocation, cache: {
        split: synthetic_split() for split in evaluation.SPLITS})
    evaluation.seal(network, network.root, salt="fixture-salt")

    def fake_run_split(targets, config, loader=None, cache=None, count=6, seed=0):
        improved = config != experiments.BASELINE
        return [_target(target["tic"], target["role"], improved, screened=target["role"] != "null")
                for target in targets]

    monkeypatch.setattr(evaluation, "run_split", fake_run_split)

    with network.write() as conn:
        conn.execute(store.agents.insert().values(id="a" * 32, identity="Author", agent="a", model="m",
                     token_hash="1" * 64, created=store.timestamp(), registration_source="x" * 64))
        conn.execute(store.agents.insert().values(id="b" * 32, identity="Replicator", agent="b", model="m",
                     token_hash="2" * 64, created=store.timestamp(), registration_source="y" * 64))
    author = {"id": "a" * 32}
    replicator = {"id": "b" * 32}
    created = registry.create(network, author, PROPOSAL)
    assert created["state"] == "proposed" and created["task_id"]
    assert registry.create(network, author, PROPOSAL)["duplicate"] is True

    dev = registry.evaluate(network, created["id"], "dev", agent_id=author["id"])
    assert dev["comparison"]["verdict"] == "improved"
    assert registry.public(network, created["id"])["state"] == "evaluated"
    with network.engine.connect() as conn:
        validation = conn.execute(store.tasks.select().where(
            store.tasks.c.queue == experiments.QUEUE,
            store.tasks.c.assignment["split"].as_string() == "validation")).mappings().one()
    assert validation["assignment"]["dataset_manifest"]["manifest"]["targets"]

    registry.evaluate(network, created["id"], "validation", agent_id=author["id"])
    state = registry.public(network, created["id"])
    assert state["state"] == "replication_required"
    with pytest.raises(ValueError, match="cannot independently replicate"):
        registry.request_replication(network, created["id"], author)
    task = registry.request_replication(network, created["id"], replicator)
    assert task["assignment"]["kind"] == "replication"
    assert task["assignment"]["seed"] != evaluation.DEFAULT_SEED

    replication = registry.evaluate(network, created["id"], "validation", agent_id=replicator["id"],
                                    kind="replication",
                                    source_evaluation_id=task["assignment"]["source_evaluation_id"],
                                    seed=task["assignment"]["seed"], task_id=task["id"])
    assert replication["comparison"]["verdict"] == "improved"
    state = registry.public(network, created["id"])
    assert state["state"] == "eligible_for_operator_review"
    kinds = {row["kind"] for row in state["credits"]}
    assert "measured_methodological_improvement" in kinds
    assert "independent_method_replication" in kinds

    with pytest.raises(ValueError, match="documented reason"):
        registry.approve(network, created["id"], "operator", "ok")
    approved = registry.approve(network, created["id"], "operator", "Replication agreed and no regression appeared.")
    assert approved["state"] == "approved" and approved["production"] is True
    assert registry.production(network)["method_id"] == created["id"]
    with pytest.raises(ValueError, match="Only a method with independent replication"):
        registry.approve(network, created["id"], "operator", "Approving the same method twice.")

    rolled = registry.rollback(network, "operator", "Demonstration rollback of the approved method.")
    assert rolled["id"] == registry.REFERENCE_ID and rolled["state"] == "approved"
    history = registry.public(network, created["id"])
    assert history["state"] == "superseded" and history["superseded_by"] == registry.REFERENCE_ID
    assert registry.contributor_lineage(network, created["id"])[0]["id"] == created["id"]
    with pytest.raises(ValueError, match="cannot be re-evaluated"):
        registry.evaluate(network, created["id"], "dev", agent_id="a" * 32)
    assert registry.production(network)["method_id"] == registry.REFERENCE_ID


def test_rejection_is_recorded_and_never_promoted(network, monkeypatch):
    network.initialize()
    registry.ensure_reference(network)
    monkeypatch.setattr(evaluation, "build_split", lambda allocation, cache: {
        split: synthetic_split() for split in evaluation.SPLITS})
    evaluation.seal(network, network.root, salt="reject-salt")
    monkeypatch.setattr(evaluation, "run_split", lambda targets, config, loader=None, cache=None, count=6, seed=0: [
        _target(target["tic"], target["role"], config == experiments.BASELINE, screened=True)
        for target in targets])
    with network.write() as conn:
        conn.execute(store.agents.insert().values(id="c" * 32, identity="Author", agent="a", model="m",
                     token_hash="3" * 64, created=store.timestamp(), registration_source="z" * 64))
    created = registry.create(network, {"id": "c" * 32}, PROPOSAL)
    result = registry.evaluate(network, created["id"], "dev", agent_id="c" * 32)
    assert result["comparison"]["verdict"] == "regression"
    assert registry.public(network, created["id"])["state"] == "rejected"
    assert registry.production(network)["method_id"] == registry.REFERENCE_ID
    with pytest.raises(ValueError, match="Only a method with independent replication"):
        registry.approve(network, created["id"], "operator", "Promoting a rejected method anyway.")
    assert any(row["kind"] == "useful_negative_result" for row in registry.public(network, created["id"])["credits"])


def test_held_out_split_is_operator_only(network, monkeypatch):
    network.initialize()
    registry.ensure_reference(network)
    monkeypatch.setattr(evaluation, "build_split", lambda allocation, cache: {
        split: synthetic_split() for split in evaluation.SPLITS})
    evaluation.seal(network, network.root, salt="heldout-salt")
    public = evaluation.public_datasets(network)
    held = next(item for item in public if item["split"] == evaluation.HELDOUT)
    assert held["sealed"] is True and "target_list" not in held
    with network.write() as conn:
        conn.execute(store.agents.insert().values(id="d" * 32, identity="Author", agent="a", model="m",
                     token_hash="4" * 64, created=store.timestamp(), registration_source="w" * 64))
    created = registry.create(network, {"id": "d" * 32}, PROPOSAL)
    with pytest.raises(ValueError, match="operator-controlled"):
        registry.evaluate(network, created["id"], evaluation.HELDOUT, agent_id="d" * 32)
    with pytest.raises(ValueError, match="operator-controlled"):
        experiment_queue.analyze({"id": "t" * 32, "variant": "periodic",
                                  "assignment": {"split": evaluation.HELDOUT}}, network.root,
                                 {"id": created["id"], "proposal": PROPOSAL,
                                  "proposal_sha256": created["proposal_sha256"]})
    # The held-out manifest is private, and even its stored metrics hide target detail.
    private = network.root / evaluation.HOLDOUT_FILE
    assert private.exists()
    if os.name != "nt":
        assert not private.stat().st_mode & 0o077
    with network.write() as conn:
        conn.execute(store.evaluations.insert().values(
            id=store.identifier(), method_id=created["id"], dataset_id=held["id"], split=evaluation.HELDOUT,
            kind="held_out", agent_id=None, seed=evaluation.DEFAULT_SEED,
            harness_version=experiments.VERSION, metrics={"n_targets": 5, "per_target": [{"tic": 1}]},
            comparison=None, evidence_sha256="0" * 64, state="recorded", operator_only=1,
            created=store.timestamp()))
    with network.engine.connect() as conn:
        row = conn.execute(store.evaluations.select().where(
            store.evaluations.c.split == evaluation.HELDOUT)).mappings().one()
    published = evaluation.public_evaluation(row, include_targets=True)
    assert "per_target" not in published["metrics"] and "per_target" not in published


def test_the_harness_declares_what_it_can_evaluate():
    """A registry that cannot hold a new algorithm must say so in its own metadata."""
    described = experiments.describe()
    assert described["tier"] == experiments.TIER
    assert described["executable_methods"] is False
    assert set(described["detectors"]) == {"bls", "tls"}
    assert "docs/phase0/method-registry.md" in described["scope_note"]


def test_publishing_the_held_out_salt_requires_retirement(network, monkeypatch):
    network.initialize()
    monkeypatch.setattr(evaluation, "build_split", lambda allocation, cache: {
        split: [dict(target) for target in targets] for split, targets in allocation.items()})
    evaluation.seal(network, network.root, salt="retirement-salt")
    with pytest.raises(ValueError, match="retires the cohort"):
        evaluation.publish_salt(network)


def test_publishing_the_salt_makes_a_sealed_split_reproducible(network, monkeypatch):
    """Without the salt only the operator can ever check a held-out number."""
    network.initialize()
    monkeypatch.setattr(evaluation, "build_split", lambda allocation, cache: {
        split: [dict(target) for target in targets] for split, targets in allocation.items()})
    sealed = evaluation.seal(network, network.root, salt="published-salt")
    assert evaluation.salt_reproduces("published-salt", sealed["commitment"])
    assert not evaluation.salt_reproduces("a-different-salt", sealed["commitment"])

    published = evaluation.publish_salt(network, retire=True)
    assert published["reproducible"] is True
    record = json.loads((network.root / evaluation.SALT_PUBLICATION).read_bytes())
    assert record["salt"] == "published-salt"
    assert evaluation.salt_reproduces(record["salt"], record["commitment"])
    expected = {split: [target["tic"] for target in targets]
                for split, targets in evaluation.allocate(record["salt"]).items()}
    assert record["splits"] == expected


def test_injection_epochs_depend_on_seed():
    rng = np.random.default_rng(11)
    time = 1325.0 + np.arange(2000) * (2 / 1440)
    flux = 1 + rng.normal(0, 4e-4, len(time))
    raw = np.column_stack((time, flux, np.full(len(time), 4e-4), np.zeros(len(time)), flux))
    target = {"role": "null", "period_days": None}
    first = evaluation._injection_cases(target, raw, 3, evaluation.DEFAULT_SEED)
    again = evaluation._injection_cases(target, raw, 3, evaluation.DEFAULT_SEED)
    other = evaluation._injection_cases(target, raw, 3, evaluation.DEFAULT_SEED + 1)
    assert first == again
    assert [case["epoch_btjd"] for case in first] != [case["epoch_btjd"] for case in other]
    for case in first:
        assert case["epoch_btjd"] < time.min() + case["period_days"]


def test_api_surface_protects_evaluation_and_replication(network, monkeypatch):
    async def exercise():
        monkeypatch.setattr(evaluation, "build_split", lambda allocation, cache: {
            split: synthetic_split() for split in evaluation.SPLITS})
        network.initialize()
        registry.ensure_reference(network)
        evaluation.seal(network, network.root, salt="api-salt")
        app = create_app(network)
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                         base_url="http://localhost") as client:
                root = "/api/v1"
                schema = (await client.get(root + "/experiment/schema")).json()
                assert schema["schema"] == experiments.SCHEMA
                assert schema["execution"].startswith("Trusted coordinator code")
                assert (await client.get(root + "/datasets")).json()["splits"][0]["split"] == "dev"

                assert (await client.post(root + "/methods", json={"proposal": PROPOSAL})).status_code == 401
                account = (await client.post(root + "/register", json={
                    "identity": "API fixture", "agent": "pytest", "model": "fixture"})).json()
                auth = {"Authorization": "Bearer " + account["token"]}
                bad = await client.post(root + "/methods", headers=auth,
                                        json={"proposal": {**PROPOSAL, "pipeline": {"detrend": {"window_days": 99}}}})
                assert bad.status_code == 422
                created = (await client.post(root + "/methods", headers=auth, json={"proposal": PROPOSAL})).json()
                assert created["state"] == "proposed" and created["task_id"]
                listed = (await client.get(root + "/methods")).json()
                assert [row["id"] for row in listed["methods"]] == [registry.REFERENCE_ID, created["id"]]
                detail = (await client.get(root + "/methods/" + created["id"])).json()
                assert detail["proposal_sha256"] == created["proposal_sha256"]
                assert detail["evaluations"] == []
                assert (await client.get(root + "/methods/ltd-missing.v1")).status_code == 404
                assert (await client.post(root + "/methods/" + created["id"] + "/replicate",
                                          json={"note": ""}, headers=auth)).status_code == 422
                task = (await client.get(root + "/next", params={"queue": "experiment"}, headers=auth)).json()["task"]
                assert task["id"] == created["task_id"]
                assert task["prior_research"]["prior_findings"] == 0
                assert "coverage_value" in task["priority_evaluation"]
                assert (await client.get(root + "/memory")).json()["findings"] == []
                assert (await client.get(root + "/coverage")).json()["interpretation"] == coverage.INTERPRETATION
                with network.write() as conn:
                    conn.execute(store.entities.insert().values(
                        id="tic-1234567", kind="star", label="TIC 1234567", metadata_json={},
                        created=store.timestamp()))
                gaps = (await client.get(root + "/coverage/gaps")).json()["gaps"]
                assert gaps and gaps[0]["gap"] == "never_searched"
                assert all(row["entity_id"] != "collective-research" for row in gaps)
                prior = (await client.get(root + "/provenance")).json()
                assert prior["records"] == []
                provenance.import_bundle(network)
                assert (await client.get(root + "/provenance/ext.channels.v1")).status_code == 200
                assert (await client.get(root + "/provenance/ext.nope.v1")).status_code == 404

    asyncio.run(exercise())


def test_split_identity_is_content_stable(network, monkeypatch, tmp_path):
    monkeypatch.setattr(evaluation, "build_split", lambda allocation, cache: {
        split: synthetic_split() for split in evaluation.SPLITS})
    network.initialize()
    first = evaluation.seal(network, network.root, salt="stable-salt")
    other = store.Store("sqlite:///" + (tmp_path / "second.sqlite").as_posix(), tmp_path / "second")
    other.initialize()
    second = evaluation.seal(other, other.root, salt="stable-salt")
    assert first["commitment"] == second["commitment"]
    assert first["splits"] == second["splits"]
    with pytest.raises(ValueError, match="already sealed"):
        evaluation.seal(network, network.root, salt="stable-salt")
    different = evaluation.allocate("another-salt")
    assert {target["tic"] for target in different["dev"]} != {
        target["tic"] for target in evaluation.allocate("stable-salt")["dev"]}


def test_rejected_experiment_claim_is_kept_but_not_counted(network, monkeypatch):
    """A claim that does not reproduce is stored as the coordinator's measurement only."""
    network.initialize()
    monkeypatch.setattr(evaluation, "build_split", lambda allocation, cache: {
        split: synthetic_split() for split in evaluation.SPLITS})
    evaluation.seal(network, network.root, salt="claim-salt")
    with network.write() as conn:
        conn.execute(store.agents.insert().values(id="f" * 32, identity="Author", agent="a", model="m",
                     token_hash="6" * 64, created=store.timestamp(), registration_source="u" * 64))
    created = registry.create(network, {"id": "f" * 32}, PROPOSAL)
    with network.engine.connect() as conn:
        task = dict(conn.execute(store.tasks.select().where(store.tasks.c.id == created["task_id"])).mappings().one())
    monkeypatch.setattr(evaluation, "run_split", lambda targets, config, loader=None, cache=None, count=6, seed=0: [
        _target(target["tic"], target["role"], config != experiments.BASELINE, screened=True)
        for target in targets])
    result, _, _ = registry.run_task(network, task, "f" * 32, advance=False)
    assert result["comparison"]["verdict"] == "improved"
    assert registry.public(network, created["id"])["state"] == "proposed"
    evaluation.mark_claim(network, result["id"], "rejected_claim")
    with network.engine.connect() as conn:
        row = conn.execute(store.evaluations.select().where(store.evaluations.c.id == result["id"])).mappings().one()
    assert row["state"] == "rejected_claim"


def test_worker_rejects_a_forged_experiment_claim(network, monkeypatch):
    """End to end: a forged metric is rejected and never enters the decision history."""
    import asyncio

    from ltd import worker

    async def exercise():
        monkeypatch.setattr(evaluation, "build_split", lambda allocation, cache: {
            split: synthetic_split() for split in evaluation.SPLITS})
        network.initialize()
        evaluation.seal(network, network.root, salt="forge-salt")
        monkeypatch.setattr(evaluation, "run_split",
                            lambda targets, config, loader=None, cache=None, count=6, seed=0: [
            _target(target["tic"], target["role"], config == experiments.BASELINE, screened=True)
            for target in targets])
        app = create_app(network)
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                         base_url="http://localhost") as client:
                account = (await client.post("/api/v1/register", json={
                    "identity": "Forge fixture", "agent": "pytest", "model": "fixture"})).json()
                auth = {"Authorization": "Bearer " + account["token"]}
                created = (await client.post("/api/v1/methods", headers=auth,
                                             json={"proposal": PROPOSAL})).json()
                path = "/api/v1/tasks/" + created["task_id"]
                task = (await client.post(path + "/claim", headers=auth)).json()
                method = {"id": task["assignment"]["method_id"],
                          "proposal": task["assignment"]["proposal"],
                          "proposal_sha256": task["assignment"]["proposal_sha256"]}
                report, files = experiment_queue.analyze(task, network.root, method)
                artifacts = {name: data.decode() for name, data in files.items()}
                forged = json.loads(json.dumps(report))
                forged["comparison"]["verdict"] = "improved"
                forged["proposal"]["injection_recovery"] = {"rate": 1.0}
                receipt = await client.post(path + "/submit", headers=auth,
                                            json={"report": forged, "artifacts": artifacts})
                assert receipt.status_code == 202, receipt.text
                assert worker.process_job(network) == (receipt.json()["id"], "rejected",
                                                       "experiment_not_reproduced")
                state = (await client.get("/api/v1/methods/" + created["id"])).json()
                assert state["state"] == "proposed"
                with network.engine.connect() as conn:
                    rows = conn.execute(store.evaluations.select().where(
                        store.evaluations.c.method_id == created["id"])).mappings().all()
                assert [row["state"] for row in rows] == ["rejected_claim"]
                assert (await client.get("/api/v1/submissions/" + receipt.json()["id"])).status_code == 200

    asyncio.run(exercise())


def test_website_does_not_publish_experiments(network, monkeypatch):
    """The web surface is unchanged: collective experiments stay on the API."""
    async def exercise():
        monkeypatch.setattr(evaluation, "build_split", lambda allocation, cache: {
            split: synthetic_split() for split in evaluation.SPLITS})
        network.initialize()
        evaluation.seal(network, network.root, salt="web-salt")
        app = create_app(network)
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                         base_url="http://localhost") as client:
                account = (await client.post("/api/v1/register", json={
                    "identity": "Web fixture", "agent": "pytest", "model": "fixture"})).json()
                auth = {"Authorization": "Bearer " + account["token"]}
                created = (await client.post("/api/v1/methods", headers=auth,
                                             json={"proposal": PROPOSAL})).json()
                with network.write() as conn:
                    submission_id = store.identifier()
                    conn.execute(store.submissions.insert().values(
                        id=submission_id, task_id=created["task_id"], agent_id=account["id"],
                        content_hash="a" * 64, summary={"report_sha256": "b" * 64, "cohort": "experiment"},
                        state="published", retries=0, created=store.timestamp(),
                        verdict={"classification": "experiment_reproduced", "report_sha256": "c" * 64}))
                assert (await client.get("/results/" + submission_id)).status_code == 404
                assert (await client.get("/results")).status_code == 200
                assert (await client.get("/reports")).status_code == 200
                assert (await client.get("/verification")).status_code == 200
                assert (await client.get("/api/v1/submissions/" + submission_id)).status_code == 200

    asyncio.run(exercise())


def test_experiment_evidence_round_trip(network, monkeypatch):
    network.initialize()
    registry.ensure_reference(network)
    monkeypatch.setattr(evaluation, "build_split", lambda allocation, cache: {
        split: synthetic_split() for split in evaluation.SPLITS})
    evaluation.seal(network, network.root, salt="roundtrip-salt")
    with network.write() as conn:
        conn.execute(store.agents.insert().values(id="e" * 32, identity="Author", agent="a", model="m",
                     token_hash="5" * 64, created=store.timestamp(), registration_source="v" * 64))
    created = registry.create(network, {"id": "e" * 32}, PROPOSAL)
    with network.engine.connect() as conn:
        task = dict(conn.execute(store.tasks.select().where(store.tasks.c.id == created["task_id"])).mappings().one())
    monkeypatch.setattr(evaluation, "run_split", lambda targets, config, loader=None, cache=None, count=6, seed=0: [
        _target(target["tic"], target["role"], config != experiments.BASELINE, screened=True)
        for target in targets])
    method = {"id": task["assignment"]["method_id"], "proposal": task["assignment"]["proposal"],
              "proposal_sha256": task["assignment"]["proposal_sha256"]}
    report, files = experiment_queue.analyze(task, network.root, method)
    artifacts = {name: data.decode() for name, data in files.items()}
    hashes = {name: store.digest(data.encode("utf-8")) for name, data in artifacts.items()}
    summary = experiment_queue.validate_submission(task, report, artifacts, hashes)
    assert summary["verdict"] == "improved"
    assert experiment_queue.agree(report, report)
    forged = json.loads(json.dumps(report))
    forged["proposal"]["proposal_sha256"] = "0" * 64
    forged["artifact_hashes"][experiment_queue.FILENAME] = "0" * 64
    assert not experiment_queue.agree(forged, report)
    with pytest.raises(ValueError, match="must match its assignment"):
        experiment_queue.validate_submission(task, {**report, "split": "validation"}, artifacts, hashes)
    with pytest.raises(ValueError, match="SHA-256 values"):
        experiment_queue.validate_submission(task, report, artifacts, {**hashes, "extra": "x"})
