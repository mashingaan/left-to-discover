import hashlib
import json
import os
import uuid
from zipfile import ZIP_DEFLATED, ZipFile

import pytest

from ltd import backup, identity, scoring, store
from ltd.api import create_app
from ltd.programs import PROGRAM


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


def make_agent(network, alias, model="fixture model", **extra):
    agent_id = store.identifier()
    with network.write() as conn:
        conn.execute(store.agents.insert().values(
            id=agent_id, identity=alias, agent="fixture agent", model=model,
            token_hash=store.digest(agent_id.encode("utf-8")), registration_source="a" * 64,
            created=store.timestamp(), **extra))
        store.ensure_agent_researcher(conn, store.row(conn, store.agents, agent_id))
    with network.engine.connect() as conn:
        return store.row(conn, store.agents, agent_id)


def publish(network, agent_id, tic, *, outcome="no_significant_signal", queue="discovery",
            cohort="exploration", variant="periodic", points=1, created=None, kind="negative_result"):
    created = created or store.timestamp()
    with network.write() as conn:
        entity_id = f"tic-{tic}"
        if conn.execute(store.entities.select().where(store.entities.c.id == entity_id)).first() is None:
            conn.execute(store.entities.insert().values(id=entity_id, kind="star", label=f"TIC {tic}",
                                                        metadata_json={}, created=created))
        task = store.add_task(conn, entity_id, PROGRAM, variant, queue,
                              {"tic": tic, "cohort": cohort}, 10)
        submission_id = store.identifier()
        conn.execute(store.submissions.insert().values(
            id=submission_id, task_id=task["id"], agent_id=agent_id,
            content_hash=store.digest(submission_id.encode("utf-8")),
            summary={"cohort": cohort, "variant": variant}, state="published", retries=0,
            verdict={"classification": outcome}, created=created))
        conn.execute(store.contributions.insert().values(
            submission_id=submission_id, agent_id=agent_id, kind=kind, points=points,
            method_version=store.SCORING_VERSION, created=created))
    return submission_id


def github_researcher(network, github_id, login, name=None):
    return identity.upsert(network, github_id, login, None, name)


def test_github_oauth_binds_the_stable_numeric_id(network, monkeypatch):
    network.initialize()
    monkeypatch.setenv("LTD_GITHUB_CLIENT_ID", "client-id")
    monkeypatch.setenv("LTD_GITHUB_CLIENT_SECRET", "client-secret")
    monkeypatch.setenv("LTD_PUBLIC_URL", "http://localhost:8000")
    monkeypatch.setattr(identity, "exchange_code", lambda config, code, verifier: "token")
    profile = {"id": 4242, "login": "octo", "avatar_url": "https://avatars.githubusercontent.com/u/4242?v=4",
               "name": "Octo Researcher"}
    monkeypatch.setattr(identity, "fetch_user", lambda config, token: profile)

    flow = identity.start(network)
    assert flow["url"].startswith("https://github.com/login/oauth/authorize?")
    assert "code_challenge=" in flow["url"]
    assert "client_secret" not in flow["url"]

    account, target = identity.complete(network, flow["state"], "returned-code")
    assert target == "/identity"
    assert account["github_id"] == "4242"
    assert account["kind"] == "github"
    assert account["github_login"] == "octo"

    # The state is single use: a replay cannot mint a second session.
    with pytest.raises(identity.IdentityError):
        identity.complete(network, flow["state"], "returned-code")

    # A later sign-in with the same GitHub ID updates the login, never forks the record.
    profile = {**profile, "login": "octo-renamed"}
    again, _ = identity.complete(network, identity.start(network)["state"], "second-code")
    assert again["id"] == account["id"]
    assert again["github_login"] == "octo-renamed"


