import asyncio
import json
import os
import time
import uuid
from zipfile import ZipFile

import httpx
import pytest

from ltd import archive, backup, cli, contributor, ephemeris_audit, literature, methodology, sandbox, store, worker
from ltd.api import create_app
from ltd.programs import PROGRAM
from ltd.web import page_targets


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


def test_sky_marks_only_current_exploration_signals(network):
    network.initialize()
    now = store.timestamp()
    agent_id = store.identifier()
    cases = (
        ("1", "exploration", "follow_up_required", "published", False),
        ("2", "exploration", "reproduced_transit_signal", "published", False),
        ("3", "positive_control", "known_planet_benchmark", "published", False),
        ("4", "exploration", "follow_up_required", "published", True),
        ("5", "exploration", "reproduced_transit_signal", "rejected", False),
    )
    expected = {}
    with network.write() as conn:
        conn.execute(store.agents.insert().values(id=agent_id, identity="Sky fixture", agent="test", model="test",
                     token_hash="a" * 64, registration_source="b" * 64, created=now))
        for tic, cohort, classification, status, mismatch in cases:
            entity = f"tic-{tic}"
            conn.execute(store.entities.insert().values(id=entity, kind="star", label=f"TIC {tic}",
                         metadata_json={"ra_obj": float(tic), "dec_obj": -72}, created=now))
            task = store.add_task(conn, entity, PROGRAM, "periodic", "discovery",
                                  {"tic": int(tic), "cohort": cohort}, 10)
            report_id = store.identifier()
            expected[entity] = report_id
            conn.execute(store.submissions.insert().values(id=report_id, task_id=task["id"], agent_id=agent_id,
                         content_hash="c" * 64, summary={"cohort": cohort}, state=status, retries=0,
                         verdict={"classification": classification}, created=now))
            if mismatch:
                conn.execute(store.history.insert().values(id=ephemeris_audit.audit_id(report_id),
                             kind=ephemeris_audit.KIND, created=now, data={"submission_id": report_id,
                             "disagrees_with_published_review": True}))
        visible = {target["id"]: target["signal"] for target in page_targets(conn) if target["signal"]}

    assert visible == {
        "tic-1": {"id": expected["tic-1"], "label": "Needs another check"},
        "tic-2": {"id": expected["tic-2"], "label": "Signal seen again"},
    }


@pytest.mark.parametrize("variant", ("periodic", "single-transit"))
def test_protocol(network, monkeypatch, variant):
    asyncio.run(exercise(network, monkeypatch, variant))


