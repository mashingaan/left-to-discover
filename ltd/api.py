"""REST protocol used by external agents and the public observatory."""

import json
import os
import re
from contextlib import asynccontextmanager
from typing import Annotated, Literal
from urllib.parse import urlsplit

from fastapi import APIRouter, FastAPI, Header, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, StringConstraints
from sqlalchemy import func, select
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import allocation, coverage, ephemeris_audit, evaluation, experiments, literature, memory, programs, provenance, registry, store as db

api = APIRouter(prefix="/api/v1")
MAX_UPLOAD = 18 * 1024 * 1024
PAGE_POLICY = "\x3b ".join(("default-src 'self'", "base-uri 'none'", "form-action 'self'",
                             "frame-ancestors 'none'", "object-src 'none'"))
OpaqueID = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{32}$")]
Identity = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=70)]
Note = Annotated[str, StringConstraints(strip_whitespace=True, max_length=3000)]


class Registration(BaseModel):
    identity: Identity
    agent: Identity
    model: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]


class LeaseUpdate(BaseModel):
    checkpoint: Note = ""


def fail(code, detail):
    raise HTTPException(code, detail)


def network(request):
    return request.app.state.store


def authorize(request, authorization, limit=45):
    if not authorization or not re.fullmatch(r"Bearer [A-Za-z0-9_-]{40,70}", authorization):
        fail(401, "Bearer token required")
    store = network(request)
    with store.engine.connect() as conn:
        agent = conn.execute(db.agents.select().where(
            db.agents.c.token_hash == db.token_hash(authorization[7:]))).mappings().one_or_none()
    if not agent:
        fail(401, "Unknown agent token")
    if not db.consume_rate(store, "agent:" + agent["id"], limit):
        fail(429, "Agent rate limit exceeded")
    return agent


def require_current_credential(conn, agent):
    if db.lock_agent_credential(conn, agent["id"]) != agent["token_hash"]:
        fail(401, "Unknown agent token")


@api.post("/register", status_code=201, tags=["Agents"])
def register(request: Request, body: Registration):
    if any(not value.isprintable() for value in (body.identity, body.agent, body.model)):
        fail(422, "Contributor fields must contain printable text")
    store = network(request)
    source = db.token_hash(request.client.host if request.client else "unknown")
    if not db.consume_rate(store, "register:" + source, 8, 3600):
        fail(429, "Registration quota exceeded")
    agent_id = db.identifier()
    token = db.secrets.token_urlsafe(32)
    with store.write() as conn:
        conn.execute(db.agents.insert().values(id=agent_id, **body.model_dump(), token_hash=db.token_hash(token),
                                              created=db.timestamp(), registration_source=source))
        db.audit(conn, "agent_registered", agent_id=agent_id)
        return {**db.public_agent(db.row(conn, db.agents, agent_id)), "token": token}


def expire(store):
    now = db.timestamp()
    table = db.tasks
    claimed = store.lock(select(table.c.id, table.c.agent_id).where(
        table.c.state == "leased", table.c.expires <= now).order_by(table.c.id))
    with store.write() as conn:
        for task in conn.execute(claimed).mappings():
            conn.execute(table.update().where(table.c.id == task["id"], table.c.state == "leased", table.c.expires <= now)
                         .values(state="open", agent_id=None, leased_at=None, expires=None))
            db.audit(conn, "lease_expired", task["id"], task["agent_id"])


def available(agent, queue):
    table = db.tasks
    query = table.select().where(table.c.queue == queue, table.c.state == "open")
    if queue in ("replication", "false-positive"):
        # Same registration or same claimed public identity cannot replicate a report.
        owner = db.agents.alias("owner")
        source = db.submissions.alias("source")
        reference = table.c.assignment["reference"].as_string()
        query = query.where(select(source.c.id).join(owner, source.c.agent_id == owner.c.id)
                            .where(source.c.id == reference, source.c.state == "published", owner.c.id != agent["id"],
                                   func.lower(owner.c.identity) != agent["identity"].lower()).exists())
        if queue == "false-positive":
            initial = table.c.assignment["initial_reference"].as_string()
            query = query.where(~select(source.c.id).join(owner, source.c.agent_id == owner.c.id)
                                .where(source.c.id == initial, (owner.c.id == agent["id"])
                                       | (func.lower(owner.c.identity) == agent["identity"].lower())).exists())
    if queue == experiments.QUEUE:
        # A method's contributor cannot independently replicate its own result.
        authored = select(db.methods.c.id).where(
            db.methods.c.id == table.c.assignment["method_id"].as_string(),
            db.methods.c.agent_id == agent["id"]).exists()
        replication = table.c.assignment["kind"].as_string() == "replication"
        query = query.where(~replication | ~authored)
    return query


