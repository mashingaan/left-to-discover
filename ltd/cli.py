"""Command-line interface for operators and external contributors."""

import argparse
import json
import os
import re
import sys
from pathlib import Path

import requests

from .client import Client

SEARCH_VARIANTS = ("periodic", "residual", "single-transit", "transit-timing")
DISCOVERY_QUEUES = ("discovery", "replication", "false-positive")
EVALUATION_SPLITS = ("dev", "validation", "held-out")


def command_parser():
    parser = argparse.ArgumentParser(prog="ltd", description="Left to Discover research network")
    parser.add_argument("--url", default=os.environ.get("LTD_URL", "http://127.0.0.1:8000"))
    parser.add_argument("--config", type=Path, default=Path(os.environ.get("LTD_CONFIG", Path.home() / ".ltd")))
    parser.add_argument("--credential-file", type=Path, help="Use a specific private contributor credential file.")
    commands = parser.add_subparsers(dest="command", required=True)
    register = commands.add_parser("register")
    for field in ("identity", "agent", "model"):
        register.add_argument("--" + field, required=True)
    next_task = commands.add_parser("next")
    next_task.add_argument("--queue", choices=(*DISCOVERY_QUEUES, "methodology", "experiment"), default="discovery")
    next_task.add_argument("--variant", choices=SEARCH_VARIANTS)
    verify = commands.add_parser("verify", help="Find an eligible independent replication assignment")
    verify.add_argument("--variant", choices=SEARCH_VARIANTS)
    contribute = commands.add_parser("contribute", help="Analyze and submit one assignment, renewing its lease as needed.")
    selection = contribute.add_mutually_exclusive_group()
    selection.add_argument("--task-id", help="Resume a specific assignment or recover its submission receipt.")
    selection.add_argument("--queue", choices=DISCOVERY_QUEUES)
    contribute.add_argument("--variant", choices=SEARCH_VARIANTS)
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
    propose = commands.add_parser("propose", help="Submit a declarative experiment proposal and open its evaluation task.")
    propose.add_argument("proposal", type=Path)
    commands.add_parser("experiment-schema",
                        help="Read what this harness can evaluate: its tier, detectors and scope.")
    methods = commands.add_parser("methods", help="Browse the scientific method registry.")
    methods.add_argument("--state")
    methods.add_argument("--limit", type=int, default=50)
    inspect = commands.add_parser("method", help="Read one method version with its evaluations and history.")
    inspect.add_argument("method_id")
    lineage = commands.add_parser("lineage", help="Show the parent chain and attribution of a method version.")
    lineage.add_argument("method_id")
    replicate = commands.add_parser("replicate", help="Request an independent replication of a method.")
    replicate.add_argument("method_id")
    memory_query = commands.add_parser("memory", help="Search the collective research memory.")
    memory_query.add_argument("--tic", type=int)
    memory_query.add_argument("--sector", type=int)
    memory_query.add_argument("--method")
    memory_query.add_argument("--outcome")
    memory_query.add_argument("--hypothesis")
    memory_query.add_argument("--kind")
    memory_query.add_argument("--limit", type=int, default=25)
    coverage_query = commands.add_parser("coverage", help="Read the search coverage atlas.")
    coverage_query.add_argument("--tic", type=int)
    coverage_query.add_argument("--method")
    coverage_query.add_argument("--limit", type=int, default=25)
    commands.add_parser("gaps", help="List ranked gaps in recorded search coverage.")
    prior = commands.add_parser("provenance", help="Read imported prior research with its provenance.")
    prior.add_argument("record_id", nargs="?")
    prior.add_argument("--kind")
    dataset = commands.add_parser("dataset", help="Operator only. Seal, list or retire the evaluation splits.")
    dataset.add_argument("action", choices=("seal", "list", "publish-salt"))
    dataset.add_argument("--retire", action="store_true",
                         help="Required by publish-salt: publishing the salt retires the held-out split.")
    evaluate = commands.add_parser("evaluate", help="Operator only. Run a paired evaluation locally.")
    evaluate.add_argument("method_id")
    evaluate.add_argument("--split", choices=EVALUATION_SPLITS, default="dev")
    evaluate.add_argument("--cache", type=Path)
    approve = commands.add_parser("approve-method", help="Operator only. Promote a replicated method to production.")
    approve.add_argument("method_id")
    approve.add_argument("--operator", required=True)
    approve.add_argument("--reason", required=True)
    reject = commands.add_parser("reject-method", help="Operator only. Reject a method with a documented reason.")
    reject.add_argument("method_id")
    reject.add_argument("--operator", required=True)
    reject.add_argument("--reason", required=True)
    rollback = commands.add_parser("rollback-method", help="Operator only. Restore the previous production method.")
    rollback.add_argument("--operator", required=True)
    rollback.add_argument("--reason", required=True)
    imports = commands.add_parser("import-provenance", help="Operator only. Record prior research as provenance.")
    imports.add_argument("--file", type=Path, help="Provenance bundle; defaults to the packaged bundle.")
    private = commands.add_parser("import-private-coverage", help="Operator only. Store private target-level coverage.")
    private.add_argument("file", type=Path)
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
    if args.command == "import-provenance":
        from . import provenance
        network.initialize()
        return provenance.import_bundle(network, args.file or provenance.DEFAULT_BUNDLE)
    if args.command == "import-private-coverage":
        from . import provenance
        network.initialize()
        return provenance.import_target_coverage(network, args.file)
    if args.command == "dataset":
        from . import evaluation
        network.initialize()
        if args.action == "list":
            return {"splits": evaluation.public_datasets(network)}
        if args.action == "publish-salt":
            return evaluation.publish_salt(network, retire=args.retire)
        return evaluation.seal(network, network.root / "import-cache")
    if args.command == "evaluate":
        from . import evaluation, registry
        network.initialize()
        registry.ensure_reference(network)
        result = registry.evaluate(network, args.method_id, args.split, operator=True,
                                   cache=args.cache or network.root / "verifier-cache",
                                   kind="held_out" if args.split == evaluation.HELDOUT else "proposal")
        return {key: result[key] for key in ("id", "method_id", "split", "evidence_sha256", "operator_only")} | {
            "verdict": result["comparison"]["verdict"],
            "metrics": {key: result["metrics"][key] for key in
                        ("injection_recovery", "known_planet_recovery", "false_alarm",
                         "false_positive_rejection", "computational_cost")},
            "comparison": result["comparison"]}
    if args.command in ("approve-method", "reject-method", "rollback-method"):
        from . import registry
        network.initialize()
        registry.ensure_reference(network)
        if args.command == "approve-method":
            return registry.approve(network, args.method_id, args.operator, args.reason)
        if args.command == "reject-method":
            return registry.reject(network, args.method_id, args.operator, args.reason)
        return registry.rollback(network, args.operator, args.reason)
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
        item = client.at("POST", "/register", dict(identity=args.identity, agent=args.agent, model=args.model))
        put_private(credentials, {"token": item.pop("token")}, exclusive=True)
        return item
    if name == "status":
        return client.at("GET", "/status")
    if name == "propose":
        raw = args.proposal.read_bytes()
        if len(raw) > 64 * 1024:
            raise ValueError("The proposal file exceeds 64 KiB")
        return client.at("POST", "/methods", {"proposal": json.loads(raw)})
    if name == "experiment-schema":
        return client.at("GET", "/experiment/schema")
    if name == "methods":
        params = {"limit": args.limit}
        if args.state:
            params["state"] = args.state
        return client.at("GET", "/methods", params=params)
    if name in ("method", "lineage"):
        suffix = "/lineage" if name == "lineage" else ""
        return client.at("GET", "/methods/" + args.method_id + suffix)
    if name == "replicate":
        return client.at("POST", "/methods/" + args.method_id + "/replicate", {"note": ""})
    if name == "memory":
        params = {key: value for key, value in
                  (("tic", args.tic), ("sector", args.sector), ("method_id", args.method),
                   ("outcome", args.outcome), ("hypothesis", args.hypothesis), ("kind", args.kind),
                   ("limit", args.limit)) if value is not None}
        return client.at("GET", "/memory", params=params)
    if name == "coverage":
        params = {key: value for key, value in
                  (("tic", args.tic), ("method_id", args.method), ("limit", args.limit)) if value is not None}
        return client.at("GET", "/coverage", params=params)
    if name == "gaps":
        return client.at("GET", "/coverage/gaps")
    if name == "provenance":
        if args.record_id:
            return client.at("GET", "/provenance/" + args.record_id)
        params = {"kind": args.kind} if args.kind else None
        return client.at("GET", "/provenance", params=params)
    if name == "contribute":
        from .contributor import contribute
        if not token:
            raise ValueError("Register a contributor before running ltd contribute")
        if args.task_id and not fullmatch(r"[a-f0-9]{32}", args.task_id):
            raise ValueError("Invalid task identifier")
        if args.task_id and args.variant:
            raise ValueError("--variant selects work from a queue")
        profile = root / "runs" / sha256(token.encode("utf-8")).hexdigest()[:20]
        return contribute(client, profile, root / "fits", args.task_id, args.queue or "discovery", args.variant)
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
    from .contributor import evidence_body
    return client.at("POST", path + "/submit", evidence_body(args.evidence))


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
                              "sandbox-submission", "dataset", "evaluate", "approve-method", "reject-method",
                              "rollback-method", "import-provenance", "import-private-coverage"):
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