def test_oauth_rejects_unknown_state_and_unsafe_avatar(network, monkeypatch):
    network.initialize()
    with pytest.raises(identity.IdentityError):
        identity.consume_state(network, "s" * 43)
    assert identity.avatar_url("https://avatars.githubusercontent.com/u/1") is not None
    assert identity.avatar_url("https://evil.example/u/1") is None
    assert identity.avatar_url("javascript:alert(1)") is None
    assert identity.avatar_url("http://avatars.githubusercontent.com/u/1") is None


def test_session_cookie_is_signed_and_expires(network):
    network.initialize()
    account = github_researcher(network, "1", "ada")
    cookie = identity.session_value(network, account["id"])
    assert identity.read_session(network, cookie)["id"] == account["id"]
    tampered = cookie[:-1] + ("0" if cookie[-1] != "0" else "1")
    assert identity.read_session(network, tampered) is None
    assert identity.read_session(network, "not-a-cookie") is None
    assert identity.read_session(network, "") is None
    assert identity.read_session(network, "f" * 32 + ".1.deadbeef") is None


def test_link_codes_are_single_use_and_cannot_reassign_verified_agents(network):
    network.initialize()
    ada = github_researcher(network, "1", "ada")
    grace = github_researcher(network, "2", "grace")
    agent = make_agent(network, "ada-agent")
    issued = identity.issue_link_code(network, ada["id"])

    linked = identity.link_agent(network, agent, issued["code"])
    assert linked["id"] == ada["id"]
    with network.engine.connect() as conn:
        assert store.row(conn, store.agents, agent["id"])["researcher_id"] == ada["id"]
    with pytest.raises(identity.IdentityError, match="already been used"):
        identity.link_agent(network, agent, issued["code"])

    second = identity.issue_link_code(network, grace["id"])
    with pytest.raises(identity.IdentityError, match="another verified researcher"):
        identity.link_agent(network, agent, second["code"])
    with network.engine.connect() as conn:
        assert store.row(conn, store.agents, agent["id"])["researcher_id"] == ada["id"]

    with pytest.raises(identity.IdentityError, match="not valid"):
        identity.link_agent(network, agent, "ZZZZZZZZ")


def test_link_code_expiry(network):
    network.initialize()
    ada = github_researcher(network, "1", "ada")
    agent = make_agent(network, "agent")
    issued = identity.issue_link_code(network, ada["id"])
    with network.write() as conn:
        conn.execute(store.link_codes.update().values(expires=store.timestamp() - 1))
    with pytest.raises(identity.IdentityError, match="expired"):
        identity.link_agent(network, agent, issued["code"])


def test_linking_merges_a_legacy_alias_group(network):
    network.initialize()
    legacy = make_agent(network, "  Misha  ")
    twin = make_agent(network, "misha")
    with network.engine.connect() as conn:
        first = store.row(conn, store.agents, legacy["id"])["researcher_id"]
        second = store.row(conn, store.agents, twin["id"])["researcher_id"]
    assert first == second, "case and spacing differences group under one unlinked record"
    publish(network, legacy["id"], 61, points=1)

    account = github_researcher(network, "7", "misha")
    issued = identity.issue_link_code(network, account["id"])
    identity.link_agent(network, legacy, issued["code"])
    with network.engine.connect() as conn:
        assert store.row(conn, store.agents, legacy["id"])["researcher_id"] == account["id"]
        assert store.row(conn, store.agents, twin["id"])["researcher_id"] == first
        assert store.row(conn, store.researchers, first)["merged_into"] is None, "a group with agents stays open"

    second = identity.issue_link_code(network, account["id"])
    identity.link_agent(network, twin, second["code"])
    with network.engine.connect() as conn:
        assert store.row(conn, store.agents, twin["id"])["researcher_id"] == account["id"]
        assert store.row(conn, store.researchers, first)["merged_into"] == account["id"]
        assert identity.leaderboard(conn)[0]["id"] == account["id"]


