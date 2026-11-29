"""Run the reference analysis and submit a single bounded contribution."""

import errno
import json
import os
import re
import sys
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread

import requests

from . import experiment_queue, experiments, literature, methodology, programs, science
from .client import CoordinatorError

HEARTBEAT_SECONDS = 300
LEASE_REQUEST_TIMEOUT = (5, 10)


def analyze(task, cache, output, *, method=None, draws=0, tls=False, pixels=False, citations=()):
    if task["queue"] == experiments.QUEUE:
        if method is not None or draws or tls or pixels or citations:
            raise ValueError("An experiment assignment carries its own registered proposal and no other flags")
        report, files = experiment_queue.analyze(task, cache, task["assignment"]["proposal"])
        science.save_bundle(output, report, files)
        return {"method_id": report["method_id"], "split": report["split"],
                "verdict": report["comparison"]["verdict"], "directory": str(output)}
    if task["queue"] == methodology.QUEUE:
        if method is None or draws or tls or pixels or citations:
            raise ValueError("Supply --method and no other analysis flags for a methodology assignment")
        proposal = json.loads(method.read_text(encoding="utf-8-sig"))
        report, files = methodology.analyze(task, cache, proposal)
        science.save_bundle(output, report, files)
        return {"benchmark": report["benchmark_version"], "metrics": report["metrics"], "directory": str(output)}
    if method is not None:
        raise ValueError("--method applies to methodology assignments")
    leads = literature.citation_leads(list(citations))
    report, files = programs.analyze_task(task, cache, replay=task["queue"] != "discovery",
                                          draws=draws, tls=tls, pixels=pixels)
    if leads:
        report["literature_leads"] = leads
    science.save_bundle(output, report, files)
    return {"classification": report["classification"], "signal": report["signal"], "directory": str(output)}


def evidence_body(directory):
    report = json.loads((directory / "report.json").read_text(encoding="utf-8"))
    if report.get("queue") == methodology.QUEUE:
        names = (methodology.FILENAME, *methodology.SOURCE_NAMES)
    elif report.get("queue") == experiments.QUEUE:
        names = (experiment_queue.FILENAME, *experiment_queue.SOURCE_NAMES)
    else:
        names = (*programs.required_series(report.get("program")), *sorted(programs.SOURCE_FILES))
    files = {name: (directory / name).read_bytes().decode("utf-8")
             for name in names if (directory / name).is_file()}
    return {"report": report, "artifacts": files}


@contextmanager
def task_lock(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as handle:
        try:
            if os.name == "nt":
                import msvcrt
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            if error.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                raise
            raise ValueError("This contributor profile is already processing the assignment") from error
        yield


def update_lease(client, path, action, checkpoint):
    return client.at("POST", path + "/" + action, {"checkpoint": checkpoint}, timeout=LEASE_REQUEST_TIMEOUT)


@contextmanager
def renewing_lease(client, path):
    checkpoint = "Running the reference analysis on the assigned observations"
    update_lease(client, path, "heartbeat", checkpoint)
    finished = Event()

    def renew():
        delay = HEARTBEAT_SECONDS
        while not finished.wait(delay):
            try:
                update_lease(client, path, "heartbeat", checkpoint)
            except CoordinatorError as error:
                if error.status < 500 and error.status != 429:
                    return
                delay = 30
            except requests.RequestException:
                delay = 30
            else:
                delay = HEARTBEAT_SECONDS

    keeper = Thread(target=renew, daemon=True)
    keeper.start()
    try:
        yield
    finally:
        finished.set()
        keeper.join()


def contribute(client, profile, cache, task_id=None, queue="discovery", variant=None):
    if task_id is None:
        filters = {"queue": queue}
        if variant:
            filters["variant"] = variant
        next_task = client.at("GET", "/next", params=filters)["task"]
        if next_task is None:
            return {"state": "no_assignment", "queue": queue, "variant": variant}
        task_id = next_task["id"]
    if not re.fullmatch(r"[a-f0-9]{32}", task_id):
        raise ValueError("Coordinator did not supply a valid assignment identifier")
    path = "/tasks/" + task_id
    directory = profile / task_id
    evidence = directory / "evidence"

    def submit(payload):
        receipt = client.at("POST", path + "/submit", payload)
        return {"task_id": task_id, "submission": receipt, "directory": str(evidence),
                "result_url": client.url + "/results/" + receipt["id"]}

    with task_lock(directory / "run.lock"):
        if evidence.is_dir():
            payload = evidence_body(evidence)
            try:
                return submit(payload)
            except CoordinatorError as error:
                if error.status != 409:
                    raise
        task = client.at("POST", path + "/claim")
        try:
            if task["queue"] == methodology.QUEUE:
                raise ValueError("Use ltd analyze --method for a methodology assignment")
            if not evidence.is_dir():
                print(f"ltd: Analyzing assignment {task_id}", file=sys.stderr)
                with renewing_lease(client, path), TemporaryDirectory(prefix="prepare-", dir=directory) as temporary:
                    staging = Path(temporary) / "evidence"
                    analyze(task, cache, staging)
                    staging.rename(evidence)
                payload = evidence_body(evidence)
            update_lease(client, path, "heartbeat", "Evidence is ready for submission")
            return submit(payload)
        except (Exception, KeyboardInterrupt):
            complete = evidence.is_dir()
            checkpoint = "Evidence saved locally for retry" if complete else "Analysis stopped before evidence was complete"
            try:
                update_lease(client, path, "release", checkpoint)
            except (ValueError, requests.RequestException):
                pass
            if complete:
                print(f"ltd: Evidence retained at {evidence}. Resume with ltd contribute --task-id {task_id}", file=sys.stderr)
            raise
