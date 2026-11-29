"""Program-neutral coordination, leases and append-only contributions."""

import json
import os
import secrets
import time
import uuid
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path

from sqlalchemy import JSON, Column, Float, ForeignKey, Index, Integer, MetaData, String, Table, Text, UniqueConstraint
from sqlalchemy import create_engine, event, inspect, select, text

ROOT = Path(os.environ.get("LTD_DATA", ".ltd")).resolve()
DATABASE = os.environ.get("LTD_DATABASE", "sqlite:///" + ROOT.joinpath("network.sqlite").as_posix())
LEASE_SECONDS = 1800
MAX_LEASE_SECONDS = 14400
SCORING_VERSION = "0.3"

schema = MetaData()
researchers = Table("researchers", schema,
                    Column("id", String(32), primary_key=True),
                    Column("kind", String(16), nullable=False, index=True),
                    Column("github_id", String(32), unique=True),
                    Column("github_login", String(70)),
                    Column("avatar_url", String(300)),
                    Column("display_name", String(120), nullable=False),
                    Column("legacy_identity", String(70), unique=True),
                    Column("merged_into", String(32)),
                    Column("created", Float, nullable=False),
                    Column("updated", Float, nullable=False))
agents = Table("agents", schema,
               Column("id", String(32), primary_key=True),
               Column("identity", String(70), nullable=False),
               Column("agent", String(70), nullable=False),
               Column("model", String(120), nullable=False),
               Column("token_hash", String(64), nullable=False, unique=True),
               Column("created", Float, nullable=False),
               Column("registration_source", String(64), nullable=False),
               Column("researcher_id", ForeignKey("researchers.id"), index=True),
               Column("harness", String(64)),
               Column("model_version", String(64)),
               Column("execution_mode", String(24)))
entities = Table("entities", schema,
                 Column("id", String(90), primary_key=True),
                 Column("kind", String(32), nullable=False),
                 Column("label", String(100), nullable=False),
                 Column("metadata_json", JSON, nullable=False),
                 Column("created", Float, nullable=False))
tasks = Table("tasks", schema,
              Column("id", String(32), primary_key=True),
              Column("entity_id", ForeignKey("entities.id"), nullable=False, index=True),
              Column("program", String(40), nullable=False),
              Column("variant", String(30), nullable=False),
              Column("queue", String(30), nullable=False, index=True),
              Column("assignment", JSON, nullable=False),
              Column("dedupe_key", String(64), nullable=False, unique=True),
              Column("priority", Float, nullable=False),
              Column("state", String(20), nullable=False, index=True),
              Column("agent_id", ForeignKey("agents.id")),
              Column("leased_at", Float),
              Column("expires", Float),
              Column("checkpoint", Text),
              Column("attempts", Integer, nullable=False),
              Column("created", Float, nullable=False))
submissions = Table("submissions", schema,
                    Column("id", String(32), primary_key=True),
                    Column("task_id", ForeignKey("tasks.id"), nullable=False, unique=True),
                    Column("agent_id", ForeignKey("agents.id"), nullable=False, index=True),
                    Column("content_hash", String(64), nullable=False),
                    Column("summary", JSON, nullable=False),
                    Column("state", String(24), nullable=False, index=True),
                    Column("claimed_until", Float),
                    Column("worker_ticket", String(32)),
                    Column("retries", Integer, nullable=False),
                    Column("verdict", JSON),
                    Column("created", Float, nullable=False))
literature_reviews = Table("literature_reviews", schema,
                           Column("id", String(64), primary_key=True),
                           Column("submission_id", ForeignKey("submissions.id"), nullable=False, index=True),
                           Column("kind", String(32), nullable=False),
                           Column("reviewer", String(100), nullable=False),
                           Column("citation", JSON),
                           Column("finding", JSON, nullable=False),
                           Column("supersedes", ForeignKey("literature_reviews.id"), unique=True),
                           Column("created", Float, nullable=False))
contributions = Table("contributions", schema,
                      Column("submission_id", ForeignKey("submissions.id"), primary_key=True),
                      Column("agent_id", ForeignKey("agents.id"), nullable=False, index=True),
                      Column("kind", String(48), nullable=False),
                      Column("points", Integer, nullable=False),
                      Column("method_version", String(16), nullable=False),
                      Column("created", Float, nullable=False))