def test_attribution_is_snapshotted_at_submission_time(network):
    network.initialize()
    agent = make_agent(network, "agent", model="DeepSeek", harness="T3 Code", model_version="v1",
                       execution_mode="llm_agent")
    with network.write() as conn:
        conn.execute(store.entities.insert().values(id="tic-1", kind="star", label="TIC 1",
                                                    metadata_json={}, created=store.timestamp()))
        task = store.add_task(conn, "tic-1", PROGRAM, "periodic", "discovery",
                              {"tic": 1, "cohort": "exploration"}, 10)
        submission_id = store.identifier()
        conn.execute(store.submissions.insert().values(
            id=submission_id, task_id=task["id"], agent_id=agent["id"], content_hash="a" * 64,
            summary={"cohort": "exploration"}, state="queued", retries=0, created=store.timestamp()))
        identity.record_attribution(conn, submission_id, agent)
        conn.execute(store.agents.update().where(store.agents.c.id == agent["id"]).values(
            model="Claude", harness="Codex CLI"))
    with network.engine.connect() as conn:
        snapshot = identity.attribution_view(conn, submission_id)
    assert snapshot == {"model": "DeepSeek", "model_version": "v1", "harness": "T3 Code",
                        "execution_mode": "llm_agent", "source": "registration", "self_reported": True}


def test_attribution_headers_are_validated():
    from ltd.api import attribution_headers
    from starlette.requests import Request

    def request(**headers):
        raw = [(name.replace("_", "-").encode(), value.encode()) for name, value in headers.items()]
        return Request({"type": "http", "headers": raw})

    values = attribution_headers(request(x_ltd_model="GPT", x_ltd_harness="Codex CLI",
                                         x_ltd_model_version="5.2", x_ltd_execution="llm_agent"))
    assert values == {"model": "GPT", "harness": "Codex CLI", "model_version": "5.2",
                      "execution_mode": "llm_agent", "source": "headers"}
    assert attribution_headers(request())["source"] == "registration"
    from fastapi import HTTPException
    with pytest.raises(HTTPException):
        attribution_headers(request(x_ltd_execution="sentient"))


def test_leaderboard_aggregates_agents_under_one_researcher(network):
    network.initialize()
    ada = github_researcher(network, "1", "ada")
    agent_one = make_agent(network, "ada-codex")
    agent_two = make_agent(network, "ada-t3")
    with network.write() as conn:
        for agent in (agent_one, agent_two):
            conn.execute(store.agents.update().where(store.agents.c.id == agent["id"]).values(
                researcher_id=ada["id"]))
    publish(network, agent_one["id"], 1, points=1)
    publish(network, agent_two["id"], 2, points=2, outcome="catalogued_false_positive",
            kind="false_positive_resolution")
    other = make_agent(network, "solo")
    publish(network, other["id"], 3, points=1)

    with network.engine.connect() as conn:
        rows = identity.leaderboard(conn)
    assert [row["id"] for row in rows][0] == ada["id"]
    assert rows[0]["points"] == 3
    assert rows[0]["verified_reports"] == 2
    assert rows[0]["targets"] == 2
    assert rows[0]["rank"] == 1
    assert rows[1]["rank"] == 2


def test_leaderboard_windows_and_registration_do_not_score(network):
    network.initialize()
    now = store.timestamp()
    veteran = make_agent(network, "veteran")
    publish(network, veteran["id"], 11, points=1, created=now - 40 * 86400)
    fresh = make_agent(network, "fresh")
    publish(network, fresh["id"], 12, points=1, created=now - 3 * 86400)
    idle = make_agent(network, "idle")  # registration alone must not appear

    with network.engine.connect() as conn:
        all_time = {row["id"] for row in identity.leaderboard(conn, "all")}
        recent = {row["id"] for row in identity.leaderboard(conn, "30d")}
        week = {row["id"] for row in identity.leaderboard(conn, "7d")}
        veteran_id = store.row(conn, store.agents, veteran["id"])["researcher_id"]
        fresh_id = store.row(conn, store.agents, fresh["id"])["researcher_id"]
        idle_id = store.row(conn, store.agents, idle["id"])["researcher_id"]
    assert {veteran_id, fresh_id} <= all_time
    assert veteran_id not in recent and fresh_id in recent
    assert fresh_id in week
    assert idle_id not in all_time