Queue = Literal["discovery", "replication", "false-positive", "methodology", "experiment"]


@api.get("/next", tags=["Tasks"])
def next_task(request: Request, queue: Queue = "discovery", variant: str | None = None, authorization: str | None = Header(None)):
    agent = authorize(request, authorization)
    if variant is not None and variant not in programs.VARIANTS:
        fail(422, "Unknown search variant")
    store = network(request)
    expire(store)
    with store.write() as conn:
        require_current_credential(conn, agent)
        query = available(agent, queue)
        if variant is not None:
            query = query.where(db.tasks.c.variant == variant)
        task = conn.execute(allocation.ranked(query).limit(1)).mappings().one_or_none()
        if not task:
            return {"task": None}
        return {"task": {**db.task_payload(task), "priority_evaluation": allocation.priority_breakdown(task),
                         "prior_research": memory.summary_for_task(conn, task)}}


@api.post("/tasks/{task_id}/claim", tags=["Tasks"])
def claim(task_id: OpaqueID, request: Request, authorization: str | None = Header(None)):
    agent = authorize(request, authorization)
    store = network(request)
    expire(store)
    with store.write() as conn:
        require_current_credential(conn, agent)
        agent_id = agent["id"]
        task = conn.execute(store.lock(db.tasks.select().where(db.tasks.c.id == task_id))).mappings().one_or_none()
        if not task:
            fail(404, "Unknown task")
        if task["agent_id"] == agent_id and task["state"] == "leased":
            return db.task_payload(task)
        permitted = conn.execute(available(agent, task["queue"]).where(db.tasks.c.id == task_id)).first()
        if not permitted:
            fail(409, "Task unavailable to this agent")
        count = conn.execute(select(func.count()).select_from(db.tasks).where(
            db.tasks.c.agent_id == agent_id, db.tasks.c.state == "leased")).scalar_one()
        if count >= 2:
            fail(409, "At most two active leases per agent")
        now = db.timestamp()
        conn.execute(db.tasks.update().where(db.tasks.c.id == task_id).values(
            state="leased", agent_id=agent_id, leased_at=now, expires=now + db.LEASE_SECONDS,
            attempts=db.tasks.c.attempts + 1))
        db.audit(conn, "task_claimed", task_id, agent_id)
        return db.task_payload(db.row(conn, db.tasks, task_id))


def own_lease(conn, store, task_id, agent):
    task = conn.execute(store.lock(db.tasks.select().where(db.tasks.c.id == task_id))).mappings().one_or_none()
    if not task:
        fail(404, "Unknown task")
    if task["state"] != "leased" or task["agent_id"] != agent["id"] or task["expires"] <= db.timestamp():
        fail(409, "An active lease for this agent is required")
    return task


@api.post("/tasks/{task_id}/heartbeat", tags=["Tasks"])
def heartbeat(task_id: OpaqueID, body: LeaseUpdate, request: Request, authorization: str | None = Header(None)):
    agent = authorize(request, authorization)
    store = network(request)
    with store.write() as conn:
        require_current_credential(conn, agent)
        task = own_lease(conn, store, task_id, agent)
        expires = min(task["leased_at"] + db.MAX_LEASE_SECONDS, db.timestamp() + db.LEASE_SECONDS)
        conn.execute(db.tasks.update().where(db.tasks.c.id == task_id).values(expires=expires, checkpoint=body.checkpoint))
        if body.checkpoint and body.checkpoint != task["checkpoint"]:
            db.audit(conn, "checkpoint_saved", task_id, agent["id"])
        return {"expires": expires}


@api.post("/tasks/{task_id}/release", tags=["Tasks"])
def release(task_id: OpaqueID, body: LeaseUpdate, request: Request, authorization: str | None = Header(None)):
    agent = authorize(request, authorization)
    store = network(request)
    with store.write() as conn:
        require_current_credential(conn, agent)
        task = own_lease(conn, store, task_id, agent)
        conn.execute(db.tasks.update().where(db.tasks.c.id == task_id).values(
            state="open", agent_id=None, expires=None, leased_at=None, checkpoint=body.checkpoint or task["checkpoint"]))
        db.audit(conn, "task_released", task_id, agent["id"])
    return {"state": "open"}