submission_attribution = Table("submission_attribution", schema,
                               Column("submission_id", ForeignKey("submissions.id"), primary_key=True),
                               Column("researcher_id", ForeignKey("researchers.id")),
                               Column("agent_id", ForeignKey("agents.id"), nullable=False, index=True),
                               Column("harness", String(64)),
                               Column("model", String(120)),
                               Column("model_version", String(64)),
                               Column("execution_mode", String(24)),
                               Column("source", String(24), nullable=False),
                               Column("created", Float, nullable=False))
oauth_states = Table("oauth_states", schema,
                     Column("state_hash", String(64), primary_key=True),
                     Column("verifier", String(128), nullable=False),
                     Column("created", Float, nullable=False),
                     Column("expires", Float, nullable=False),
                     Column("redirect_after", String(200)))
link_codes = Table("link_codes", schema,
                   Column("code_hash", String(64), primary_key=True),
                   Column("researcher_id", ForeignKey("researchers.id"), nullable=False, index=True),
                   Column("created", Float, nullable=False),
                   Column("expires", Float, nullable=False),
                   Column("attempts", Integer, nullable=False),
                   Column("used_at", Float),
                   Column("agent_id", ForeignKey("agents.id")))
settings = Table("settings", schema,
                 Column("key", String(48), primary_key=True),
                 Column("value", String(200), nullable=False))
history = Table("history", schema,
                Column("id", String(32), primary_key=True),
                Column("task_id", ForeignKey("tasks.id"), index=True),
                Column("agent_id", ForeignKey("agents.id"), index=True),
                Column("kind", String(48), nullable=False),
                Column("data", JSON, nullable=False),
                Column("created", Float, nullable=False))
rate = Table("rate_limits", schema,
             Column("key", String(110), primary_key=True),
             Column("window", Integer, primary_key=True),
             Column("hits", Integer, nullable=False))
sponsors = Table("sponsors", schema,
                 Column("id", String(32), primary_key=True),
                 Column("name", String(120), nullable=False),
                 Column("url", String(400), nullable=False),
                 Column("statement", String(240)),
                 Column("tier", String(32), nullable=False),
                 Column("status", String(20), nullable=False, index=True),
                 Column("priority", Integer, nullable=False),
                 Column("starts", Float),
                 Column("expires", Float),
                 Column("logo_sha256", String(64)),
                 Column("logo_media_type", String(40)),
                 Column("payment_id", String(32)),
                 Column("created", Float, nullable=False),
                 Column("updated", Float, nullable=False))
sponsor_payments = Table("sponsor_payments", schema,
                         Column("id", String(32), primary_key=True),
                         Column("tier", String(32), nullable=False),
                         Column("method", String(32), nullable=False),
                         Column("asset", String(16), nullable=False),
                         Column("network", String(40), nullable=False),
                         Column("address", String(128), nullable=False),
                         Column("amount_expected", String(40)),
                         Column("txid", String(128), nullable=False),
                         Column("sponsor_name", String(120), nullable=False),
                         Column("url", String(400)),
                         Column("note", String(600)),
                         Column("state", String(24), nullable=False, index=True),
                         Column("checks", JSON),
                         Column("created", Float, nullable=False),
                         Column("verified_at", Float),
                         UniqueConstraint("network", "txid", name="uq_sponsor_payment_transaction"))
Index("ix_tasks_queue_state_priority", tasks.c.queue, tasks.c.state, tasks.c.priority)


def engine_for(url):
    engine = create_engine(url, pool_pre_ping=True)
    if engine.dialect.name == "sqlite":
        @event.listens_for(engine, "connect")
        def sqlite_options(connection, _):
            connection.execute("PRAGMA foreign_keys=ON")
            connection.execute("PRAGMA busy_timeout=10000")
    return engine


# Columns added to a table that predates researcher identities. SQLAlchemy's
# create_all() never alters an existing table, so initialize() applies these
# nullable additions in place. All of them are optional, which keeps old
# snapshots, old clients and rolling upgrades valid.
ADDED_COLUMNS = {
    "agents": (("researcher_id", "VARCHAR(32)"), ("harness", "VARCHAR(64)"),
               ("model_version", "VARCHAR(64)"), ("execution_mode", "VARCHAR(24)")),
}