def test_self_reported_username_is_not_a_github_identity(network):
    network.initialize()
    unlinked = make_agent(network, "octocat")
    publish(network, unlinked["id"], 21, points=1)
    account = github_researcher(network, "99", "octocat")
    linked_agent = make_agent(network, "octocat-github")
    with network.write() as conn:
        conn.execute(store.agents.update().where(store.agents.c.id == linked_agent["id"]).values(
            researcher_id=account["id"]))
    publish(network, linked_agent["id"], 22, points=1)
    with network.engine.connect() as conn:
        rows = identity.leaderboard(conn)
        unlinked_id = store.row(conn, store.agents, unlinked["id"])["researcher_id"]
    assert {row["id"] for row in rows} == {unlinked_id, account["id"]}
    kinds = {row["id"]: row["kind"] for row in rows}
    assert kinds[account["id"]] == "github"
    assert kinds[unlinked_id] == "unlinked"


def test_scoring_rules_and_repeat_search_deduplication(network):
    network.initialize()
    task = {"id": "t" * 32, "entity_id": "tic-1", "queue": "discovery", "variant": "periodic",
            "assignment": {"cohort": "exploration"}}
    assert scoring.kind_for(task, "published", "no_significant_signal") == "negative_result"
    assert scoring.kind_for(task, "published", "catalogued_false_positive") == "false_positive_resolution"
    assert scoring.kind_for(task, "published", "follow_up_required") == "follow_up_lead"
    assert scoring.kind_for(task, "published", "previously_known_signal") == "initial_detection"
    assert scoring.kind_for(task, "rejected", "no_significant_signal") == "reviewed_submission"
    assert scoring.kind_for({**task, "assignment": {"cohort": "positive_control"}}, "published",
                            "known_planet_benchmark") == "benchmark_analysis"
    assert scoring.kind_for({**task, "queue": "replication"}, "published", "reproduced_transit_signal") == "replication"
    assert scoring.kind_for({**task, "queue": "methodology"}, "published", "methodology_reproduced",
                            {"metrics": {"baseline": {"recovered": 1, "unmodified_screened": True},
                                         "proposal": {"recovered": 3, "unmodified_screened": True}}}
                            ) == "methodology_improvement"
    assert scoring.kind_for({**task, "queue": "methodology"}, "published", "methodology_reproduced",
                            {"metrics": {"baseline": {"recovered": 3, "unmodified_screened": True},
                                         "proposal": {"recovered": 3, "unmodified_screened": True}}}
                            ) == "methodology_evaluation"

    agent = make_agent(network, "farmer")
    with network.write() as conn:
        conn.execute(store.entities.insert().values(id="tic-31", kind="star", label="TIC 31",
                                                    metadata_json={}, created=store.timestamp()))
        first_task = store.add_task(conn, "tic-31", PROGRAM, "periodic", "discovery",
                                    {"tic": 31, "cohort": "exploration"}, 10)
        first = store.identifier()
        conn.execute(store.submissions.insert().values(
            id=first, task_id=first_task["id"], agent_id=agent["id"], content_hash="c" * 64,
            summary={"cohort": "exploration"}, state="published", retries=0,
            verdict={"classification": "no_significant_signal"}, created=store.timestamp()))
        kind, points, _ = scoring.award(conn, {"id": first_task["id"], "entity_id": "tic-31",
                                               "queue": "discovery", "variant": "periodic",
                                               "assignment": {"cohort": "exploration"}},
                                        {"id": first, "agent_id": agent["id"]},
                                        "published", "no_significant_signal")
        assert (kind, points) == ("negative_result", 1)
        conn.execute(store.contributions.insert().values(
            submission_id=first, agent_id=agent["id"], kind=kind, points=points,
            method_version=scoring.VERSION, created=store.timestamp()))

        second_task = store.identifier()
        conn.execute(store.tasks.insert().values(
            id=second_task, entity_id="tic-31", program=PROGRAM, variant="periodic", queue="discovery",
            assignment={"tic": 31, "cohort": "exploration", "observations": [{"uri": "repeat"}]},
            dedupe_key=store.digest(b"second"), priority=10, state="submitted", attempts=1,
            created=store.timestamp()))
        second = store.identifier()
        conn.execute(store.submissions.insert().values(
            id=second, task_id=second_task, agent_id=agent["id"], content_hash="d" * 64,
            summary={"cohort": "exploration"}, state="queued", retries=0, created=store.timestamp()))
        kind, points, note = scoring.award(conn, {"id": second_task, "entity_id": "tic-31",
                                                  "queue": "discovery", "variant": "periodic",
                                                  "assignment": {"cohort": "exploration"}},
                                           {"id": second, "agent_id": agent["id"]},
                                           "published", "no_significant_signal")
    assert (kind, points) == ("repeat_search", 0)
    assert "already earned" in note