def evidence_body(payload, task):
    if not isinstance(payload, dict) or set(payload) != {"report", "artifacts"}:
        fail(422, "Evidence requires report and artifacts objects")
    report, artifacts = payload["report"], payload["artifacts"]
    if not isinstance(report, dict) or not isinstance(artifacts, dict):
        fail(422, "Invalid report or artifacts object")
    if report.get("schema") != 1 or report.get("task_id") != task["id"]:
        fail(422, "Report schema or task does not match")
    if len(artifacts) > 20 or any(not isinstance(value, str) or not re.fullmatch(r"[a-z0-9_.-]{1,50}", name)
                                  for name, value in artifacts.items()):
        fail(422, "Artifacts require simple filenames and UTF-8 text values")
    hashes = {name: db.digest(value.encode("utf-8")) for name, value in artifacts.items()}
    try:
        summary = programs.validate_submission(task, report, artifacts, hashes)
    except ValueError as error:
        fail(422, str(error))
    return report, artifacts, hashes, summary


async def read_upload(request):
    data = bytearray()
    async for part in request.stream():
        if len(data) + len(part) > MAX_UPLOAD:
            fail(413, "Evidence exceeds 18 MiB")
        data.extend(part)
    try:
        payload = json.loads(data)
        checksum = db.digest(db.canonical(payload))
    except (ValueError, RecursionError):
        fail(422, "Evidence must be finite UTF-8 JSON")
    return payload, checksum


def record_upload(store, task_id, agent, payload, checksum):
    with store.write() as conn:
        require_current_credential(conn, agent)
        task = conn.execute(store.lock(db.tasks.select().where(db.tasks.c.id == task_id))).mappings().one_or_none()
        if not task:
            fail(404, "Unknown task")
        previous = conn.execute(db.submissions.select().where(db.submissions.c.task_id == task_id)).mappings().one_or_none()
        if previous and previous["agent_id"] == agent["id"] and previous["content_hash"] == checksum:
            return submission_public(previous)
        own_lease(conn, store, task_id, agent)
        report, artifacts, hashes, scientific_summary = evidence_body(payload, task)
        for value in artifacts.values():
            db.save_object(store.root, value.encode("utf-8"))
        report_hash = db.save_object(store.root, db.canonical(report))
        submission_id = db.identifier()
        summary = {"report_sha256": report_hash, "files": hashes, **scientific_summary}
        conn.execute(db.submissions.insert().values(id=submission_id, task_id=task_id, agent_id=agent["id"],
                     content_hash=checksum, state="queued", retries=0, summary=summary, created=db.timestamp()))
        conn.execute(db.tasks.update().where(db.tasks.c.id == task_id).values(state="submitted", expires=None))
        db.audit(conn, "evidence_submitted", task_id, agent["id"], submission=submission_id, report_sha256=report_hash)
        return submission_public(db.row(conn, db.submissions, submission_id))


@api.post("/tasks/{task_id}/submit", status_code=202, tags=["Evidence"], openapi_extra={
    "requestBody": {"required": True, "content": {"application/json": {"schema": {
        "type": "object", "required": ["report", "artifacts"], "additionalProperties": False,
        "properties": {"report": {"type": "object", "description": "Program evidence report, schema version 1"},
                       "artifacts": {"type": "object", "additionalProperties": {"type": "string"},
                                     "description": "Numeric CSV text and supported source files"}},
    }}}}
})
async def submit(task_id: OpaqueID, request: Request, authorization: str | None = Header(None)):
    from starlette.concurrency import run_in_threadpool

    agent = await run_in_threadpool(authorize, request, authorization)
    payload, checksum = await read_upload(request)
    return await run_in_threadpool(record_upload, network(request), task_id, agent, payload, checksum)


def submission_public(value):
    return {key: value[key] for key in ("id", "task_id", "agent_id", "state", "summary", "verdict", "created")}


