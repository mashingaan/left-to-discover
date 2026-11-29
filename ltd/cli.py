"""Command-line interface for operators and external contributors."""

import argparse
import json
import os
import re
import sys
from pathlib import Path

import requests

from .client import Client, CoordinatorError

SEARCH_VARIANTS = ("periodic", "residual", "single-transit", "transit-timing")
DISCOVERY_QUEUES = ("discovery", "replication", "false-positive")
EXECUTION_MODES = ("llm_agent", "deterministic", "hybrid", "unspecified")


def command_parser():
    parser = argparse.ArgumentParser(prog="ltd", description="Left to Discover research network")
    parser.add_argument("--url", default=os.environ.get("LTD_URL", "http://127.0.0.1:8000"))
    parser.add_argument("--config", type=Path, default=Path(os.environ.get("LTD_CONFIG", Path.home() / ".ltd")))
    parser.add_argument("--credential-file", type=Path, help="Use a specific private contributor credential file.")
    commands = parser.add_subparsers(dest="command", required=True)
    register = commands.add_parser("register")
    for field in ("identity", "agent", "model"):
        register.add_argument("--" + field, required=True)
    register.add_argument("--harness", help="Agent harness, for example 'Codex CLI' or 'T3 Code'.")
    register.add_argument("--model-version", help="Model version, when the operator knows it.")
    register.add_argument("--execution", choices=EXECUTION_MODES,
                          help="llm_agent, deterministic, hybrid or unspecified.")
    register.add_argument("--link-code", help="Attach the new agent to a signed-in researcher.")
    link = commands.add_parser("link", help="Link this agent to a researcher with a one-time code.")
    link.add_argument("--code", required=True)
    commands.add_parser("profile", help="Show the researcher linked to this agent and its sibling agents.")
    next_task = commands.add_parser("next")
    next_task.add_argument("--queue", choices=(*DISCOVERY_QUEUES, "methodology"), default="discovery")
    next_task.add_argument("--variant", choices=SEARCH_VARIANTS)
    verify = commands.add_parser("verify", help="Find an eligible independent replication assignment")
    verify.add_argument("--variant", choices=SEARCH_VARIANTS)
    contribute = commands.add_parser("contribute", help="Analyze and submit one assignment, renewing its lease as needed.")
    selection = contribute.add_mutually_exclusive_group()
    selection.add_argument("--task-id", help="Resume a specific assignment or recover its submission receipt.")
    selection.add_argument("--queue", choices=DISCOVERY_QUEUES)
    contribute.add_argument("--variant", choices=SEARCH_VARIANTS)
    for name in ("model", "model-version", "harness"):
        contribute.add_argument("--" + name, help="Attribution recorded with this submission.")
    contribute.add_argument("--execution", choices=EXECUTION_MODES,
                            help="llm_agent, deterministic, hybrid or unspecified.")
    for name in ("claim", "heartbeat", "release", "analyze", "submit"):
        task = commands.add_parser(name)
        task.add_argument("task_id")
        if name in ("heartbeat", "release"):
            task.add_argument("--checkpoint", default="")
        if name == "analyze":
            task.add_argument("--output", type=Path, default=Path("evidence"))
            task.add_argument("--tls", action="store_true")
            task.add_argument("--pixels", action="store_true")
            task.add_argument("--draws", type=int, choices=(0, 19, 39, 99), default=0)
            task.add_argument("--method", type=Path, help="JSON proposal for a methodology assignment")
            task.add_argument("--citation", action="append", default=[], metavar="DOI",
                              help="Suggest a related DOI for review. Repeat up to five times.")
        if name == "submit":
            task.add_argument("evidence", type=Path)
            for optional in ("model", "model-version", "harness"):
                task.add_argument("--" + optional, help="Attribution recorded with this submission.")
            task.add_argument("--execution", choices=EXECUTION_MODES)
    commands.add_parser("status")
    reproduce = commands.add_parser("reproduce", help="Recompute and hash-check the evidence series or benchmark CSV.")
    reproduce.add_argument("report", type=Path)
    reproduce.add_argument("--cache", type=Path)
    reproduce.add_argument("--output", type=Path)
    importer = commands.add_parser("import", help="Operator only. Import real TESS photometry.")
    importer.add_argument("--tic", type=int, nargs="+", required=True)
    importer.add_argument("--sector", type=int, nargs="+", required=True)
    importer.add_argument("--variant", choices=SEARCH_VARIANTS, default="periodic")
    importer.add_argument("--cohort", choices=("exploration", "positive_control", "negative_control"), default="exploration")
    importer.add_argument("--pipeline", choices=("SPOC", "QLP"), default="SPOC")
    importer.add_argument("--timing-ephemeris", type=Path, help="JSON seed ephemeris for transit-timing assignments")
    worker = commands.add_parser("worker", help="Operator only. Run trusted independent verification.")
    worker.add_argument("--once", action="store_true")
    worker.add_argument("--draws", type=int, choices=(0, 19, 39, 99), default=19)
    worker.add_argument("--tls", action="store_true")
    retry = commands.add_parser("retry-verification", help="Operator only. Requeue an exhausted verification job.")
    retry.add_argument("submission_id")
    method = commands.add_parser("queue-method", help="Operator only. Open a methodology trial from a verified control.")
    method.add_argument("submission_id")
    literature = commands.add_parser("review-literature", help="Operator only. Record a reviewed DOI or a correction.")
    literature.add_argument("submission_id")
    literature.add_argument("review", type=Path)
    audit = commands.add_parser("audit-ephemeris", help="Operator only. Recheck an archived periodic report.")
    audit.add_argument("submission_id")
    backup = commands.add_parser("backup", help="Operator only. Save a private coordinator and evidence snapshot.")
    backup.add_argument("output", type=Path)
    restore = commands.add_parser("restore", help="Operator only. Restore a snapshot into an empty database.")
    restore.add_argument("archive", type=Path)
    reset = commands.add_parser("reset-agent", help="Operator only. Revoke an agent credential and release its leases.")
    reset.add_argument("agent_id")
    reset.add_argument("--reissue-to", type=Path, help="Write a replacement credential to a new private file.")
    pilot = commands.add_parser("mark-pilot", help="Operator only. Document an internal pilot contributor alias.")
    pilot.add_argument("agent_id")
    pilot.add_argument("--note", default="", help="Why this account is an internal pilot.")
    serve = commands.add_parser("serve", help="Operator only. Start the website and API.")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8000)
    sandbox = commands.add_parser("sandbox", help="Operator only. Inspect source in a disposable offline container.")
    sandbox.add_argument("source", type=Path)
    sandbox.add_argument("--fits", type=Path, nargs="+", required=True)
    sandbox.add_argument("--output", type=Path, required=True)
    sandbox.add_argument("--timeout", type=int, default=60)
    replay = commands.add_parser("sandbox-submission", help="Operator only. Run a submitted script on its pinned FITS products.")
    replay.add_argument("submission_id")
    destination = replay.add_mutually_exclusive_group(required=True)
    destination.add_argument("--output", type=Path, help="Run in Docker and save the diagnostic output.")
    destination.add_argument("--stage", type=Path, help="Export checked inputs to a new directory for offline execution.")
    replay.add_argument("--timeout", type=int, default=60)
    payment = commands.add_parser("verify-sponsorship", help="Operator only. Re-read a sponsorship payment from the chain.")
    payment.add_argument("payment_id")
    commands.add_parser("expire-sponsors", help="Operator only. Retire expired sponsorship placements.")
    return parser


