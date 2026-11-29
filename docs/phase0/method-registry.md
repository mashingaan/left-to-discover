# Method registry: interface contract (Phase 0D, defined not implemented)

This document defines the interface a future method registry must satisfy. It
does not implement one. The purpose of defining it now is that Phase 0A's
detector and benchmark already produce the artifacts a registry will need, so a
later implementation does not have to reinterpret them.

The goal is cumulative capability, not throughput. A registry that records only
winners produces a leaderboard; a registry that records what was tried, what
failed, and where each method's measured competence ends produces a research
memory that later contributors can build on without repeating the work.

## What a method is

A method is an **executable, versioned, sandboxed scientific artifact**. It is
not a paragraph of advice and not a patch to the reference engine. It must be
runnable without a human present, on a named dataset, and it must produce a
result that the benchmark contract can score.

Minimum fields:

| Field | Meaning |
| --- | --- |
| `method_id` | Stable identifier, immutable once used in a result. |
| `version` | Monotonic. A change to any scientific behaviour is a new version. |
| `family` | `detrending`, `search`, `screening`, `parameter_estimation`, `pixel`, `multi_sector`, `noise_model`. |
| `entrypoint` | How the sandbox invokes it. A registry without an entrypoint is a bibliography. |
| `environment` | Pinned interpreter and library versions, plus the image digest. |
| `inputs` | The manifest digest it accepts, and the columns it requires. |
| `outputs` | The result schema it produces, including its failure states. |
| `author` | Contributor identity, for credit and for exclusion from replication. |
| `licence` | Required. A method without a licence cannot be redistributed. |

## What a result is

A result is a measurement of one method version on one benchmark manifest at one
split, with its cost and its interval.

Required fields: `method_id`, `version`, `manifest_sha256`, `split`, `cohort`,
`threshold`, `recovery`, `recovery_interval_95`, `false_alarm_rate`, `cost`,
`status`, `limitations`.

`status` must distinguish at least `ok`, `failed_to_run`, `invalid_output` and
`unvalidated`. A result with `status: unvalidated` is admissible in the registry
and must never be quoted as a measurement.

## Scientific limitations are first-class records

A limitation is a structured record, not prose:

```json
{
  "limitation_id": "folded-chi2-short-period-window",
  "method_id": "folded-chi2",
  "applies_when": {"period_days": {"below": 1.0}},
  "statement": "A detrending window comparable to the orbital period manufactures a phase-0.5 feature.",
  "measured": {"source": "docs/calibration.md", "effect": "rejects real transits"},
  "severity": "rejects_true_positive"
}
```

The point of structure is that a later agent can query "which methods are known
to fail for periods below one day" without reading every report.

## Failed experiments are records, not silence

A method that was tried and did not improve anything is an asset. The registry
must store:

- what was proposed, in enough detail to reconstruct the attempt;
- what was measured, including a negative result;
- why it is believed to have failed, marked as explanation or as speculation;
- what would have to change for the attempt to be worth repeating.

A registry that only stores successes forces every new contributor to rediscover
the same dead ends.

## Verified performance by astronomical stratum

Performance is never a single number. A result is stored per stratum: target
brightness, photometric precision, stellar variability class, orbital period
range, transit depth and duration, number of sectors, cadence.

A method can be excellent at 1% precision on quiet stars and useless at 0.1%
precision on active ones, and a registry that averages those into one number has
thrown away the only information a later contributor needs.

## Previously investigated parameter regions

The registry records the regions of parameter space that have been searched, so
that a new proposal can be checked against them. This is the coverage record,
and its single hard rule is that **coverage is not absence**: a region with no
detections is a region that was searched, not a region that is empty.

## Sandboxing and trust

- No method runs on the production coordinator. Methods run in a sandbox with no
  network, a read-only input mount and a bounded CPU and memory budget.
- A method's output is data, never instructions. It cannot modify the reference
  engine, the store or another method's record.
- Promotion of a method to the production path is an operator action with a
  written reason, and it is reversible.
- The reference engine remains available and unmodified as a baseline. A
  registry in which the baseline can drift is a registry that cannot measure
  anything.

## Interface, not implementation

A minimal API surface, so a later phase can implement it without redesign:

```text
register(method_manifest) -> method_id, version
propose(experiment) -> experiment_id
run(experiment_id, sandbox) -> result
score(result, manifest) -> scored_result
record_limitation(limitation) -> limitation_id
record_failure(attempt, explanation) -> attempt_id
query(method_family, stratum, parameter_region) -> methods, results, limitations
promote(method_id, version, reason) -> production_pointer
```

Nothing in Phase 0A implements these. The schema in
`ltd/data/schemas/method-registry-v1.json` is the machine-checkable part, and it
exists so that a later implementation is validated against a frozen contract
rather than an evolving one.