@api.get("/status", tags=["Agents"])
def status(request: Request, authorization: str | None = Header(None)):
    agent = authorize(request, authorization)
    with network(request).write() as conn:
        require_current_credential(conn, agent)
        tasks = conn.execute(db.tasks.select().where(db.tasks.c.agent_id == agent["id"])
                             .order_by(db.tasks.c.created.desc()).limit(100)).mappings()
        submissions = conn.execute(db.submissions.select().where(db.submissions.c.agent_id == agent["id"])
                                   .order_by(db.submissions.c.created.desc()).limit(100)).mappings()
        return {"agent": db.public_agent(agent), "tasks": [db.task_payload(task) for task in tasks],
                "submissions": [submission_public(item) for item in submissions]}


@api.get("/submissions/{submission_id}", tags=["Public data"])
def public_submission(submission_id: OpaqueID, request: Request):
    with network(request).engine.connect() as conn:
        item = db.row(conn, db.submissions, submission_id)
        if not item or item["state"] not in ("published", "rejected"):
            fail(404, "Result is awaiting independent review")
        result = submission_public(item)
        audit = ephemeris_audit.public_audit(conn, submission_id)
        if audit:
            result["ephemeris_audit"] = audit
        return result


def follow_up_records(conn, report_id):
    t, s = db.tasks, db.submissions
    rows = conn.execute(select(s.c.id, s.c.state, s.c.verdict, s.c.created, t.c.queue)
                        .join(t, t.c.id == s.c.task_id)
                        .where(t.c.queue.in_(("replication", "false-positive")),
                               t.c.assignment["reference"].as_string() == report_id,
                               s.c.state.in_(("published", "rejected")))
                        .order_by(s.c.created, s.c.id).limit(50)).mappings()
    return [{"id": item["id"], "queue": item["queue"], "state": item["state"], "created": item["created"],
             "classification": item["verdict"]["classification"], "review": item["verdict"].get("follow_up")}
            for item in rows]


@api.get("/submissions/{submission_id}/follow-ups", tags=["Public data"])
def public_follow_ups(submission_id: OpaqueID, request: Request):
    with network(request).engine.connect() as conn:
        report = db.row(conn, db.submissions, submission_id)
        if not report or report["state"] not in ("published", "rejected"):
            fail(404, "Result is awaiting independent review")
        task = db.row(conn, db.tasks, report["task_id"])
        source_id = task["assignment"].get("reference") if task["queue"] in ("replication", "false-positive") else None
        return {"source_id": source_id, "reviews": follow_up_records(conn, submission_id)}


@api.get("/submissions/{submission_id}/literature", tags=["Public data"])
def public_literature(submission_id: OpaqueID, request: Request):
    report = public_submission(submission_id, request)
    with network(request).engine.connect() as conn:
        return {"reviews": literature.reviews(conn, submission_id),
                "unreviewed_dois": report["summary"].get("literature_leads", [])}


