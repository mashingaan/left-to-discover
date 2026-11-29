"""Operator-triggered offline inspection of a submitted Python analysis."""

import json
import re
import shutil
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory

MAX_INPUT = 64 * 1024 * 1024
MAX_OUTPUT = 2 * 1024 * 1024
MAX_CODE = 256 * 1024
SOURCE_ARTIFACT = "analysis.py.txt"


def container_command(directory):
    return [
        "docker", "create", "--pull", "never", "--network", "none", "--log-driver", "none",
        "--label", "org.left-to-discover.sandbox",
        "--read-only", "--security-opt", "no-new-privileges", "--cap-drop", "ALL",
        "--memory", "1g", "--memory-swap", "1g", "--cpus", "1", "--pids-limit", "48", "--user", "10001:10001",
        "--tmpfs", "/tmp:rw,noexec,nosuid,nodev,size=64m",
        "--mount", f"type=bind,source={directory},target=/input,readonly",
        "--workdir", "/tmp", "--entrypoint", "python", "left-to-discover:local",
        "-I", "/input/analysis.py",
    ]


def write_source(directory, payload):
    if len(payload) > MAX_CODE:
        raise ValueError("Source exceeds 256 KiB")
    (directory / "analysis.py").write_bytes(payload)


def write_product(directory, name, payload, remaining):
    if not re.fullmatch(r"[a-zA-Z0-9_\-]+\.fits", name):
        raise ValueError("Only simple FITS filenames are accepted")
    if not payload.startswith(b"SIMPLE  ="):
        raise ValueError("Input does not have a FITS primary header")
    target = directory / name
    if len(payload) > remaining or target.exists():
        raise ValueError("FITS input limit exceeded or duplicate filename")
    target.write_bytes(payload)
    return remaining - len(payload)


def validate_timeout(timeout):
    if not 1 <= timeout <= 180:
        raise ValueError("Sandbox time limit must be 1–180 seconds")


def execute(directory, output, timeout):
    directory.chmod(0o755)
    for item in directory.iterdir():
        item.chmod(0o444)
    try:
        created = subprocess.run(container_command(directory), capture_output=True, text=True, timeout=20, check=True)
    except subprocess.CalledProcessError as error:
        raise ValueError("Could not create the offline Docker container: " + error.stderr[:450]) from None
    except subprocess.TimeoutExpired:
        raise ValueError("Docker did not create the offline container within 20 seconds") from None
    container = created.stdout.strip()
    if not re.fullmatch("[0-9a-f]{64}", container):
        raise ValueError("Docker did not return a container ID")
    try:
        with subprocess.Popen(["docker", "start", "--attach", container],
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT) as proc:
            with ThreadPoolExecutor(max_workers=1) as threads:
                future = threads.submit(proc.stdout.read, MAX_OUTPUT + 1)
                try:
                    content = future.result(timeout=timeout)
                    if len(content) > MAX_OUTPUT:
                        raise ValueError("Sandbox output exceeded 2 MiB")
                    status = proc.wait(timeout=5)
                finally:
                    if proc.poll() is None:
                        proc.kill()
        if status:
            raise ValueError(f"Sandbox exited unsuccessfully with status {status}")
    except (TimeoutError, subprocess.TimeoutExpired):
        raise ValueError("Sandbox exceeded its time limit") from None
    finally:
        removed = subprocess.run(["docker", "rm", "-f", container], capture_output=True, timeout=15, check=False)
        if removed.returncode:
            raise ValueError(f"Docker could not remove sandbox container {container}")
    output.write_bytes(content)
    return {"output": str(output), "bytes": len(content)}


def run(code, products, output, timeout):
    validate_timeout(timeout)
    with TemporaryDirectory(prefix="ltd-sandbox-") as temp:
        directory = Path(temp).resolve()
        with code.open("rb") as handle:
            write_source(directory, handle.read(MAX_CODE + 1))
        remaining = MAX_INPUT
        for item in products:
            with item.open("rb") as handle:
                remaining = write_product(directory, item.name, handle.read(remaining + 1), remaining)
        return execute(directory, output, timeout)


def stage_submission(store, submission_id, directory):
    from . import archive
    from . import store as db
    from .programs import PROGRAM

    if not re.fullmatch(r"[a-f0-9]{32}", submission_id):
        raise ValueError("Invalid submission identifier")
    with store.engine.connect() as conn:
        submission = db.row(conn, db.submissions, submission_id)
        if submission is None:
            raise ValueError("Unknown submission")
        task = db.row(conn, db.tasks, submission["task_id"])
    checksum = submission["summary"]["files"].get(SOURCE_ARTIFACT)
    if not checksum or task["program"] != PROGRAM:
        raise ValueError("The submission has no runnable analysis.py.txt attachment")
    with db.object_path(store.root, checksum).open("rb") as handle:
        source = handle.read(MAX_CODE + 1)
    report_digest = submission["summary"]["report_sha256"]
    report_bytes = db.object_path(store.root, report_digest).read_bytes()
    if db.digest(source) != checksum or db.digest(report_bytes) != report_digest:
        raise ValueError("Stored source or report SHA-256 does not match the submission")
    report = json.loads(report_bytes)
    assignment = task["assignment"]
    if [item["uri"] for item in report["observations"]] != [item["uri"] for item in assignment["observations"]]:
        raise ValueError("Report observations do not match the assigned products")
    write_source(directory, source)
    remaining, inputs = MAX_INPUT, {}
    for product, provenance in zip(assignment["observations"], report["observations"], strict=True):
        payload = archive.product_bytes(product, assignment["tic"], store.root / "verifier-cache")
        if db.digest(payload) != provenance["sha256"]:
            raise ValueError("Assigned FITS SHA-256 does not match the submitted report")
        remaining = write_product(directory, product["name"], payload, remaining)
        inputs[product["name"]] = provenance["sha256"]
    return {"submission": submission_id, "source_sha256": checksum, "report_sha256": report_digest,
            "fits_sha256": inputs}


def export_submission(store, submission_id, directory):
    directory.mkdir()
    try:
        manifest = stage_submission(store, submission_id, directory)
    except BaseException:
        shutil.rmtree(directory)
        raise
    return {**manifest, "directory": str(directory)}


def run_submission(store, submission_id, output, timeout):
    validate_timeout(timeout)
    with TemporaryDirectory(prefix="ltd-sandbox-") as temp:
        directory = Path(temp).resolve()
        manifest = stage_submission(store, submission_id, directory)
        result = execute(directory, output, timeout)
    return {**manifest, **result}
