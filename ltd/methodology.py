"""Paired, replayable transit-recovery trials on pinned TESS control photometry."""

import json
import platform
import re
from importlib.metadata import version
from pathlib import Path

import numpy as np

from . import archive, science, store as db

QUEUE = "methodology"
VERSION = "tess-detrending-v1"
BASELINE = {"detrender": "median", "window_days": 0.65}
INJECTIONS = ((1.733, 0.713, 0.075, 600), (1.733, 0.713, 0.075, 2000),
              (4.137, 1.293, 0.125, 600), (4.137, 1.293, 0.125, 2000))
FILENAME = "benchmark.csv"
HEADER = ("case,method,injected_period_days,injected_epoch_btjd,injected_duration_days,injected_depth_ppm,"
          "recovered_period_days,recovered_epoch_btjd,recovered_depth_ppm,snr,events,screened,recovered")
SOURCE_NAMES = ("methodology.py.txt", "science.py.txt", "archive.py.txt")
MEASUREMENTS = ("period_days", "epoch_btjd", "depth_ppm", "snr", "events", "screened", "recovered")


def validate_proposal(proposal):
    if (not isinstance(proposal, dict) or set(proposal) != BASELINE.keys()
            or proposal["detrender"] not in ("median", "savgol")
            or type(proposal["window_days"]) not in (int, float)
            or not 0.4 <= proposal["window_days"] <= 2.5 or proposal == BASELINE):
        raise ValueError("Choose a non-baseline median or savgol detrending window of 0.4–2.5 days")


def queue_trial(store, source_id):
    with store.write() as conn:
        source = db.row(conn, db.submissions, source_id)
        if not source or source["state"] != "published" or source["verdict"]["classification"] != "no_significant_signal":
            raise ValueError("Select a published negative control with independent evidence")
        task = db.row(conn, db.tasks, source["task_id"])
        prior = task["assignment"]
        if task["queue"] != "discovery" or task["variant"] != "periodic" or prior["cohort"] != "negative_control":
            raise ValueError("Select a periodic discovery assignment from the negative-control cohort")
        verifier = json.loads(db.object_path(store.root, source["verdict"]["report_sha256"]).read_bytes())
        original = prior["observations"]
        if (len(original) != 1 or original[0]["pipeline"] != "SPOC"
                or len(verifier["observations"]) != 1):
            raise ValueError("The first benchmark requires one reviewed SPOC sector")
        pinned = verifier["observations"][0]
        if original[0]["uri"] != pinned.get("uri") or not re.fullmatch("[a-f0-9]{64}", pinned.get("sha256", "")):
            raise ValueError("The source review must pin the original observation")
        assignment = {**prior, "observations": [{**original[0], "sha256": pinned["sha256"]}],
                      "reference": source_id, "benchmark_version": VERSION}
        return db.add_task(conn, task["entity_id"], task["program"], "periodic", QUEUE, assignment, task["priority"])


def peak(raw, config, injection):
    period, epoch, duration, depth = injection
    cadences = raw
    if depth:
        cadences = raw.copy()
        factor = np.where(np.abs(science.phase(raw[:, 0], period, epoch)) < duration / 2, 1 - depth / 1e6, 1)
        cadences[:, 1] *= factor
    t, y, dy = science.preprocess(cadences, config["window_days"], config["detrender"]).T
    _, spectrum = science.periodogram(t, y, dy)
    best = int(np.nanargmax(spectrum.power))
    fitted_period = float(spectrum.period[best])
    fitted_epoch = float(spectrum.transit_time[best])
    fitted_snr = float(spectrum.depth_snr[best])
    inside = np.abs(science.phase(t, fitted_period, fitted_epoch)) < spectrum.duration[best] / 2
    _, counts = np.unique(np.rint((t[inside] - fitted_epoch) / fitted_period), return_counts=True)
    events = int(np.count_nonzero(counts >= 3))
    screened = fitted_snr >= science.MIN_SNR and events >= science.MIN_EVENTS
    recovered = bool(depth and screened and abs(fitted_period / period - 1) <= 0.015
                     and abs(science.phase(fitted_epoch, period, epoch)) <= duration / 2)
    return {"period_days": round(fitted_period, 7), "epoch_btjd": round(fitted_epoch, 6),
            "depth_ppm": round(float(spectrum.depth[best]) * 1e6, 3), "snr": round(fitted_snr, 4),
            "events": events, "screened": bool(screened), "recovered": recovered}