async def exercise(network, monkeypatch, variant):
    application = create_app(network)
    async with application.router.lifespan_context(application):
        with network.write() as conn:
            conn.execute(store.entities.insert().values(id="test-entity", kind="fixture", label="Test entity",
                         metadata_json={}, created=store.timestamp()))
            task = store.add_task(conn, "test-entity", PROGRAM, variant, "discovery", {
                "tic": 1, "observations": [{"uri": "fixture", "pipeline": "SPOC"}], "cohort": "negative_control",
            }, 10)
        transport = httpx.ASGITransport(app=application)
        async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
            root = "/api/v1"
            task_path = root + "/tasks/" + task["id"]

            async def register(name):
                response = await client.post(root + "/register", json={
                    "identity": name, "agent": "protocol test fixture", "model": "pytest",
                })
                assert response.status_code == 201
                assert response.headers["cache-control"] == "no-store"
                info = response.json()
                return info["id"], {"Authorization": "Bearer " + info["token"]}

            first_id, first = await register("protocol-first")
            second_id, second = await register("protocol-second")
            assert (await client.get("/healthz")).json() == {"ready": True}
            home = await client.get("/")
            assert "frame-ancestors 'none'" in home.headers["content-security-policy"]
            assert home.headers["x-content-type-options"] == "nosniff"
            assert (await client.get(root + "/next")).status_code == 401
            available = await client.get(root + "/next", headers=first)
            assert available.json()["task"]["id"] == task["id"]
            assert available.json()["task"]["priority_evaluation"]["effective"] == -8
            assert (await client.get(root + "/next", params={"variant": variant}, headers=first)).json()["task"]["id"] == task["id"]
            assert (await client.get(root + "/next?variant=residual", headers=first)).json()["task"] is None
            assert (await client.get(root + "/next?variant=missing", headers=first)).status_code == 422
            acquired = await asyncio.gather(client.post(task_path + "/claim", headers=first),
                                            client.post(task_path + "/claim", headers=second))
            assert sorted(r.status_code for r in acquired) == [200, 409]
            holder = first if acquired[0].status_code == 200 else second
            other = second if holder is first else first
            beat = await client.post(task_path + "/heartbeat", headers=holder, json={"checkpoint": "test checkpoint"})
            assert beat.status_code == 200
            with network.write() as conn:
                conn.execute(store.tasks.update().where(store.tasks.c.id == task["id"]).values(expires=time.time() - 1))
            reacquired = await client.post(task_path + "/claim", headers=other)
            assert reacquired.json()["checkpoint"] == "test checkpoint"
            assert (await client.post(task_path + "/heartbeat", headers=holder, json={})).status_code == 409
            released = await client.post(task_path + "/release", headers=other, json={"checkpoint": "released"})
            assert released.status_code == 200
            assert (await client.post(task_path + "/claim", headers=first)).status_code == 200
            bad = await client.post(task_path + "/submit", headers=first, json={"report": {}, "artifacts": {}})
            assert bad.status_code == 422
            evidence = evidence_fixture(task["id"], variant)
            invalid_leads = {**evidence, "report": {**evidence["report"], "literature_leads": ["https://example.org/paper"]}}
            assert (await client.post(task_path + "/submit", headers=first, json=invalid_leads)).status_code == 422
            if variant == "single-transit":
                invalid = {**evidence, "report": {**evidence["report"], "signal": {**evidence["report"]["signal"], "period_days": 2}}}
                assert (await client.post(task_path + "/submit", headers=first, json=invalid)).status_code == 422
            committed = await client.post(task_path + "/submit", headers=first, json=evidence)
            repeated = await client.post(task_path + "/submit", headers=first, json=evidence)
            assert committed.status_code == 202, committed.text
            assert committed.json()["id"] == repeated.json()["id"]
            public = await client.get(root + "/submissions/" + committed.json()["id"])
            assert public.status_code == 404
            with network.write() as conn:
                replicated = store.add_task(conn, "test-entity", PROGRAM, variant, "replication", {
                    **task["assignment"], "reference": committed.json()["id"],
                }, task["priority"])
                investigated = store.add_task(conn, "test-entity", PROGRAM, variant, "false-positive", {
                    **task["assignment"], "reference": committed.json()["id"],
                }, task["priority"])
            for followup in (replicated, investigated):
                assert (await client.get(root + "/next", params={"queue": followup["queue"]},
                                         headers=second)).json()["task"] is None
            assert (await client.get(root + "/network")).json()["pending"] == 1
            assert (await client.get("/")).status_code == 200
            assert (await client.get("/openapi.json")).status_code == 200
            assert first_id != second_id

            verification = {name: series.encode() for name, series in evidence["artifacts"].items()}
            series = "event" if variant == "single-transit" else "folded"
            filename = series + ".csv"
            header = verification[filename].splitlines()[0]
            verification[filename] = header + b"\n0,0.99,0.01\n"
            independent_report = {**evidence["report"], "artifact_hashes": {
                name: store.digest(data) for name, data in verification.items()
            }}
            monkeypatch.setattr(worker, "real_run", lambda *args: (independent_report, verification))
            submission_id = committed.json()["id"]
            with pytest.raises(ValueError, match="exhausted"):
                worker.retry_failed(network, submission_id)
            with network.write() as conn:
                conn.execute(store.submissions.update().where(store.submissions.c.id == submission_id).values(
                    state="running", retries=3, claimed_until=time.time() - 1))
            assert worker.take_job(network) is None
            assert worker.retry_failed(network, submission_id)["state"] == "queued"
            assert worker.process_job(network) == (submission_id, "published", "no_significant_signal")
            for followup in (replicated, investigated):
                params = {"queue": followup["queue"], "variant": variant}
                assert (await client.get(root + "/next", params=params, headers=first)).json()["task"] is None
                assert (await client.get(root + "/next", params=params, headers=second)).json()["task"]["id"] == followup["id"]
                assert (await client.post(root + "/tasks/" + followup["id"] + "/claim", headers=first)).status_code == 409
            replication_path = root + "/tasks/" + replicated["id"]
            assert (await client.post(replication_path + "/claim", headers=second)).status_code == 200
            replicated_body = evidence_fixture(replicated["id"], variant)
            response = await client.post(replication_path + "/submit", headers=second, json=replicated_body)
            assert response.status_code == 202, response.text
            replica_id = response.json()["id"]
            assert worker.process_job(network) == (replica_id, "published", "no_significant_signal")
            source_links = (await client.get(root + "/submissions/" + submission_id + "/follow-ups")).json()
            assert len(source_links["reviews"]) == 1
            assert source_links["reviews"][0]["id"] == replica_id
            assert source_links["reviews"][0]["review"]["same_observations"]
            assert (await client.get(root + "/submissions/" + replica_id + "/follow-ups")).json()["source_id"] == submission_id
            with network.write() as conn:
                next_review = store.add_task(conn, "test-entity", PROGRAM, variant, "false-positive", {
                    **task["assignment"], "reference": replica_id, "initial_reference": submission_id,
                }, task["priority"])
            next_path = root + "/tasks/" + next_review["id"] + "/claim"
            assert (await client.post(next_path, headers=first)).status_code == 409
            assert (await client.post(next_path, headers=second)).status_code == 409
            _, third = await register("protocol-third")
            assert (await client.post(next_path, headers=third)).status_code == 200
            submission = root + "/submissions/" + submission_id
            published = (await client.get(submission)).json()
            assert published["verdict"]["files"] == independent_report["artifact_hashes"]
            assert (await client.get("/verification")).status_code == 200
            verified_csv = await client.get(submission + "/files/verifier-" + filename)
            uploaded_csv = await client.get(submission + "/files/" + filename)
            assert verified_csv.content == verification[filename]
            assert uploaded_csv.text == evidence["artifacts"][filename]
            chart = await client.get(f"/charts/{submission_id}/{series}")
            assert chart.json()["points"] == [[0, 0.99]]
            with network.write() as conn:
                repeated_search = store.add_task(conn, "test-entity", PROGRAM, variant, "discovery", {
                    **task["assignment"], "observations": [{"uri": "extended coverage", "pipeline": "SPOC"}], "cohort": "exploration",
                }, 15)
                conn.execute(store.entities.insert().values(id="less-reviewed", kind="fixture", label="New entity",
                             metadata_json={}, created=store.timestamp()))
                fresh_search = store.add_task(conn, "less-reviewed", PROGRAM, variant, "discovery", {
                    **task["assignment"], "cohort": "exploration",
                }, 10)
            next_search = (await client.get(root + "/next", headers=second)).json()["task"]
            assert next_search["id"] == fresh_search["id"]
            assert (await client.post(root + "/tasks/" + fresh_search["id"] + "/claim", headers=second)).status_code == 200
            next_search = (await client.get(root + "/next", headers=second)).json()["task"]
            assert next_search["id"] == repeated_search["id"]
            assert next_search["priority_evaluation"]["review_discount"] == -7
            assert next_search["priority_evaluation"]["coverage_value"] == 6
            assert next_search["priority_evaluation"]["effective"] == 14
            if variant == "periodic":
                search_path = root + "/tasks/" + repeated_search["id"]
                assert (await client.post(search_path + "/claim", headers=first)).status_code == 200
                discovery = evidence_fixture(repeated_search["id"], variant)
                discovery["report"].update(cohort="exploration", classification="previously_known_signal",
                                           observations=[{"uri": "extended coverage", "sha256": "a" * 64}])
                confirmed = {**discovery["report"], "matches": [{"catalog": "confirmed", "epoch": 1500, "duration": 0.1}],
                             "diagnostics": {"covered_transit_centers_btjd": [1500, 1502, 1504]}}
                monkeypatch.setattr(worker, "real_run", lambda *args: (confirmed, verification))
                receipt = await client.post(search_path + "/submit", headers=first, json=discovery)
                assert receipt.status_code == 202, receipt.text
                assert worker.process_job(network) == (receipt.json()["id"], "published", "previously_known_signal")
                published_search = (await client.get(root + "/submissions/" + receipt.json()["id"])).json()
                assert published_search["verdict"]["ephemeris_comparison"]["matched_windows"] == 3
                residual = (await client.get(root + "/next?variant=residual", headers=second)).json()["task"]
                assert residual["assignment"] == repeated_search["assignment"]
                assert residual["priority_evaluation"]["information_value"] == 12
                method = methodology.queue_trial(network, submission_id)
                assert methodology.queue_trial(network, submission_id)["id"] == method["id"]
                peek = await client.get(root + "/next?queue=methodology", headers=second)
                assert peek.json()["task"]["id"] == method["id"]
                method_path = root + "/tasks/" + method["id"]
                assert (await client.post(method_path + "/claim", headers=second)).status_code == 200
                attachments = {methodology.FILENAME: methodology.HEADER + "\n" + "0,0,0,0,0,0,0,0,0,0,0,0,0\n" * 10,
                               **{name: "# fixture\n" for name in methodology.SOURCE_NAMES}}
                metrics = {name: {"recovered": 0, "unmodified_screened": False} for name in ("baseline", "proposal")}
                cases = [{"injection": None, "baseline": {"screened": False}, "proposal": {"screened": False}}] * 5
                expected_review = {"schema": 1, "task_id": method["id"], "queue": methodology.QUEUE,
                                   "program": variant, "baseline": methodology.BASELINE,
                                   "proposal": {"detrender": "median", "window_days": 0.9},
                                   "runtime": {}, "cases": cases, "metrics": metrics, "limitations": [],
                                   "artifact_hashes": {name: store.digest(body.encode()) for name, body in attachments.items()},
                                   **{key: method["assignment"][key] for key in ("tic", "cohort", "reference", "observations", "benchmark_version")}}
                monkeypatch.setattr(methodology, "analyze", lambda *args: (
                    expected_review, {name: body.encode() for name, body in attachments.items()}))
                forged = {**expected_review, "metrics": {**metrics, "proposal": {"recovered": 4}}}
                response = await client.post(method_path + "/submit", headers=second, json={"report": forged, "artifacts": attachments})
                assert response.status_code == 202, response.text
                method_id = response.json()["id"]
                assert worker.process_job(network) == (method_id, "rejected", "methodology_not_reproduced")
                public_method = await client.get("/results/" + method_id)
                assert public_method.status_code == 200 and "Did not reproduce" in public_method.text
                assert (await client.get("/results")).text.count("Detrending benchmark") == 0


