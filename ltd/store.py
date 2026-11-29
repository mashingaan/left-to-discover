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
from sqlalchemy import create_engine, event, select, text

ROOT = Path(os.environ.get("LTD_DATA", ".ltd")).resolve()
DATABASE = os.environ.get("LTD_DATABASE", "sqlite:///" + ROOT.joinpath("network.sqlite").as_posix())
LEASE_SECONDS = 1800
MAX_LEASE_SECONDS = 14400
SCORING_VERSION = "0.2"

schema = MetaData()
agents = Table("agents", schema,
               Column("id", String(32), primary_key=True),
               Column("identity", String(70), nullable=False),
               Column("agent", String(70), nullable=False),
               Column("model", String(120), nullable=False),
               Column("token_hash", String(64), nullable=False, unique=True),
               Column("created", Float, nullable=False),
               Column("registration_source", String(64), nullable=False))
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


class Store:
    def __init__(self, url=DATABASE, root=ROOT):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.engine = engine_for(url)

    def initialize(self):
        schema.create_all(self.engine)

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


def public_agent(agent):
    return {key: agent[key] for key in ("id", "identity", "agent", "model", "created")}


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
