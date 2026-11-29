"""A versioned, evidence-linked record of scientific methods and their results.

The purpose is cumulative capability, not a leaderboard. A registry that stores
only winners forces every later contributor to rediscover the same dead ends, so
this one stores four things with equal standing:

- **methods**, immutable per version, with the hypothesis they encode;
- **results**, one per (method version, benchmark manifest, split, cohort);
- **limitations**, structured so a later agent can ask "which methods are known
  to fail for periods below one day" without reading every report;
- **failures**, attempts that did not improve anything, with what was measured
  and what would have to change for the attempt to be worth repeating.

Storage is the existing content-addressed object store, not a new database. Each
record is a file named by its own SHA-256, so a result cannot be edited after the
fact without changing its name, and `assemble` rebuilds the schema-shaped entry
from the parts. That choice also keeps the coordinator's backup and restore path
unchanged: a registry is a directory of immutable files, which the existing
backup already understands.

Everything here is a *record*. Promotion is an operator action with a written
reason, and nothing in this module promotes anything.
"""

import hashlib
import json
from pathlib import Path

SCHEMA = "ltd.method-registry/v1"
FAMILIES = ("detrending", "search", "screening", "parameter_estimation", "pixel",
            "multi_sector", "noise_model")
COHORTS = ("known_planet", "eclipsing_binary", "noise_control", "injection")
SPLITS = ("development", "evaluation")
STATUSES = ("ok", "failed_to_run", "invalid_output", "unvalidated")
SEVERITIES = ("rejects_true_positive", "accepts_false_positive", "degrades_precision", "cost_only")
PROMOTION = ("proposed", "evaluated", "candidate", "promoted", "rejected", "rolled_back")
# A method that has not been measured is admissible and must never be quoted as a
# measurement. This is the one rule the registry enforces on read as well as write.
UNMEASURED = ("unvalidated", "failed_to_run", "invalid_output")


def digest(payload):
    if isinstance(payload, str):
        payload = payload.encode()
    return hashlib.sha256(payload).hexdigest()


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def _identifier(value):
    return digest(canonical(value))


# ---------------------------------------------------------------------------
# Validation, against the frozen contract in ltd/data/schemas
# ---------------------------------------------------------------------------

def validate_method(method):
    """Check a method record against the frozen contract.

    Implemented explicitly rather than through a schema library so that the
    package keeps its pinned dependency set. Every rule here mirrors a constraint
    in `ltd/data/schemas/method-registry-v1.json`.
    """
    import re

    required = ("method_id", "version", "family", "entrypoint", "environment",
                "inputs", "outputs", "author", "licence", "hypothesis")
    missing = [name for name in required if name not in method]
    if missing:
        raise ValueError(f"Method is missing {missing}")
    extra = set(method) - set(required) - {"supersedes", "parents", "promotion", "notes"}
    if extra:
        raise ValueError(f"Unknown method fields {sorted(extra)}")
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{2,63}", method["method_id"]):
        raise ValueError("method_id must be a lowercase slug of 3 to 64 characters")
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", method["version"]):
        raise ValueError("version must be semantic, e.g. 1.0.0")
    if method["family"] not in FAMILIES:
        raise ValueError(f"Unknown family {method['family']!r}")
    if len(method["hypothesis"]) < 20:
        raise ValueError("A method must state a hypothesis of at least 20 characters")
    environment = method["environment"]
    for key in ("python", "packages", "image_digest"):
        if key not in environment:
            raise ValueError(f"environment is missing {key}")
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", environment["image_digest"]):
        raise ValueError("image_digest must be a sha256 digest")
    inputs = method["inputs"]
    if not re.fullmatch(r"[0-9a-f]{64}", inputs.get("manifest_sha256", "")):
        raise ValueError("inputs.manifest_sha256 must be a benchmark digest")
    if not inputs.get("columns"):
        raise ValueError("inputs.columns must name the required columns")
    outputs = method["outputs"]
    if not outputs.get("schema") or not outputs.get("failure_states"):
        raise ValueError("outputs must name a schema and its failure states")
    for parent in method.get("parents") or []:
        if not isinstance(parent, str) or not parent:
            raise ValueError("parents must be method identifiers")
    return True


def validate_result(result):
    required = ("manifest_sha256", "split", "cohort", "stratum", "status", "cost", "limitations")
    missing = [name for name in required if name not in result]
    if missing:
        raise ValueError(f"Result is missing {missing}")
    if result["split"] not in SPLITS:
        raise ValueError("Unknown split")
    if result["cohort"] not in COHORTS:
        raise ValueError("Unknown cohort")
    if result["status"] not in STATUSES:
        raise ValueError("Unknown status")
    if "seconds" not in result["cost"]:
        raise ValueError("cost must record seconds")
    if not result["limitations"]:
        raise ValueError("A result without a limitation is a result without a scope")
    recovery = result.get("recovery")
    if recovery is not None and not 0 <= recovery <= 1:
        raise ValueError("recovery must be a fraction")
    return True