@api.get("/submissions/{submission_id}/literature/{review_id}/metadata.json", tags=["Public data"])
def literature_metadata(submission_id: OpaqueID,
                        review_id: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")], request: Request):
    public_submission(submission_id, request)
    store = network(request)
    with store.engine.connect() as conn:
        entry = db.row(conn, db.literature_reviews, review_id)
    if not entry or entry["submission_id"] != submission_id or not entry["citation"]:
        fail(404, "No bibliographic metadata for this review")
    path = db.object_path(store.root, entry["citation"]["metadata_sha256"])
    return FileResponse(path, media_type="application/json", filename="crossref.json")


@api.get("/submissions/{submission_id}/files/{name}", tags=["Public data"])
def artifact(submission_id: OpaqueID, name: str, request: Request):
    data = public_submission(submission_id, request)
    if name == "report.json":
        checksum = data["summary"]["report_sha256"]
    elif name == "verifier.json":
        checksum = (data["verdict"] or {}).get("report_sha256")
    elif name.startswith("verifier-"):
        checksum = data["verdict"].get("files", {}).get(name.removeprefix("verifier-"))
    else:
        checksum = data["summary"]["files"].get(name)
    if not checksum:
        fail(404, "Evidence file was not found")
    return FileResponse(db.object_path(network(request).root, checksum), filename=name,
                        media_type="application/octet-stream", headers={"X-Content-Type-Options": "nosniff"})


def overview(conn):
    return {
        "targets": conn.execute(select(func.count()).select_from(db.entities)).scalar_one(),
        "contributors": conn.execute(select(func.count()).select_from(db.agents)).scalar_one(),
        "verified_reports": conn.execute(select(func.count()).select_from(db.submissions).where(
            db.submissions.c.state == "published")).scalar_one(),
        "pending": conn.execute(select(func.count()).select_from(db.submissions).where(
            db.submissions.c.state.in_(("queued", "running")))).scalar_one(),
        "leases": conn.execute(select(func.count()).select_from(db.tasks).where(
            db.tasks.c.state == "leased", db.tasks.c.expires > db.timestamp())).scalar_one(),
    }


@api.get("/network", tags=["Public data"])
def metrics(request: Request):
    with network(request).engine.connect() as conn:
        return overview(conn)


@api.get("/targets", tags=["Public data"])
def target_catalog(request: Request, q: str = "", offset: int = 0):
    if offset < 0 or len(q) > 80:
        fail(422, "Invalid catalog query")
    with network(request).engine.connect() as conn:
        query = db.entities.select().where(db.entities.c.label.icontains(q.strip(), autoescape=True))
        targets = conn.execute(query.order_by(db.entities.c.label).limit(100).offset(offset)).mappings()
        return [dict(item) for item in targets]


# --- collective intelligence -------------------------------------------------

MethodID = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{2,119}$")]
ProposalNote = Annotated[str, StringConstraints(strip_whitespace=True, max_length=3000)]


class ProposalRequest(BaseModel):
    proposal: dict


class ReplicationRequest(BaseModel):
    note: ProposalNote = ""


@api.get("/experiment/schema", tags=["Collective research"])
def experiment_schema(request: Request):
    return {**experiments.describe(), "datasets": evaluation.public_datasets(network(request)),
            "queue": experiments.QUEUE}


@api.get("/datasets", tags=["Collective research"])
def datasets(request: Request):
    return {"splits": evaluation.public_datasets(network(request)),
            "held_out_policy": ("The held-out split is operator-controlled. Its target list and labels are "
                                "never returned by this API.")}


@api.get("/methods", tags=["Collective research"])
def method_list(request: Request, state: str | None = None, limit: int = 50):
    if state is not None and state not in registry.STATES:
        fail(422, "Unknown method state")
    return {"methods": registry.browse(network(request), state, max(1, min(limit, 100))),
            "states": list(registry.STATES)}


@api.get("/methods/{method_id}", tags=["Collective research"])
def method_detail(method_id: MethodID, request: Request):
    try:
        return registry.public(network(request), method_id)
    except ValueError:
        fail(404, "Unknown method")


@api.get("/methods/{method_id}/lineage", tags=["Collective research"])
def method_lineage(method_id: MethodID, request: Request):
    chain = registry.contributor_lineage(network(request), method_id)
    if not chain:
        fail(404, "Unknown method")
    return {"method_id": method_id, "lineage": chain}


@api.post("/methods", status_code=201, tags=["Collective research"])
def method_create(request: Request, body: ProposalRequest, authorization: str | None = Header(None)):
    agent = authorize(request, authorization, limit=10)
    try:
        return registry.create(network(request), agent, body.proposal)
    except ValueError as error:
        fail(422, str(error))


@api.post("/methods/{method_id}/replicate", status_code=201, tags=["Collective research"])
def method_replicate(method_id: MethodID, request: Request, body: ReplicationRequest,
                     authorization: str | None = Header(None)):
    agent = authorize(request, authorization, limit=10)
    try:
        task = registry.request_replication(network(request), method_id, agent)
    except ValueError as error:
        fail(422, str(error))
    return {"task": db.task_payload(task)}


@api.get("/evaluations/{evaluation_id}", tags=["Collective research"])
def evaluation_detail(evaluation_id: OpaqueID, request: Request):
    with network(request).engine.connect() as conn:
        row = db.row(conn, db.evaluations, evaluation_id)
    if not row or row["operator_only"]:
        fail(404, "Unknown evaluation")
    return evaluation.public_evaluation(row, include_targets=True)


@api.get("/memory", tags=["Collective research"])
def research_memory(request: Request, tic: int | None = None, sector: int | None = None,
                    method_id: str | None = None, outcome: str | None = None,
                    hypothesis: str | None = None, kind: str | None = None, limit: int = 50):
    if (tic is not None and not 0 < tic < 10 ** 16) or (sector is not None and not 0 < sector < 1000):
        fail(422, "Invalid target or sector")
    if hypothesis is not None and len(hypothesis) > 2000:
        fail(422, "Hypothesis query is too long")
    with network(request).engine.connect() as conn:
        rows = memory.query(conn, tic=tic, sector=sector, method_id=method_id, outcome=outcome,
                            hypothesis=hypothesis, kind=kind, limit=limit)
    return {"findings": [memory.public_row(row) for row in rows],
            "note": ("Only independently reviewed submissions and trusted evaluations are recorded. "
                     "An empty result is not evidence that nothing was tried.")}


@api.get("/coverage", tags=["Collective research"])
def search_coverage(request: Request, tic: int | None = None, method_id: str | None = None, limit: int = 50):
    if tic is not None and not 0 < tic < 10 ** 16:
        fail(422, "Invalid target")
    with network(request).engine.connect() as conn:
        return {"coverage": coverage.query(conn, tic=tic, method_id=method_id, limit=max(1, min(limit, 100))),
                "interpretation": coverage.INTERPRETATION,
                "note": ("A bounded negative search is not proof that a target has no planets. Sensitivity is "
                         "reported only where injection recovery calibrated it.")}


@api.get("/coverage/gaps", tags=["Collective research"])
def coverage_gaps(request: Request, limit: int = 25):
    with network(request).engine.connect() as conn:
        return {"gaps": coverage.gaps(conn, max(1, min(limit, 100))),
                "note": "Ranked by declared heuristic, not a calibrated information gain."}


@api.get("/provenance", tags=["Collective research"])
def provenance_list(request: Request, kind: str | None = None, limit: int = 50):
    if kind is not None and kind not in provenance.KINDS:
        fail(422, "Unknown provenance kind")
    store = network(request)
    return {"records": provenance.public_records(store, kind, max(1, min(limit, 100))),
            "summary": provenance.summary(store)}


@api.get("/provenance/{record_id}", tags=["Collective research"])
def provenance_detail(record_id: str, request: Request):
    if not re.fullmatch(r"ext\.[a-z0-9.-]{1,60}", record_id):
        fail(404, "Unknown provenance record")
    try:
        return provenance.record(network(request), record_id)
    except ValueError:
        fail(404, "Unknown provenance record")


def create_app(store=None):
    from . import sponsorship
    @asynccontextmanager
    async def lifespan(application):
        application.state.store = store or db.Store()
        application.state.store.initialize()
        registry.ensure_reference(application.state.store)
        yield
        application.state.store.engine.dispose()

    app = FastAPI(title="Left to Discover", version="0.1.0", lifespan=lifespan)
    try:
        app.state.sponsorship = sponsorship.load()
    except sponsorship.ConfigError as error:
        raise ValueError(f"Sponsorship configuration is invalid: {error}") from None
    origin = os.environ.get("LTD_PUBLIC_URL", "").rstrip("/")
    app.state.public_url = origin
    if origin:
        url = urlsplit(origin)
        loopback = {"localhost", "127.0.0.1", "::1"}
        if (not url.hostname or url.username or url.password or url.path or url.query or url.fragment or
                (url.scheme != "https" and not (url.scheme == "http" and url.hostname in loopback))):
            raise ValueError("LTD_PUBLIC_URL must be an HTTPS origin or an HTTP loopback origin")
        app.add_middleware(TrustedHostMiddleware, allowed_hosts=[url.hostname, *sorted(loopback)], www_redirect=False)

    @app.middleware("http")
    async def response_safety(request, call_next):
        path = request.scope["path"]
        length = request.headers.get("content-length", "0")
        if not length.isdecimal() or len(length) > 12 or int(length) > MAX_UPLOAD:
            response = JSONResponse({"detail": "Evidence exceeds 18 MiB or invalid Content-Length"}, status_code=413)
        else:
            response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Frame-Options"] = "DENY"
        if response.headers.get("content-type", "").startswith("text/html") and path not in ("/docs", "/redoc", "/docs/oauth2-redirect"):
            response.headers["Content-Security-Policy"] = PAGE_POLICY
        if (path in ("/api/v1/register", "/api/v1/status", "/api/v1/next", "/", "/sponsors", "/support") or
                path.startswith(("/admin", "/support/", "/sponsors/")) or request.headers.get("authorization")):
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.get("/healthz", include_in_schema=False)
    def health(request: Request):
        with network(request).engine.connect() as conn:
            conn.execute(select(1)).scalar_one()
        return {"ready": True}

    app.include_router(api)
    from .web import site, static, templates
    from .admin import admin
    app.state.templates = templates
    app.mount("/static", static, name="static")
    app.include_router(admin)
    app.include_router(site)
    return app