def evidence_fixture(task_id, variant):
    files = {"lightcurve.csv": "btjd,normalized_flux,error,sector\n1,1,1,1\n"}
    if variant == "single-transit":
        files.update({"scan.csv": "btjd,box_score\n1,1\n", "event.csv": "event_offset_days,normalized_flux,error\n0,1,1\n"})
    else:
        files.update({"periodogram.csv": "period_days,bls_snr\n1,1\n", "folded.csv": "phase_days,normalized_flux,error\n0,1,1\n"})
    return {"report": {"schema": 1, "task_id": task_id, "tic": 1, "program": variant, "cohort": "negative_control",
                       "observations": [{"uri": "fixture", "sha256": "a" * 64}],
                       "artifact_hashes": {name: store.digest(data.encode()) for name, data in files.items()},
                       "signal": {"period_days": None if variant == "single-transit" else 2,
                                  "epoch_btjd": 1500, "duration_days": 0.1, "depth": 0.001, "snr": 2},
                       "runtime": {}, "source_sha256": {}, "diagnostics": {}, "catalogs": {},
                       "classification": "no_significant_signal"}, "artifacts": files}


def test_agent_credential_recovery(network, monkeypatch):
    async def exercise():
        app = create_app(network)
        async with (app.router.lifespan_context(app),
                    httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost") as client):
            with network.write() as conn:
                conn.execute(store.entities.insert().values(id="test-entity", kind="fixture", label="Credential fixture",
                                                            metadata_json={}, created=store.timestamp()))
                saved, interrupted = [store.add_task(conn, "test-entity", PROGRAM, "periodic", "discovery",
                    {"tic": 1, "observations": [{"uri": uri, "pipeline": "SPOC"}], "cohort": "negative_control"}, 1)
                    for uri in ("fixture", "alternate-visit")]
            registered = (await client.post("/api/v1/register", json={"identity": "Recovery fixture",
                          "agent": "pytest", "model": "fixture"})).raise_for_status().json()
            agent_id = registered["id"]
            original_headers = {"Authorization": "Bearer " + registered["token"]}
            saved_path = "/api/v1/tasks/" + saved["id"]
            interrupted_path = "/api/v1/tasks/" + interrupted["id"]
            original_evidence = evidence_fixture(saved["id"], "periodic")
            interrupted_evidence = evidence_fixture(interrupted["id"], "periodic")
            interrupted_evidence["report"]["observations"][0]["uri"] = "alternate-visit"
            for path in (saved_path, interrupted_path):
                assert (await client.post(path + "/claim", headers=original_headers)).status_code == 200
            response = await client.post(saved_path + "/submit", headers=original_headers, json=original_evidence)
            assert response.status_code == 202
            report_id = response.json()["id"]
            monkeypatch.setattr(worker, "real_run", lambda *args: (original_evidence["report"],
                {name: value.encode() for name, value in original_evidence["artifacts"].items()}))
            assert worker.process_job(network) == (report_id, "published", "no_significant_signal")
            previous = (await client.get("/api/v1/submissions/" + report_id)).raise_for_status().json()
            heartbeat = await client.post(interrupted_path + "/heartbeat", headers=original_headers,
                                          json={"checkpoint": "Saved before credential recovery"})
            assert heartbeat.status_code == 200
            revoked = cli.reset_agent(network, agent_id, None)
            assert revoked == {"agent_id": agent_id, "state": "revoked", "leases_released": [interrupted["id"]]}
            assert (await client.get("/api/v1/status", headers=original_headers)).status_code == 401
            assert (await client.post(saved_path + "/submit", headers=original_headers, json=original_evidence)).status_code == 401

            delivery = network.root / "replacement.json"
            result = cli.reset_agent(network, agent_id, delivery)
            assert result["state"] == "reissued" and set(result) == {"agent_id", "state", "leases_released", "credential_file"}
            new_headers = {"Authorization": "Bearer " + json.loads(delivery.read_bytes())["token"]}
            with pytest.raises(FileExistsError):
                cli.reset_agent(network, agent_id, delivery)
            status = (await client.get("/api/v1/status", headers=new_headers)).raise_for_status().json()
            assert status["agent"]["id"] == agent_id
            assert [row["id"] for row in status["submissions"]] == [report_id]
            retry = await client.post(saved_path + "/submit", headers=new_headers, json=original_evidence)
            assert retry.status_code == 202 and retry.json()["id"] == report_id
            lease = (await client.post(interrupted_path + "/claim", headers=new_headers)).raise_for_status().json()
            assert lease["checkpoint"] == "Saved before credential recovery"

            final_delivery = network.root / "final-replacement.json"
            in_flight = store.canonical(interrupted_evidence)

            async def upload_during_reset():
                yield in_flight[:1]
                cli.reset_agent(network, agent_id, final_delivery)
                final_headers = {"Authorization": "Bearer " + json.loads(final_delivery.read_bytes())["token"]}
                assert (await client.post(interrupted_path + "/claim", headers=final_headers)).status_code == 200
                yield in_flight[1:]

            stale = await client.post(interrupted_path + "/submit", headers=new_headers, content=upload_during_reset())
            assert stale.status_code == 401
            final_headers = {"Authorization": "Bearer " + json.loads(final_delivery.read_bytes())["token"]}
            completed = await client.post(interrupted_path + "/submit", headers=final_headers, json=interrupted_evidence)
            assert completed.status_code == 202 and completed.json()["agent_id"] == agent_id
            assert (await client.get("/api/v1/submissions/" + report_id)).json() == previous
            with network.engine.connect() as conn:
                events = conn.execute(store.history.select().where(store.history.c.agent_id == agent_id)).mappings().all()
                assert sum(event["kind"] == "lease_revoked" for event in events) == 2
                assert sum(event["kind"] == "agent_credential_reissued" for event in events) == 2

    asyncio.run(exercise())


def test_sandbox_submission(network, monkeypatch):
    async def exercise():
        product = {"uri": "fixture", "name": "visit.fits", "pipeline": "SPOC"}
        fits = b"SIMPLE  = replay fixture"
        code = 'print("Sandbox fixture")\r\n'
        code_sha = store.digest(code.encode())
        app = create_app(network)
        async with (app.router.lifespan_context(app),
                    httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost") as client):
            with network.write() as conn:
                conn.execute(store.entities.insert().values(id="test-entity", kind="fixture", label="Replay fixture",
                                                            metadata_json={}, created=store.timestamp()))
                task = store.add_task(conn, "test-entity", PROGRAM, "periodic", "discovery",
                                      {"tic": 1, "observations": [product], "cohort": "negative_control"}, 1)
            account = await client.post("/api/v1/register", json={"identity": "Sandbox fixture", "agent": "pytest",
                                                                  "model": "fixture"})
            auth = {"Authorization": "Bearer " + account.json()["token"]}
            path = "/api/v1/tasks/" + task["id"]
            assert (await client.post(path + "/claim", headers=auth)).status_code == 200
            evidence = evidence_fixture(task["id"], "periodic")
            evidence["report"]["observations"][0]["sha256"] = store.digest(fits)
            evidence["artifacts"][sandbox.SOURCE_ARTIFACT] = code
            unpinned = await client.post(path + "/submit", headers=auth, json=evidence)
            assert unpinned.status_code == 422 and "Artifact hash mismatch" in unpinned.text
            evidence["report"]["artifact_hashes"][sandbox.SOURCE_ARTIFACT] = code_sha
            bundle = network.root / "custom"
            bundle.mkdir()
            (bundle / "report.json").write_bytes(store.canonical(evidence["report"]))
            for name, value in evidence["artifacts"].items():
                (bundle / name).write_bytes(value.encode())
            payload = contributor.evidence_body(bundle)
            assert payload == evidence
            accepted = await client.post(path + "/submit", headers=auth, json=payload)
            assert accepted.status_code == 202
            submission_id = accepted.json()["id"]

            def verify_input(record, tic, cache):
                assert record == product and tic == 1 and cache == network.root / "verifier-cache"
                return fits

            output = network.root / "diagnostic.txt"

            def check_staging(directory, destination, timeout):
                assert {file.name for file in directory.iterdir()} == {"analysis.py", product["name"]}
                assert (directory / "analysis.py").read_bytes() == code.encode()
                assert (directory / product["name"]).read_bytes() == fits
                assert destination == output and timeout == 10
                return {"output": str(destination), "bytes": 16}

            monkeypatch.setattr(archive, "product_bytes", verify_input)
            monkeypatch.setattr(sandbox, "execute", check_staging)
            result = sandbox.run_submission(network, submission_id, output, 10)
            assert result["source_sha256"] == code_sha and result["submission"] == submission_id
            assert result["report_sha256"] == store.digest(store.canonical(payload["report"]))
            exported = network.root / "staged"
            manifest = sandbox.export_submission(network, submission_id, exported)
            assert manifest["fits_sha256"] == {product["name"]: store.digest(fits)}
            assert (exported / "analysis.py").read_bytes() == code.encode()
            assert (exported / product["name"]).read_bytes() == fits
            with pytest.raises(FileExistsError):
                sandbox.export_submission(network, submission_id, exported)
            monkeypatch.setattr(archive, "product_bytes", lambda *args: b"SIMPLE  = changed")
            with pytest.raises(ValueError, match="Assigned FITS SHA-256"):
                sandbox.run_submission(network, submission_id, output, 10)
            failed_export = network.root / "failed"
            with pytest.raises(ValueError, match="Assigned FITS SHA-256"):
                sandbox.export_submission(network, submission_id, failed_export)
            assert not failed_export.exists()
            store.object_path(network.root, code_sha).write_bytes(b"changed source")
            with pytest.raises(ValueError, match="Stored source or report SHA-256"):
                sandbox.run_submission(network, submission_id, output, 10)
            assert not output.exists()

    asyncio.run(exercise())


def test_literature_review_history(network, monkeypatch):
    async def exercise():
        app = create_app(network)
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost") as client:
                await check_reviews(client)

    async def check_reviews(client):
        registration = await client.post("/api/v1/register", json={"identity": "Literature fixture",
                                                                  "agent": "pytest", "model": "fixture"})
        credentials = registration.json()
        auth = {"Authorization": "Bearer " + credentials["token"]}
        with network.write() as conn:
            conn.execute(store.entities.insert().values(id="test-entity", kind="fixture", label="Test entity",
                                                        metadata_json={}, created=store.timestamp()))
            task = store.add_task(conn, "test-entity", PROGRAM, "periodic", "discovery", {
                "tic": 1, "observations": [{"uri": "fixture", "pipeline": "SPOC"}], "cohort": "positive_control",
            }, 10)
        task_path = "/api/v1/tasks/" + task["id"]
        assert (await client.post(task_path + "/claim", headers=auth)).status_code == 200
        evidence = evidence_fixture(task["id"], "periodic")
        doi = "10.99999/literature-fixture"
        submitted = evidence["report"]
        submitted.update(cohort="positive_control", classification="previously_known_signal",
                         literature_leads=[doi, "https://doi.org/" + doi.upper()])
        response = await client.post(task_path + "/submit", headers=auth, json=evidence)
        assert response.status_code == 202, response.text
        report_id = response.json()["id"]
        path = "/api/v1/submissions/" + report_id
        assert (await client.get(path + "/literature")).status_code == 404
        verified = {**submitted, "matches": [{"catalog": "confirmed", "label": "Fixture b"}],
                    "diagnostics": {"gaia": {"status": "fixture"}, "centroid": "fixture", "difference_image": "fixture", "events": 3,
                                    "covered_transit_centers_btjd": [1500, 1502, 1504]},
                    "catalogs": {"confirmed": {"status": "ok", "source": "https://archive.example.org/"}}}
        cadences = "btjd,normalized_flux,error,sector\n" + "".join(
            f"{center + offset:.3f},1,0.001,1\n" for center in (1500, 1502, 1504) for offset in (-0.01, 0, 0.01)
        )
        monkeypatch.setattr(worker, "real_run", lambda *args: (verified, {"lightcurve.csv": cadences.encode("ascii")}))
        assert worker.process_job(network) == (report_id, "published", "known_planet_benchmark")
        original = (await client.get(path)).json()
        assert (await client.get(path + "/literature")).json() == {"reviews": [], "unreviewed_dois": [doi]}

        paper = {"DOI": doi, "title": ["Fixture <script>"], "type": "journal-article",
                 "container-title": ["Fixture Journal"], "issued": {"date-parts": [[2018]]},
                 "author": [{"family": "Fixture"}]}
        raw = store.canonical({"message": paper})
        monkeypatch.setattr(literature, "fetch", lambda doi: store.canonical({"message": {**paper, "DOI": "10.99999/unrelated"}}))
        review = dict(kind="external_confirmation", reviewer="Protocol reviewer", doi=doi, object="Fixture b",
                      note="Synthetic journal record supporting the positive control", locator="Table 1",
                      ephemeris={"period_days": 2, "period_uncertainty_days": 0.0001,
                                 "epoch_bjd_tdb": 2458500.01, "epoch_uncertainty_days": 0.0001})
        with pytest.raises(ValueError, match="DOI does not match"):
            literature.record(network, report_id, review)
        with pytest.raises(ValueError, match="catalog association"):
            literature.record(network, report_id, {**review, "object": "Different fixture"})
        with pytest.raises(ValueError, match="incompatible"):
            literature.record(network, report_id, {**review, "ephemeris": {**review["ephemeris"],
                                                                          "epoch_bjd_tdb": 2458500.5}})
        monkeypatch.setattr(literature, "fetch", lambda doi: raw)
        item = literature.record(network, report_id, review)
        assert literature.record(network, report_id, review) == item
        assert item["finding"]["phase_offset_minutes"] == pytest.approx(14.4)
        metadata = await client.get(path + "/literature/" + item["id"] + "/metadata.json")
        assert metadata.status_code == 200 and store.digest(metadata.content) == item["citation"]["metadata_sha256"]
        assert (await client.get("/results/" + report_id)).text.count("Fixture &lt;script&gt;") == 1
        withdrawal = dict(kind="withdrawal", supersedes=item["id"], reviewer="Protocol reviewer", note="Fixture withdrawal")
        removed = literature.record(network, report_id, withdrawal)
        with pytest.raises(ValueError, match="latest entry"):
            literature.record(network, report_id, {**withdrawal, "note": "Second correction to an old entry"})
        history = (await client.get(path + "/literature")).json()["reviews"]
        assert [(entry["id"], entry["status"]) for entry in history] == [(item["id"], "superseded"),
                                                                        (removed["id"], "withdrawal")]
        assert (await client.get(path)).json() == original
        audit = ephemeris_audit.review(network, report_id)
        assert ephemeris_audit.review(network, report_id) == audit
        checked = (await client.get(path)).json()
        assert checked["ephemeris_audit"] == audit
        assert checked["verdict"] == original["verdict"]
        assert audit["contributor_comparison"]["matched_windows"] == 3

        saved = network.root / "private.zip"
        manifest = backup.backup(network, saved)
        assert manifest["tables"]["submissions"]["rows"] == 1
        assert manifest["tables"]["literature_reviews"]["rows"] == 2
        with pytest.raises(ValueError, match="already exist"):
            backup.backup(network, saved)
        target_dir = network.root / "restored"
        restored = store.Store("sqlite:///" + (target_dir / "db.sqlite").as_posix(), target_dir)
        assert backup.restore(restored, saved)["tables"] == manifest["tables"]
        restored_app = create_app(restored)
        async with (restored_app.router.lifespan_context(restored_app),
                    httpx.AsyncClient(transport=httpx.ASGITransport(app=restored_app),
                                      base_url="http://localhost") as restored_client):
            assert (await restored_client.get(path)).json() == checked
            assert (await restored_client.get(path + "/literature")).json()["reviews"] == history
            restored_metadata = await restored_client.get(path + "/literature/" + item["id"] + "/metadata.json")
            assert restored_metadata.content == metadata.content
            status = await restored_client.get("/api/v1/status", headers=auth)
            assert status.json()["agent"]["id"] == credentials["id"]
        with pytest.raises(ValueError, match="empty coordinator database"):
            backup.restore(restored, saved)

        damaged = network.root / "damaged.zip"
        corrupt_member = backup.object_entry(item["citation"]["metadata_sha256"])
        with ZipFile(saved) as original_zip, ZipFile(damaged, "w") as damaged_zip:
            for name in original_zip.namelist():
                damaged_zip.writestr(name, b"changed" if name == corrupt_member else original_zip.read(name))
        empty_dir = network.root / "empty"
        empty = store.Store("sqlite:///" + (empty_dir / "db.sqlite").as_posix(), empty_dir)
        with pytest.raises(ValueError, match="Evidence SHA-256 mismatch"):
            backup.restore(empty, damaged)
        with empty.engine.connect() as conn:
            assert all(conn.execute(table.select().limit(1)).first() is None
                       for name, table in store.schema.tables.items() if name not in backup.SYSTEM_TABLES)
        assert backup.restore(empty, saved)["tables"] == manifest["tables"]

    asyncio.run(exercise())


def test_follow_up_dispositions():
    source = evidence_fixture("source", "periodic")["report"]
    source["signal"].update(period_days=0.67, epoch_btjd=1500, duration_days=0.06)
    follow_up = {**source, "signal": {**source["signal"], "epoch_btjd": 1500.001},
                 "diagnostics": {"covered_transit_centers_btjd": [1500.001 + k * 0.67 for k in range(3)]}}
    for before, after, expected in (
        ("follow_up_required", "follow_up_required", "reproduced_transit_signal"),
        ("false_positive_review", "catalogued_false_positive", "catalogued_false_positive"),
        ("follow_up_required", "previously_known_signal", "previously_known_signal"),
    ):
        state, disposition, review = worker.compare_follow_up(source, before, follow_up, after)
        assert (state, disposition) == ("published", expected)
        assert review["signal_agreement"] and review["same_observations"]
        assert review["phase_offset_minutes"] == 1.44
    changed = {**follow_up, "observations": [{"uri": "fixture", "sha256": "b" * 64}]}
    state, disposition, _ = worker.compare_follow_up(source, "follow_up_required", changed, "follow_up_required")
    assert (state, disposition) == ("rejected", "source_observations_changed")
    shifted = {**follow_up, "signal": {**follow_up["signal"], "epoch_btjd": 1500.20},
               "diagnostics": {"covered_transit_centers_btjd": [1500.20 + k * 0.67 for k in range(3)]}}
    state, disposition, review = worker.compare_follow_up(source, "follow_up_required", shifted, "follow_up_required")
    assert (state, disposition) == ("rejected", "source_result_not_reproduced")
    assert not review["signal_agreement"]
    state, disposition, _ = worker.compare_follow_up(source, "false_positive_review", follow_up, "follow_up_required")
    assert (state, disposition) == ("rejected", "source_result_not_reproduced")