def test_migration_adds_columns_and_backfills_without_inventing_github(network, tmp_path, monkeypatch):
    path = tmp_path / "legacy.sqlite"
    engine = store.engine_for("sqlite:///" + path.as_posix())
    with engine.begin() as conn:
        conn.exec_driver_sql(
            "CREATE TABLE agents (id VARCHAR(32) PRIMARY KEY, identity VARCHAR(70) NOT NULL, "
            "agent VARCHAR(70) NOT NULL, model VARCHAR(120) NOT NULL, token_hash VARCHAR(64) NOT NULL UNIQUE, "
            "created FLOAT NOT NULL, registration_source VARCHAR(64) NOT NULL)")
        conn.exec_driver_sql(
            "INSERT INTO agents VALUES ('a' || substr(hex(randomblob(15)), 1, 31), 'Legacy Alias', 'old client', "
            "'old model', 'hash', 1.0, 'source')")
    engine.dispose()
    monkeypatch.setenv("LTD_PILOT_IDENTITIES", "pilot team")
    legacy = store.Store("sqlite:///" + path.as_posix(), tmp_path)
    legacy.initialize()
    columns = {column["name"] for column in store.inspect(legacy.engine).get_columns("agents")}
    assert {"researcher_id", "harness", "model_version", "execution_mode"} <= columns
    with legacy.engine.connect() as conn:
        agent = conn.execute(store.agents.select()).mappings().one()
        researcher = store.row(conn, store.researchers, agent["researcher_id"])
        assert researcher["kind"] == "unlinked"
        assert researcher["github_id"] is None
        assert researcher["legacy_identity"] == "legacy alias"
    legacy.initialize()
    with legacy.engine.connect() as conn:
        assert len(conn.execute(store.researchers.select()).mappings().all()) == 1


def test_pilot_aliases_are_documented_not_guessed(network, monkeypatch):
    network.initialize()
    monkeypatch.setenv("LTD_PILOT_IDENTITIES", "Pilot Team")
    agent = make_agent(network, "Pilot Team")
    with network.engine.connect() as conn:
        researcher = store.row(conn, store.researchers, agent["researcher_id"])
    assert researcher["kind"] == "pilot"
    assert researcher["github_id"] is None
    plain = make_agent(network, "External Contributor")
    with network.engine.connect() as conn:
        assert store.row(conn, store.researchers, plain["researcher_id"])["kind"] == "unlinked"