def migrate(engine):
    from sqlalchemy.exc import SQLAlchemyError

    inspector = inspect(engine)
    if "agents" not in inspector.get_table_names():
        return []
    existing = {column["name"] for column in inspector.get_columns("agents")}
    added = []
    for name, sql_type in ADDED_COLUMNS["agents"]:
        if name in existing:
            continue
        try:
            with engine.begin() as conn:
                conn.execute(text(f"ALTER TABLE agents ADD COLUMN {name} {sql_type}"))
        except SQLAlchemyError:
            # A concurrent start may have added the column first.
            if name not in {column["name"] for column in inspect(engine).get_columns("agents")}:
                raise
        else:
            added.append(name)
    with engine.begin() as conn:
        conn.execute(text("CREATE INDEX IF NOT EXISTS ix_agents_researcher_id ON agents (researcher_id)"))
    return added


def normalize_identity(value):
    return " ".join(str(value).split()).casefold()[:70]


def pilot_identities():
    """Documented internal pilot aliases, from data or operator configuration."""
    from .identity import documented_pilots
    return documented_pilots()


def ensure_agent_researcher(conn, agent):
    """Return the researcher owning this agent, creating the legacy grouping once."""
    if agent["researcher_id"]:
        return agent["researcher_id"]
    normalized = normalize_identity(agent["identity"])
    researcher_id = conn.execute(select(researchers.c.id).where(
        researchers.c.legacy_identity == normalized)).scalar_one_or_none()
    if researcher_id is None:
        researcher_id = identifier()
        statement = native_insert(conn, researchers).values(
            id=researcher_id, kind="pilot" if normalized in pilot_identities() else "unlinked",
            display_name=" ".join(str(agent["identity"]).split())[:120] or "Unlinked contributor",
            legacy_identity=normalized, created=timestamp(), updated=timestamp())
        conn.execute(statement.on_conflict_do_nothing(index_elements=["legacy_identity"]))
        researcher_id = conn.execute(select(researchers.c.id).where(
            researchers.c.legacy_identity == normalized)).scalar_one()
    conn.execute(agents.update().where(agents.c.id == agent["id"]).values(researcher_id=researcher_id))
    return researcher_id


def backfill_researchers(store):
    """Group pre-identity agents by their self-asserted alias, never by GitHub."""
    with store.engine.connect() as conn:
        pending = conn.execute(select(agents.c.id, agents.c.identity, agents.c.researcher_id).where(
            agents.c.researcher_id.is_(None)).order_by(agents.c.created).limit(5000)).mappings().all()
    if not pending:
        return 0
    with store.write() as conn:
        for agent in pending:
            ensure_agent_researcher(conn, agent)
    return len(pending)


def setting(conn, key):
    return conn.execute(select(settings.c.value).where(settings.c.key == key)).scalar_one_or_none()


def session_secret(store):
    """A coordinator-local signing key, created once and carried by backups."""
    with store.engine.connect() as conn:
        value = setting(conn, "session_secret")
    if value:
        return value
    with store.write() as conn:
        value = setting(conn, "session_secret")
        if value:
            return value
        value = secrets.token_hex(32)
        conn.execute(native_insert(conn, settings).values(key="session_secret", value=value)
                     .on_conflict_do_nothing(index_elements=["key"]))
        return setting(conn, "session_secret")


class Store:
    def __init__(self, url=DATABASE, root=ROOT):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.engine = engine_for(url)

    def initialize(self):
        schema.create_all(self.engine)
        migrate(self.engine)
        backfill_researchers(self)

    @contextmanager
    def write(self):
        with self.engine.begin() as conn:
            if self.engine.dialect.name == "sqlite":
                conn.execute(text("BEGIN IMMEDIATE"))
            yield conn

    def lock(self, query):
        return query.with_for_update() if self.engine.dialect.name == "postgresql" else query


def token_hash(token):
    return sha256(token.encode("utf-8")).hexdigest()


def identifier():
    return uuid.uuid4().hex


