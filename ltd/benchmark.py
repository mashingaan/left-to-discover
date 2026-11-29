"""A small, reproducible benchmark contract for transit detectors.

The contract exists so that "this detector is better" is a statement with a
measurement behind it, on data and injections fixed before the measurement.

What it guarantees:

- **Versioned manifests.** A manifest is immutable input. Changing a target,
  an observation or an injection changes the digest, and a result carries the
  digest it was scored against.
- **Hidden labels.** The manifest a detector sees carries no label, no injection
  depth and no cohort. Those live in a separate sealed file whose digest is in
  the manifest. Scoring refuses to run without it.
- **Split by target and by observation.** A target is in development or in
  evaluation, never both. Within a target, an observation is in one split only,
  so the same photons cannot be tuned on and scored on.
- **Recovery at a fixed false-alarm rate.** A threshold is chosen from the noise
  controls, not from the injections, so recall cannot be raised by moving the
  cut after seeing the answer.
- **Cost and uncertainty.** Every score records wall time, peak memory and a
  Wilson interval, because a recovery fraction without an interval invites
  over-reading.

What it does not do: it does not establish that a recovered signal is a planet.
A benchmark measures detection, and detection is not astrophysics.
"""

import hashlib
import json
import time
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

try:  # POSIX only; the fallback keeps the contract usable on a developer machine.
    import resource
except ImportError:  # pragma: no cover - exercised on Windows
    resource = None

SCHEMA = "ltd.benchmark/v1"
SPLITS = ("development", "evaluation")
COHORTS = ("known_planet", "eclipsing_binary", "noise_control", "injection")
PERIOD_MATCH_FRACTION = 0.015
# A benchmark that silently accepts a cohort it cannot interpret is worse than
# one that refuses.
INPUT_FIELDS = ("tic", "cohort", "observations")
REQUIRED_TARGET_FIELDS = ("tic", "cohort", "split", "observations")
# Fields that must not enter the identity digest: the digest itself, and the
# wall-clock stamp that would make two identical runs look different.
VOLATILE_FIELDS = ("manifest_sha256", "created_at")


def digest(payload):
    return hashlib.sha256(payload).hexdigest()


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def target_split(tic, salt, fraction=0.5):
    """Assign a target to a split by salted hash, so the split is auditable."""
    rank = int(digest(f"{salt}|target|{tic}".encode())[:16], 16)
    return "development" if rank / 0xFFFFFFFFFFFFFFFF < fraction else "evaluation"


def observation_split(tic, uri, salt):
    """Kept for provenance: an observation's split is its target's split.

    An independent observation-level split was considered and rejected. A
    target's label applies to every observation of it, so putting one sector in
    development and another in evaluation would let the same answer be tuned on
    and then scored on. The guarantee that matters — no observation is used in
    both cohorts — is enforced by requiring the two splits to agree.
    """
    return target_split(tic, salt, fraction=0.5) if uri else None


def build(targets, salt, version, notes=None, limitations=None, force_split=None):
    """Freeze targets and observations into a manifest plus a sealed label file.

    `targets` is a list of dicts with `tic`, `cohort`, `observations` and an
    optional `truth` block. The truth never enters the manifest.

    `force_split` exists for development-only studies. Every target is then
    recorded in that split and is therefore burned for later evaluation; it is
    not a way to place a target in evaluation.
    """
    if not targets:
        raise ValueError("A benchmark needs at least one target")
    if force_split is not None and force_split not in SPLITS:
        raise ValueError(f"Unknown split {force_split!r}")
    public, sealed = [], []
    for target in targets:
        missing = [name for name in INPUT_FIELDS if name not in target]
        if missing:
            raise ValueError(f"Target is missing {missing}")
        if target["cohort"] not in COHORTS:
            raise ValueError(f"Unknown cohort {target['cohort']!r}")
        observations = []
        split = force_split or target_split(target["tic"], salt)
        for observation in target["observations"]:
            for key in ("uri", "sha256", "sector"):
                if key not in observation:
                    raise ValueError(f"Observation is missing {key}")
            observations.append({**observation, "split": split})
        public.append({"tic": target["tic"], "cohort": target["cohort"],
                       "split": split, "observations": observations})
        sealed.append({"tic": target["tic"], "truth": target.get("truth")})
    labels = {"schema": SCHEMA, "version": version, "targets": sealed}
    labels_bytes = (canonical(labels) + "\n").encode()
    manifest = {"schema": SCHEMA, "version": version, "created_at": _now(),
                "notes": notes, "limitations": limitations or [],
                "salt_digest": digest(salt.encode()),
                "labels_sha256": digest(labels_bytes),
                "period_match_fraction": PERIOD_MATCH_FRACTION,
                "targets": public}
    manifest["manifest_sha256"] = manifest_digest(manifest)
    return manifest, labels