def environment_digest(python, packages):
    """A stable identifier for a described environment.

    The contract field is called `image_digest`. For a method evaluated in the
    coordinator's own interpreter there is no container image, so this hashes the
    interpreter and package description instead. It is documented as such because
    a reader comparing two results needs to know that the identifier describes an
    environment rather than a layer.
    """
    return "sha256:" + digest(canonical({"python": python, "packages": dict(sorted(packages.items()))}))


# ---------------------------------------------------------------------------
# Store
# ---------------------------------------------------------------------------

class Registry:
    """An append-only directory of immutable scientific records."""

    def __init__(self, root):
        self.root = Path(root)

    def _write(self, kind, payload):
        checksum = digest(canonical(payload).encode())
        destination = self.root / kind / checksum[:2] / f"{checksum}.json"
        destination.parent.mkdir(parents=True, exist_ok=True)
        if not destination.exists():
            destination.write_text(json.dumps(payload, indent=1, sort_keys=True,
                                              allow_nan=False) + "\n", encoding="utf-8")
        return checksum

    def _read(self, path):
        return json.loads(Path(path).read_text(encoding="utf-8"))

    def _records(self, kind):
        directory = self.root / kind
        if not directory.exists():
            return []
        return [self._read(path) for path in sorted(directory.glob("*/*.json"))]

    def register(self, method, promotion="proposed"):
        """Store a method version. Idempotent: the same method is one record."""
        validate_method(method)
        if promotion not in PROMOTION:
            raise ValueError(f"Unknown promotion status {promotion!r}")
        record = {"kind": "method", "method": method, "promotion": promotion}
        checksum = self._write("methods", record)
        return {"digest": checksum, **record}

    def record_result(self, method, result):
        validate_result(result)
        record = {"kind": "result", "method_id": method["method_id"],
                  "version": method["version"], "result": result}
        return {"digest": self._write("results", record), **record}

    def record_limitation(self, limitation):
        for key in ("limitation_id", "applies_when", "statement", "measured", "severity"):
            if key not in limitation:
                raise ValueError(f"Limitation is missing {key}")
        if limitation["severity"] not in SEVERITIES:
            raise ValueError("Unknown limitation severity")
        if len(limitation["statement"]) < 20:
            raise ValueError("A limitation must be stated in at least 20 characters")
        record = {"kind": "limitation", **limitation}
        return {"digest": self._write("limitations", record), **record}

    def record_failure(self, failure):
        for key in ("attempt_id", "proposal", "measured", "explanation", "explanation_status"):
            if key not in failure:
                raise ValueError(f"Failure is missing {key}")
        if failure["explanation_status"] not in ("measured", "speculation"):
            raise ValueError("An explanation must be marked measured or speculation")
        if len(failure["proposal"]) < 20:
            raise ValueError("A failed attempt must record what was proposed")
        record = {"kind": "failure", **failure}
        return {"digest": self._write("failures", record), **record}

    # -- reads ------------------------------------------------------------

    def methods(self):
        return [self._read(path) for path in sorted((self.root / "methods").glob("*/*.json"))] \
            if (self.root / "methods").exists() else []

    def results(self):
        return self._records("results")

    def limitations(self):
        return self._records("limitations")

    def failures(self):
        return self._records("failures")

    def versions(self, method_id):
        found = {record["method"]["version"] for record in self.methods()
                 if record["method"]["method_id"] == method_id}
        return sorted(found, key=lambda value: tuple(int(part) for part in value.split(".")))

    def latest(self, method_id):
        versions = self.versions(method_id)
        if not versions:
            return None
        return self.entry(method_id, versions[-1])

    def entry(self, method_id, version):
        """Assemble the schema-shaped entry for one method version."""
        methods = [record for record in self.methods()
                   if record["method"]["method_id"] == method_id
                   and record["method"]["version"] == version]
        if not methods:
            return None
        method = methods[0]["method"]
        results = [record["result"] for record in self.results()
                   if record["method_id"] == method_id and record["version"] == version]
        limitations = [record for record in self.limitations()
                       if record.get("method_id") in (None, method_id)]
        failures = [record for record in self.failures()
                    if record.get("method_id") in (None, method_id)]
        return {"schema": SCHEMA, "method": method,
                "promotion": methods[0]["promotion"],
                "results": results, "limitations": limitations, "failures": failures}

    def lineage(self, method_id, version):
        """Every ancestor of a method version, oldest first.

        A lineage that cannot be walked is a lineage that cannot be audited, so a
        missing parent raises rather than being skipped.
        """
        chain, seen = [], set()
        current = (method_id, version)
        while current:
            if current in seen:
                raise ValueError(f"Method lineage contains a cycle at {current}")
            seen.add(current)
            entry = self.entry(*current)
            if entry is None:
                raise ValueError(f"Method lineage references an unregistered version {current}")
            chain.append({"method_id": current[0], "version": current[1]})
            parents = entry["method"].get("parents") or []
            current = None
            if parents:
                parent_id = parents[0]
                versions = self.versions(parent_id)
                if not versions:
                    raise ValueError(f"Parent {parent_id} is not registered")
                current = (parent_id, versions[-1])
        return list(reversed(chain))

    def query(self, family=None, promotion=None, stratum_key=None, stratum_value=None):
        """Methods and results matching a family, status or measured stratum."""
        matches = []
        for record in self.methods():
            method = record["method"]
            if family is not None and method["family"] != family:
                continue
            if promotion is not None and record["promotion"] != promotion:
                continue
            entry = self.entry(method["method_id"], method["version"])
            if stratum_key is not None:
                keep = [result for result in entry["results"]
                        if (result.get("stratum") or {}).get(stratum_key) == stratum_value]
                if not keep:
                    continue
                entry = {**entry, "results": keep}
            matches.append(entry)
        return matches