def canonical(value):
    return json.dumps(value, allow_nan=False, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def timestamp():
    return time.time()


def audit(conn, kind, task_id=None, agent_id=None, **details):
    conn.execute(history.insert().values(id=identifier(), task_id=task_id, agent_id=agent_id,
                                         kind=kind, data=details, created=timestamp()))


def digest(data):
    return sha256(data).hexdigest()


def save_object(root, data):
    checksum = digest(data)
    dest = object_path(root, checksum)
    dest.parent.mkdir(parents=True, exist_ok=True)
    if not dest.exists():
        temp = dest.with_name(f"{checksum}.{secrets.token_hex(8)}")
        try:
            temp.write_bytes(data)
            os.replace(temp, dest)
        finally:
            temp.unlink(missing_ok=True)
    return checksum


def object_path(root, checksum):
    if len(checksum) != 64 or any(ch not in "0123456789abcdef" for ch in checksum):
        raise ValueError("Invalid object SHA-256")
    return root / "objects" / checksum[:2] / checksum


def row(conn, table, key):
    return conn.execute(table.select().where(table.c.id == key)).mappings().one_or_none()


AGENT_FIELDS = ("id", "identity", "agent", "model", "created", "researcher_id", "harness",
                "model_version", "execution_mode")


def public_agent(agent):
    return {key: agent[key] for key in AGENT_FIELDS if key in agent}


def lock_agent_credential(conn, agent_id):
    query = select(agents.c.token_hash).where(agents.c.id == agent_id)
    if conn.dialect.name == "postgresql":
        # Allow concurrent audit inserts to reference this row while serializing credential changes.
        query = query.with_for_update(key_share=True)
    return conn.execute(query).scalar_one_or_none()


def reset_agent_credential(store, agent_id, replacement_hash, reissue):
    with store.write() as conn:
        if lock_agent_credential(conn, agent_id) is None:
            raise ValueError("Unknown contributor")
        leased = (tasks.c.agent_id == agent_id) & (tasks.c.state == "leased")
        query = select(tasks.c.id).where(leased).order_by(tasks.c.id)
        released = conn.execute(store.lock(query)).scalars().all()
        for task_id in released:
            conn.execute(tasks.update().where(tasks.c.id == task_id).values(
                state="open", agent_id=None, leased_at=None, expires=None))
            audit(conn, "lease_revoked", task_id, agent_id)
        conn.execute(rate.delete().where(rate.c.key == "agent:" + agent_id))
        conn.execute(agents.update().where(agents.c.id == agent_id).values(token_hash=replacement_hash))
        audit(conn, "agent_credential_reissued" if reissue else "agent_credential_revoked", agent_id=agent_id)
    return {"agent_id": agent_id, "state": "reissued" if reissue else "revoked", "leases_released": released}


def task_payload(task):
    return {key: task[key] for key in ("id", "entity_id", "program", "variant", "queue", "assignment", "priority",
                                      "state", "expires", "checkpoint", "attempts", "created")}


def native_insert(conn, table):
    if conn.dialect.name == "sqlite":
        from sqlalchemy.dialects.sqlite import insert
    else:
        from sqlalchemy.dialects.postgresql import insert
    return insert(table)


def add_task(conn, entity_id, program, variant, queue, assignment, priority):
    identity = {**assignment, "observations": [item["uri"] for item in assignment.get("observations", [])]}
    key = digest(canonical([entity_id, program, variant, queue, identity]))
    by_key = tasks.select().where(tasks.c.dedupe_key == key)
    existing = conn.execute(by_key).mappings().one_or_none()
    if existing:
        return existing
    task_id = identifier()
    statement = native_insert(conn, tasks).values(id=task_id, entity_id=entity_id, program=program, variant=variant,
                                                  queue=queue, assignment=assignment, priority=priority, state="open",
                                                  dedupe_key=key, created=timestamp(), attempts=0)
    inserted = conn.execute(statement.on_conflict_do_nothing(index_elements=[tasks.c.dedupe_key]).returning(tasks))
    inserted = inserted.mappings().one_or_none()
    if inserted is None:
        return conn.execute(by_key).mappings().one()
    audit(conn, "task_opened", task_id, queue=queue, variant=variant)
    return inserted


def consume_rate(store, key, limit, period=60):
    window = int(timestamp() // period)
    table = rate
    with store.write() as conn:
        statement = native_insert(conn, table).values(key=key, window=window, hits=1)
        statement = statement.on_conflict_do_update(index_elements=["key", "window"],
                                                     set_={"hits": table.c.hits + 1},
                                                     where=table.c.hits < limit).returning(table.c.hits)
        return conn.execute(statement).scalar() is not None