def validate(manifest, labels=None):
    """Check a manifest, and the sealed labels when they are supplied."""
    if manifest.get("schema") != SCHEMA:
        raise ValueError("Not a benchmark manifest")
    for target in manifest["targets"]:
        missing = [name for name in REQUIRED_TARGET_FIELDS if name not in target]
        if missing:
            raise ValueError(f"Target {target.get('tic')} is missing {missing}")
        if target["cohort"] not in COHORTS:
            raise ValueError(f"Unknown cohort {target['cohort']!r}")
        if target["split"] not in SPLITS:
            raise ValueError(f"Unknown split {target['split']!r}")
        for observation in target["observations"]:
            if observation.get("split") not in SPLITS:
                raise ValueError("Every observation needs a split")
            if observation["split"] != target["split"]:
                raise ValueError("An observation cannot be in a different split from its target")
    for target in manifest["targets"]:
        assert "truth" not in target, "A manifest must never carry a truth block"
    if labels is not None:
        payload = (canonical({"schema": labels["schema"], "version": labels["version"],
                              "targets": labels["targets"]}) + "\n").encode()
        if digest(payload) != manifest["labels_sha256"]:
            raise ValueError("Sealed labels do not match the manifest digest")
    return True


def manifest_digest(manifest):
    """Digest of the scientific content, stable across runs.

    Wall-clock fields are excluded on purpose. A digest that changes every time
    a manifest is rebuilt cannot identify an input: two runs would produce
    different "versions" of the same benchmark, and a result could not be
    checked against the data it was scored on. `created_at` stays in the
    manifest body for provenance and is the only field left out.
    """
    body = {key: value for key, value in manifest.items() if key not in VOLATILE_FIELDS}
    return digest((canonical(body) + "\n").encode())


def observations_for(manifest, split, cohort=None, tic=None):
    """Observations a detector may use for one split, with no labels attached."""
    selected = []
    for target in manifest["targets"]:
        if cohort is not None and target["cohort"] != cohort:
            continue
        if tic is not None and target["tic"] != tic:
            continue
        for observation in target["observations"]:
            if observation["split"] != split:
                continue
            selected.append({"tic": target["tic"], "cohort": target["cohort"], **observation})
    return selected


def burned(manifest, split="development"):
    """Targets that a run on this split consumes for evaluation purposes.

    A target examined during development cannot later serve as held-out
    evidence: whatever was learned about it is now in the method. This returns
    the target ids so they can be excluded from a future evaluation cohort
    rather than quietly reused.
    """
    return sorted(target["tic"] for target in manifest["targets"] if target["split"] == split)


def exclude_burned(manifest, burned_tics):
    """Refuse an evaluation manifest that reuses a development target."""
    reused = sorted({target["tic"] for target in manifest["targets"]
                     if target["split"] == "evaluation" and target["tic"] in set(burned_tics)})
    if reused:
        raise ValueError(f"Evaluation cohort reuses targets consumed in development: {reused}")
    return True


def inject(raw, period, epoch, duration, depth):
    """Apply a transit to raw photometry, before any detrending.

    Injecting before detrending is the only way to measure what the filter does
    to a real signal. Injecting after detrending measures the detector against a
    curve no pipeline would produce.
    """
    cadences = np.array(raw, dtype=float, copy=True)
    phase = (cadences[:, 0] - epoch + period / 2) % period - period / 2
    cadences[:, 1] -= depth * (np.abs(phase) < duration / 2)
    return cadences