def test_older_backup_restores_with_identity_tables_empty(network, tmp_path):
    network.initialize()
    agent = make_agent(network, "historical")
    publish(network, agent["id"], 41, points=1)
    original = tmp_path / "snapshot.zip"
    backup.backup(network, original)

    trimmed = tmp_path / "older.zip"
    dropped = {"researchers", "submission_attribution", "oauth_states", "link_codes", "settings"}
    legacy_columns = ("researcher_id", "harness", "model_version", "execution_mode")
    with ZipFile(original) as source, ZipFile(trimmed, "w", ZIP_DEFLATED) as target:
        manifest = json.loads(source.read("manifest.json"))
        manifest["tables"] = {name: entry for name, entry in manifest["tables"].items() if name not in dropped}
        rewritten = []
        for line in source.read("tables/agents.jsonl").splitlines():
            row = json.loads(line)
            for name in legacy_columns:
                row.pop(name, None)
            rewritten.append(store.canonical(row))
        agents = b"".join(line + b"\n" for line in rewritten)
        manifest["tables"]["agents"]["sha256"] = hashlib.sha256(agents).hexdigest()
        for name in source.namelist():
            if name in ("manifest.json", "tables/agents.jsonl"):
                continue
            if name.startswith("tables/") and name.split("/")[1].removesuffix(".jsonl") in dropped:
                continue
            target.writestr(name, source.read(name))
        target.writestr("tables/agents.jsonl", agents)
        target.writestr("manifest.json", json.dumps(manifest))

    restored = store.Store("sqlite:///" + (tmp_path / "restored.sqlite").as_posix(), tmp_path / "restored")
    backup.restore(restored, trimmed)
    with restored.engine.connect() as conn:
        restored_agent = conn.execute(store.agents.select()).mappings().one()
        assert restored_agent["identity"] == "historical"
        assert restored_agent["researcher_id"]
        assert conn.execute(store.researchers.select()).mappings().one()["kind"] == "unlinked"
        assert conn.execute(store.contributions.select()).mappings().one()["points"] == 1


def test_public_leaderboard_and_profile_pages(network, monkeypatch):
    import asyncio
    import httpx

    network.initialize()
    account = github_researcher(network, "5", "ada", "Ada Lovelace")
    agent = make_agent(network, "ada-agent")
    with network.write() as conn:
        conn.execute(store.agents.update().where(store.agents.c.id == agent["id"]).values(
            researcher_id=account["id"]))
    publish(network, agent["id"], 51, points=1)
    unlinked = make_agent(network, "unlinked person")
    publish(network, unlinked["id"], 52, points=1)

    async def run():
        app = create_app(network)
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
                leaderboard = await client.get("/contributors")
                assert leaderboard.status_code == 200
                assert "Ada Lovelace" in leaderboard.text
                assert "Verified" in leaderboard.text
                assert "Unlinked" in leaderboard.text
                assert "avatars.githubusercontent.com" not in leaderboard.text
                assert "img-src 'self' https://avatars.githubusercontent.com" in leaderboard.headers[
                    "content-security-policy"]
                profile = await client.get("/researchers/" + account["id"])
                assert profile.status_code == 200
                assert "Ada Lovelace" in profile.text
                assert "Score breakdown" in profile.text
                assert "github.com/ada" in profile.text
                model_view = await client.get("/contributors?view=models")
                assert model_view.status_code == 200
                assert "self-reported" in model_view.text
                week = await client.get("/contributors?period=7d")
                assert week.status_code == 200
                api = await client.get("/api/v1/leaderboard?period=7d")
                assert api.status_code == 200
                ranked = {row["id"]: row for row in api.json()["researchers"]}
                assert ranked[account["id"]]["rank"] == 1
                assert ranked[account["id"]]["verified_reports"] == 1
                assert (await client.get("/api/v1/leaderboard?period=year")).status_code == 422
                identity_page = await client.get("/identity")
                assert identity_page.status_code == 200
                assert "GitHub" in identity_page.text
                redirect = await client.get("/contributors/" + agent["id"], follow_redirects=False)
                assert redirect.status_code == 307
                assert redirect.headers["location"] == "/researchers/" + account["id"]

    asyncio.run(run())