# ---------------------------------------------------------------------------
# Comparison
# ---------------------------------------------------------------------------

def _measured(result):
    """A result only counts as a measurement if it ran and produced a number."""
    return (result["status"] not in UNMEASURED and result.get("recovery") is not None)


def pareto(entries):
    """Non-dominated method versions, per stratum.

    A single leaderboard hides the case that matters most: a method that is worse
    on average and better on one regime. The front is computed inside each
    stratum, on recovery against cost, so a specialist survives.
    """
    grouped = {}
    for entry in entries:
        name = f"{entry['method']['method_id']}@{entry['method']['version']}"
        for result in entry["results"]:
            if not _measured(result):
                continue
            key = canonical(result.get("stratum") or {})
            grouped.setdefault(key, []).append({
                "method": name, "stratum": result.get("stratum"),
                "recovery": result["recovery"],
                "interval": result.get("recovery_interval_95"),
                "false_alarm_rate": result.get("false_alarm_rate"),
                "seconds": result["cost"]["seconds"],
                "manifest_sha256": result["manifest_sha256"]})
    front = {}
    for key, rows in grouped.items():
        keep = []
        for row in rows:
            dominated = any(
                other is not row
                and other["recovery"] >= row["recovery"]
                and other["seconds"] <= row["seconds"]
                and (other["recovery"] > row["recovery"] or other["seconds"] < row["seconds"])
                for other in rows)
            if not dominated:
                keep.append(row)
        front[key] = sorted(keep, key=lambda item: (-item["recovery"], item["seconds"]))
    return front


def compare(entries, manifest_sha256, stratum=None):
    """Paired comparison of every measured method on one benchmark manifest.

    With no `stratum`, only aggregate results are compared. A per-band result is
    a different measurement of a different population, and mixing the two into one
    ranking would compare a method against itself.

    The comparison refuses to rank when the intervals overlap, because a ranking
    without a separation is a preference dressed as a measurement.
    """
    rows = []
    for entry in entries:
        for result in entry["results"]:
            if result["manifest_sha256"] != manifest_sha256 or not _measured(result):
                continue
            result_stratum = result.get("stratum") or {}
            if stratum is None and result_stratum:
                continue
            if stratum is not None and result_stratum != stratum:
                continue
            rows.append({"method": f"{entry['method']['method_id']}@{entry['method']['version']}",
                         "recovery": result["recovery"],
                         "interval": result.get("recovery_interval_95"),
                         "false_alarm_rate": result.get("false_alarm_rate"),
                         "seconds": result["cost"]["seconds"],
                         "trials": result.get("trials")})
    rows.sort(key=lambda item: (-item["recovery"], item["seconds"]))
    separated = None
    if len(rows) >= 2:
        best, second = rows[0], rows[1]
        if best["interval"] and second["interval"]:
            separated = best["interval"][0] > second["interval"][1]
    return {"manifest_sha256": manifest_sha256, "rows": rows,
            "best_is_separated": separated,
            "reading": ("the leading method is separated from the next at 95%"
                        if separated else
                        "the intervals overlap, so this comparison does not rank them")}