def analyze(task, cache, proposal):
    validate_proposal(proposal)
    assignment = task["assignment"]
    if assignment["benchmark_version"] != VERSION or len(assignment["observations"]) != 1:
        raise ValueError("Unsupported methodology benchmark")
    tic = assignment["tic"]
    observation = assignment["observations"][0]
    payload = archive.product_bytes(observation, tic, cache)
    if archive.digest(payload) != observation["sha256"]:
        raise ValueError("The original FITS does not match the benchmark input hash")
    raw, _ = science.read_product(payload, tic, observation["sector"], observation["pipeline"])
    first = round(float(np.nanmin(raw[:, 0])), 6)
    injections = [(0, 0, 0, 0), *((p, round(first + e, 6), d, depth) for p, e, d, depth in INJECTIONS)]
    cases, rows = [], []
    for index, injection in enumerate(injections):
        case = {"index": index, "injection": dict(zip(("period_days", "epoch_btjd", "duration_days", "depth_ppm"), injection))
                if index else None}
        for number, (name, config) in enumerate((("baseline", BASELINE), ("proposal", proposal))):
            case[name] = peak(raw, config, injection)
            rows.append((index, number, *injection, *(case[name][key] for key in MEASUREMENTS)))
        cases.append(case)
    metrics = {name: {"recovered": sum(case[name]["recovered"] for case in cases[1:]),
                      "unmodified_screened": cases[0][name]["screened"]} for name in ("baseline", "proposal")}
    files = {FILENAME: science.csv_bytes(np.asarray(rows), HEADER),
             **{name: Path(__file__).with_name(name.removesuffix(".txt")).read_bytes().replace(b"\r\n", b"\n")
                for name in SOURCE_NAMES}}
    report = {"schema": 1, "task_id": task["id"], "program": task["variant"], "queue": QUEUE,
              "tic": tic, "cohort": assignment["cohort"], "observations": [observation],
              "benchmark_version": VERSION, "reference": assignment["reference"],
              "baseline": BASELINE, "proposal": proposal, "metrics": metrics, "cases": cases,
              "runtime": {"python": platform.python_version(), **{name: version(name) for name in ("numpy", "scipy", "astropy")}},
              "artifact_hashes": {name: db.digest(content) for name, content in files.items()},
              "limitations": ["One previously screened sector with four synthetic injections. The trials are public and dependent.",
                              "An unmodified control crossing the screening threshold is not an astrophysical classification.",
                              "These measurements do not establish survey completeness or a false-alarm rate."]}
    return report, files


def validate_submission(task, report, artifacts, hashes):
    assignment = task["assignment"]
    expected = {"queue": QUEUE, "tic": assignment["tic"], "program": task["variant"], "cohort": assignment["cohort"],
                "observations": assignment["observations"], "benchmark_version": VERSION,
                "reference": assignment["reference"], "baseline": BASELINE}
    validate_proposal(report.get("proposal"))
    if any(report.get(key) != value for key, value in expected.items()) or not isinstance(report.get("runtime"), dict):
        raise ValueError("The methodology report must match the assigned benchmark and record dependency versions")
    if set(artifacts) != {FILENAME, *SOURCE_NAMES} or report.get("artifact_hashes") != hashes:
        raise ValueError("The benchmark CSV and its source attachments must match their SHA-256 values")
    series = artifacts[FILENAME]
    cases = report.get("cases")
    if (not isinstance(cases, list) or len(cases) != len(INJECTIONS) + 1
            or len(series) > 12000 or not series.startswith(HEADER + "\n")
            or len(series.splitlines()) != 2 * len(cases) + 1
            or not re.fullmatch(r"[0-9eE.,+\-\n]+", series[len(HEADER) + 1:])):
        raise ValueError("Expected a benchmark CSV from the paired evaluation")
    if any(len(artifacts[name].encode("utf-8")) > 256 * 1024 for name in SOURCE_NAMES):
        raise ValueError("A benchmark source attachment exceeds 256 KiB")
    return {"cohort": report["cohort"], "variant": task["variant"], "proposal": report["proposal"]}


def reproduce(report, cache):
    assignment = {key: report[key] for key in ("tic", "cohort", "observations", "benchmark_version", "reference")}
    task = {"assignment": assignment, "id": report["task_id"], "variant": report["program"]}
    _, files = analyze(task, cache, report["proposal"])
    if db.digest(files[FILENAME]) != report["artifact_hashes"].get(FILENAME):
        raise ValueError("Benchmark CSV SHA-256 mismatch. Check the evidence's source and dependency versions.")
    return {FILENAME: files[FILENAME]}