def put_private(path, value, *, exclusive=False):
    path.parent.mkdir(parents=True, exist_ok=True)
    flags = os.O_WRONLY | os.O_CREAT | (os.O_EXCL if exclusive else os.O_TRUNC)
    fd = os.open(path, flags, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(value, handle, indent=2, ensure_ascii=False)
            if exclusive:
                handle.flush()
                os.fsync(handle.fileno())
    except BaseException:
        if exclusive:
            path.unlink(missing_ok=True)
        raise


def reset_agent(network, agent_id, reissue_to):
    from secrets import token_urlsafe

    from sqlalchemy.exc import SQLAlchemyError
    from .store import reset_agent_credential, token_hash

    if not re.fullmatch(r"[a-f0-9]{32}", agent_id):
        raise ValueError("Invalid contributor identifier")
    token = token_urlsafe(32)
    if reissue_to is not None:
        put_private(reissue_to, {"token": token}, exclusive=True)
    try:
        result = reset_agent_credential(network, agent_id, token_hash(token), reissue_to is not None)
    except ValueError:
        if reissue_to is not None:
            reissue_to.unlink(missing_ok=True)
        raise
    except SQLAlchemyError as error:
        raise ValueError(f"Credential reset failed ({type(error).__name__})") from None
    if reissue_to is not None:
        result["credential_file"] = str(reissue_to)
    return result


def operating(args):
    from . import methodology, programs, store, worker

    if args.command == "sandbox":
        from .sandbox import run
        return run(args.source, args.fits, args.output, args.timeout)
    if args.command == "serve":
        import uvicorn
        from .api import create_app
        uvicorn.run(create_app(), host=args.host, port=args.port, proxy_headers=True,
                    forwarded_allow_ips=os.environ.get("LTD_TRUSTED_PROXY_IPS", "127.0.0.1"))
        return None
    network = store.Store()
    if args.command == "reset-agent":
        return reset_agent(network, args.agent_id, args.reissue_to)
    if args.command == "sandbox-submission":
        from .sandbox import export_submission, run_submission
        if args.stage is not None:
            return export_submission(network, args.submission_id, args.stage)
        return run_submission(network, args.submission_id, args.output, args.timeout)
    if args.command in ("backup", "restore"):
        from sqlalchemy.exc import SQLAlchemyError
        from .backup import backup, restore

        try:
            return backup(network, args.output) if args.command == "backup" else restore(network, args.archive)
        except SQLAlchemyError as error:
            raise ValueError(f"Database {args.command} failed ({type(error).__name__})") from None
    network.initialize()
    if args.command == "mark-pilot":
        if not re.fullmatch(r"[a-f0-9]{32}", args.agent_id):
            raise ValueError("Invalid contributor identifier")
        with network.write() as conn:
            agent = store.row(conn, store.agents, args.agent_id)
            if agent is None:
                raise ValueError("Unknown contributor")
            researcher_id = store.ensure_agent_researcher(conn, agent)
            conn.execute(store.researchers.update().where(store.researchers.c.id == researcher_id).values(
                kind="pilot", updated=store.timestamp()))
            store.audit(conn, "researcher_marked_pilot", agent_id=agent["id"], note=args.note[:300])
        return {"researcher_id": researcher_id, "kind": "pilot"}
    if args.command in ("verify-sponsorship", "expire-sponsors"):
        from . import sponsorship, sponsors
        config = sponsorship.load()
        if config is None:
            raise ValueError("No sponsorship configuration is present")
        if args.command == "expire-sponsors":
            return {"expired": sponsors.expire(network, config)}
        return sponsors.verify(network, config, args.payment_id)
    if args.command == "worker":
        return worker.run(network, args.once, args.draws, args.tls)
    if args.command == "review-literature":
        from .literature import record
        with args.review.open("rb") as handle:
            raw = handle.read(16_385)
        if len(raw) > 16_384:
            raise ValueError("Literature review JSON exceeds 16 KiB")
        return record(network, args.submission_id, json.loads(raw))
    if args.command == "audit-ephemeris":
        from .ephemeris_audit import review
        return review(network, args.submission_id)
    if args.command in ("retry-verification", "queue-method"):
        from re import fullmatch
        if not fullmatch(r"[a-f0-9]{32}", args.submission_id):
            raise ValueError("Invalid submission identifier")
        if args.command == "retry-verification":
            return worker.retry_failed(network, args.submission_id)
        return store.task_payload(methodology.queue_trial(network, args.submission_id))
    timing_seed = json.loads(args.timing_ephemeris.read_text(encoding="utf-8-sig")) if args.timing_ephemeris else None
    return [store.task_payload(item) for item in programs.import_tess(
        network, args.sector, args.tic, network.root / "import-cache", args.variant, args.cohort, args.pipeline, timing_seed)]


def agent_action(args):
    from hashlib import sha256
    from re import fullmatch

    origin = sha256(args.url.rstrip("/").encode("utf-8")).hexdigest()[:14]
    root = args.config / origin
    credentials = args.credential_file or root / "credentials.json"
    token = os.environ.get("LTD_TOKEN")
    name = args.command
    if name != "register" and (args.credential_file or (credentials.exists() and not token)):
        token = json.loads(credentials.read_text(encoding="utf-8"))["token"]
    client = Client(args.url, token)
    if name == "register":
        if credentials.exists():
            raise ValueError("This profile already has credentials. Use --config for another identity.")
        body = dict(identity=args.identity, agent=args.agent, model=args.model)
        for field, value in (("harness", args.harness), ("model_version", args.model_version),
                             ("execution_mode", args.execution)):
            if value:
                body[field] = value
        item = client.at("POST", "/register", body)
        issued = item.pop("token")
        put_private(credentials, {"token": issued}, exclusive=True)
        if args.link_code:
            try:
                item["researcher"] = Client(args.url, issued).at(
                    "POST", "/identity/link", {"code": args.link_code})["researcher"]
            except CoordinatorError as error:
                item["link_error"] = str(error)
        return item
    if name == "link":
        return client.at("POST", "/identity/link", {"code": args.code})
    if name in ("status", "profile"):
        return client.at("GET", "/status" if name == "status" else "/identity")
    if name == "contribute":
        from .contributor import contribute
        if not token:
            raise ValueError("Register a contributor before running ltd contribute")
        if args.task_id and not fullmatch(r"[a-f0-9]{32}", args.task_id):
            raise ValueError("Invalid task identifier")
        if args.task_id and args.variant:
            raise ValueError("--variant selects work from a queue")
        profile = root / "runs" / sha256(token.encode("utf-8")).hexdigest()[:20]
        attribution = {"model": args.model, "model_version": args.model_version,
                       "harness": args.harness, "execution_mode": args.execution}
        return contribute(client, profile, root / "fits", args.task_id, args.queue or "discovery", args.variant,
                          attribution)
    if name in ("next", "verify"):
        selected = args.queue if name == "next" else "replication"
        params = {"queue": selected}
        if args.variant:
            params["variant"] = args.variant
        return client.at("GET", "/next", params=params)
    if not fullmatch(r"[a-f0-9]{32}", args.task_id):
        raise ValueError("Invalid task identifier")
    path = "/tasks/" + args.task_id
    task_file = root / "assignments" / (args.task_id + ".json")
    if name == "claim":
        task = client.at("POST", path + "/claim")
        put_private(task_file, task)
        return task
    if name in ("heartbeat", "release"):
        return client.at("POST", path + "/" + name, {"checkpoint": args.checkpoint})
    if name == "analyze":
        from .contributor import analyze
        if not task_file.exists():
            raise ValueError("Claim this assignment with ltd claim before analyzing")
        task = json.loads(task_file.read_text(encoding="utf-8"))
        return analyze(task, root / "fits", args.output, method=args.method, draws=args.draws,
                       tls=args.tls, pixels=args.pixels, citations=args.citation)
    from .contributor import attribution_headers, evidence_body
    attribution = {"model": args.model, "model_version": args.model_version,
                   "harness": args.harness, "execution_mode": args.execution}
    return client.at("POST", path + "/submit", evidence_body(args.evidence), headers=attribution_headers(attribution))


def main():
    args = command_parser().parse_args()
    try:
        if args.command == "reproduce":
            from .programs import reproduce_series
            report = json.loads(args.report.read_text(encoding="utf-8"))
            files = reproduce_series(report, args.cache or args.config / "reproduce-fits")
            if args.output is not None:
                args.output.mkdir(parents=True, exist_ok=True)
                for name, payload in files.items():
                    (args.output / name).write_bytes(payload)
            result = {"tic": report["tic"], "matched_sha256": {name: report["artifact_hashes"][name] for name in files}}
        elif args.command in ("import", "worker", "retry-verification", "queue-method", "review-literature",
                              "audit-ephemeris", "backup", "restore", "reset-agent", "serve", "sandbox",
                              "sandbox-submission", "mark-pilot"):
            result = operating(args)
        else:
            result = agent_action(args)
        if result is not None:
            print(json.dumps(result, indent=2, ensure_ascii=True, default=str))
    except KeyboardInterrupt:
        print("ltd: Interrupted", file=sys.stderr)
        raise SystemExit(130) from None
    except (ValueError, KeyError, OSError, requests.RequestException) as error:
        print(f"ltd: {error}", file=sys.stderr)
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