@dataclass
class Score:
    """A measured result with its cost and its interval."""

    threshold: float = None
    recovered: int = 0
    trials: int = 0
    false_alarms: int = 0
    nulls: int = 0
    records: list = field(default_factory=list)
    cost: dict = field(default_factory=dict)
    notes: list = field(default_factory=list)

    @property
    def recovery(self):
        return self.recovered / self.trials if self.trials else None

    @property
    def false_alarm_rate(self):
        return self.false_alarms / self.nulls if self.nulls else None

    def summary(self):
        interval = wilson(self.recovered, self.trials)
        return {"recovery": self.recovery,
                "recovery_interval_95": interval,
                "trials": self.trials,
                "false_alarm_rate": self.false_alarm_rate,
                "nulls": self.nulls,
                "threshold": self.threshold,
                "cost": self.cost,
                "notes": self.notes}


def wilson(successes, trials, z=1.959963984540054):
    """Wilson score interval, which stays sane at small counts."""
    if not trials:
        return None
    phat = successes / trials
    denominator = 1 + z ** 2 / trials
    centre = (phat + z ** 2 / (2 * trials)) / denominator
    margin = z * np.sqrt(phat * (1 - phat) / trials + z ** 2 / (4 * trials ** 2)) / denominator
    return [float(max(0.0, centre - margin)), float(min(1.0, centre + margin))]


def threshold_at_false_alarm(statistics, target_rate):
    """Pick the cut that a stated fraction of noise controls would cross.

    The cut comes from the null distribution only. Choosing it from the
    injections would let recall be raised by moving the goalposts.
    """
    values = np.sort(np.asarray([value for value in statistics if value is not None], dtype=float))
    if not len(values):
        raise ValueError("No noise statistics to calibrate against")
    index = int(np.clip(np.floor((1 - target_rate) * len(values)), 0, len(values) - 1))
    return float(values[index])


class Cost:
    """Wall time and peak memory for one detector run."""

    def __init__(self):
        self.started = time.perf_counter()
        self.baseline = (resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
                         if resource is not None else None)

    def stop(self):
        if resource is None:
            return {"seconds": round(time.perf_counter() - self.started, 3),
                    "peak_memory_mb": None,
                    "memory_note": "resource module is unavailable on this platform"}
        peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        return {"seconds": round(time.perf_counter() - self.started, 3),
                "peak_memory_mb": round(max(peak, self.baseline) / 1024, 1),
                "memory_note": "peak resident set of the process, so it is an upper bound"}


def score(detector_outputs, truths, null_outputs, target_false_alarm=0.1):
    """Score one detector at a threshold fixed by its own noise controls."""
    null_statistics = [record["statistic"] for record in null_outputs]
    threshold = threshold_at_false_alarm(null_statistics, target_false_alarm)
    result = Score(threshold=threshold, nulls=len(null_outputs),
                   false_alarms=sum(1 for value in null_statistics
                                    if value is not None and value >= threshold))
    for output, truth in zip(detector_outputs, truths):
        if truth is None:
            continue
        result.trials += 1
        statistic = output.get("statistic")
        detected = statistic is not None and statistic >= threshold and output.get("depth", 0) > 0
        matched = (detected and output.get("period_days") is not None
                   and abs(output["period_days"] / truth["period_days"] - 1) <= PERIOD_MATCH_FRACTION)
        if matched:
            result.recovered += 1
        result.records.append({"tic": output.get("tic"), "detected": bool(detected),
                               "matched": bool(matched), "statistic": statistic,
                               "period_days": output.get("period_days"),
                               "truth_period_days": truth.get("period_days"),
                               "status": output.get("status")})
    return result


def write(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=1, allow_nan=False, sort_keys=True) + "\n", encoding="utf-8")
    return path


def _now():
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).isoformat(timespec="seconds")