def test_submission_records_attribution_headers(network, monkeypatch):
    import asyncio
    import httpx

    network.initialize()
    with network.write() as conn:
        conn.execute(store.entities.insert().values(id="tic-9", kind="star", label="TIC 9",
                                                    metadata_json={}, created=store.timestamp()))
        task = store.add_task(conn, "tic-9", PROGRAM, "periodic", "discovery",
                              {"tic": 9, "cohort": "exploration"}, 10)
    monkeypatch.setattr("ltd.programs.validate_submission",
                        lambda task, report, artifacts, hashes: {"cohort": "exploration", "variant": "periodic"})

    async def run():
        app = create_app(network)
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
                registered = (await client.post("/api/v1/register", json={
                    "identity": "header agent", "agent": "fixture", "model": "profile model"})).json()
                headers = {"Authorization": "Bearer " + registered["token"]}
                await client.post("/api/v1/tasks/" + task["id"] + "/claim", headers=headers)
                payload = {"report": {"schema": 1, "task_id": task["id"]}, "artifacts": {}}
                submitted = await client.post("/api/v1/tasks/" + task["id"] + "/submit", json=payload,
                                              headers={**headers, "X-LTD-Model": "GPT-5",
                                                       "X-LTD-Model-Version": "2026-08",
                                                       "X-LTD-Harness": "Codex CLI",
                                                       "X-LTD-Execution": "llm_agent"})
                assert submitted.status_code == 202, submitted.text
                with network.engine.connect() as conn:
                    row = conn.execute(store.submission_attribution.select()).mappings().one()
                assert row["model"] == "GPT-5"
                assert row["model_version"] == "2026-08"
                assert row["harness"] == "Codex CLI"
                assert row["execution_mode"] == "llm_agent"
                assert row["source"] == "headers"
                assert row["researcher_id"] == registered["researcher_id"]

                second = (await client.post("/api/v1/register", json={
                    "identity": "no headers", "agent": "fixture", "model": "profile model"})).json()
                second_headers = {"Authorization": "Bearer " + second["token"]}
                await client.post("/api/v1/tasks/" + task["id"] + "/claim", headers=second_headers)
                refused = await client.post("/api/v1/tasks/" + task["id"] + "/submit", json=payload,
                                            headers={**second_headers, "X-LTD-Execution": "sentient"})
                assert refused.status_code == 422

    asyncio.run(run())


def test_mission_counts_stars_verified_and_leads(network):
    network.initialize()
    agent = make_agent(network, "mission agent")
    publish(network, agent["id"], 71, points=1, outcome="no_significant_signal")
    publish(network, agent["id"], 72, points=1, outcome="follow_up_required", kind="follow_up_lead")
    publish(network, agent["id"], 73, points=0, outcome="known_planet_benchmark",
            cohort="positive_control", kind="benchmark_analysis")
    with network.engine.connect() as conn:
        sky = identity.mission(conn)
    assert sky["stars"] == 3
    assert sky["verified"] == 3
    assert sky["leads"] == 1, "control benchmarks are not exploration leads"
    assert sky["confirmed"] == 0, "this release cannot confirm a new planet"


def test_identity_page_closes_when_oauth_is_absent(network, monkeypatch):
    import asyncio
    import httpx

    network.initialize()
    for name in ("LTD_GITHUB_CLIENT_ID", "LTD_GITHUB_CLIENT_SECRET"):
        monkeypatch.delenv(name, raising=False)

    async def run():
        app = create_app(network)
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
                page = await client.get("/identity")
                assert page.status_code == 200
                assert "LTD_GITHUB_CLIENT_ID" in page.text
                assert "Continue with GitHub" not in page.text
                started = await client.get("/identity/github/start", follow_redirects=False)
                assert started.status_code == 303
                assert started.headers["location"].startswith("/identity?error=unavailable")

    asyncio.run(run())
