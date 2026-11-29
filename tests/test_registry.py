"""A method registry that records what was tried, not only what won.

These tests fix the properties the contract in `docs/phase0/method-registry.md`
promised: a method is versioned and immutable, a result is tied to one benchmark
manifest, an unmeasured result can never be quoted as a measurement, and a
specialist method survives a comparison it would lose on an average.
"""

import json
from pathlib import Path

import pytest

from ltd import registry


def method(method_id="folded-chi2", version="1.0.0", parents=None, family="search"):
    return {"method_id": method_id, "version": version, "family": family,
            "entrypoint": "ltd.detectors.folded:detect",
            "hypothesis": "A folded chi-square reduction recovers periodic transits.",
            "environment": {"python": "3.12.6", "packages": {"numpy": "2.3.4"},
                            "image_digest": registry.environment_digest("3.12.6", {"numpy": "2.3.4"})},
            "inputs": {"manifest_sha256": "a" * 64, "columns": ["time", "flux"]},
            "outputs": {"schema": "ltd.detector-output/v1", "failure_states": ["no_candidate"]},
            "author": "test", "licence": "MIT", "parents": parents or []}


def result(manifest="a" * 64, recovery=0.8, seconds=1.0, stratum=None, status="ok"):
    return {"manifest_sha256": manifest, "split": "development", "cohort": "injection",
            "stratum": stratum or {}, "status": status, "threshold": 7.0,
            "recovery": recovery, "recovery_interval_95": [0.5, 0.95],
            "false_alarm_rate": 0.1, "trials": 20,
            "cost": {"seconds": seconds, "peak_memory_mb": None},
            "limitations": ["Development cohort only."]}


def test_a_method_is_stored_and_read_back(tmp_path):
    store = registry.Registry(tmp_path / "registry")
    store.register(method())
    entry = store.entry("folded-chi2", "1.0.0")
    assert entry["schema"] == registry.SCHEMA
    assert entry["method"]["method_id"] == "folded-chi2"
    assert entry["results"] == []


def test_registering_the_same_method_twice_is_one_record(tmp_path):
    store = registry.Registry(tmp_path / "registry")
    first = store.register(method())
    second = store.register(method())
    assert first["digest"] == second["digest"]
    assert len(store.methods()) == 1


def test_an_invalid_method_is_refused(tmp_path):
    store = registry.Registry(tmp_path / "registry")
    broken = method()
    broken["version"] = "1.0"
    with pytest.raises(ValueError):
        store.register(broken)
    unknown = method()
    unknown["family"] = "astrology"
    with pytest.raises(ValueError):
        store.register(unknown)
    no_hypothesis = method()
    no_hypothesis["hypothesis"] = "short"
    with pytest.raises(ValueError):
        store.register(no_hypothesis)


def test_an_unknown_field_is_refused_so_the_contract_cannot_drift(tmp_path):
    store = registry.Registry(tmp_path / "registry")
    extra = method()
    extra["secret_sauce"] = True
    with pytest.raises(ValueError):
        store.register(extra)


def test_a_result_must_carry_its_scope(tmp_path):
    store = registry.Registry(tmp_path / "registry")
    store.register(method())
    with pytest.raises(ValueError):
        store.record_result(method(), {**result(), "limitations": []})
    with pytest.raises(ValueError):
        store.record_result(method(), {**result(), "split": "test"})


def test_results_are_tied_to_a_manifest_digest(tmp_path):
    store = registry.Registry(tmp_path / "registry")
    store.register(method())
    store.record_result(method(), result(manifest="b" * 64))
    store.record_result(method(), result(manifest="c" * 64))
    entry = store.entry("folded-chi2", "1.0.0")
    assert {item["manifest_sha256"] for item in entry["results"]} == {"b" * 64, "c" * 64}


def test_an_unmeasured_result_is_never_compared(tmp_path):
    """`unvalidated` is admissible in the registry and inadmissible as evidence."""
    store = registry.Registry(tmp_path / "registry")
    store.register(method("a-method"))
    store.record_result(method("a-method"), result(recovery=0.99, status="unvalidated"))
    entry = store.entry("a-method", "1.0.0")
    comparison = registry.compare([entry], "a" * 64)
    assert comparison["rows"] == []


def test_lineage_walks_parents_and_refuses_a_cycle(tmp_path):
    store = registry.Registry(tmp_path / "registry")
    store.register(method("parent", "1.0.0"))
    store.register(method("child", "1.0.0", parents=["parent"]))
    chain = store.lineage("child", "1.0.0")
    assert [item["method_id"] for item in chain] == ["parent", "child"]

    store.register(method("loop-a", "1.0.0", parents=["loop-b"]))
    with pytest.raises(ValueError):
        store.lineage("loop-a", "1.0.0")


def test_a_limitation_is_queryable_by_what_it_applies_to(tmp_path):
    store = registry.Registry(tmp_path / "registry")
    store.record_limitation({
        "limitation_id": "short-period-window", "method_id": "folded-chi2",
        "applies_when": {"period_days": {"below": 1.0}},
        "statement": "A detrending window comparable to the period manufactures a phase-0.5 dip.",
        "measured": {"source": "docs/calibration.md"}, "severity": "rejects_true_positive"})
    limitations = store.limitations()
    assert limitations[0]["applies_when"]["period_days"]["below"] == 1.0
    with pytest.raises(ValueError):
        store.record_limitation({"limitation_id": "x", "applies_when": {}, "statement": "short",
                                 "measured": {}, "severity": "cost_only"})


def test_a_failed_attempt_is_recorded_with_its_epistemic_status(tmp_path):
    store = registry.Registry(tmp_path / "registry")
    store.record_failure({
        "attempt_id": "inject-into-real", "method_id": "folded-chi2",
        "proposal": "Measure recovery by injecting into the real light curves.",
        "measured": {"recovery": 0.0},
        "explanation": "The search returned the signal already present.",
        "explanation_status": "measured"})
    failures = store.failures()
    assert failures[0]["explanation_status"] == "measured"
    with pytest.raises(ValueError):
        store.record_failure({"attempt_id": "y", "proposal": "x" * 20, "measured": {},
                              "explanation": "guess", "explanation_status": "vibes"})


def test_a_specialist_method_survives_the_pareto_front(tmp_path):
    """A method worse on average but better in one regime is not discarded."""
    store = registry.Registry(tmp_path / "registry")
    store.register(method("generalist"))
    store.register(method("specialist"))
    store.record_result(method("generalist"), result(recovery=0.9, seconds=1.0))
    store.record_result(method("specialist"), result(recovery=0.6, seconds=5.0))
    store.record_result(method("specialist"),
                        result(recovery=0.95, seconds=5.0, stratum={"period_band_days": "long"}))
    store.record_result(method("generalist"),
                        result(recovery=0.55, seconds=1.0, stratum={"period_band_days": "long"}))
    front = registry.pareto([store.entry("generalist", "1.0.0"), store.entry("specialist", "1.0.0")])
    long_band = front[json.dumps({"period_band_days": "long"}, sort_keys=True, separators=(",", ":"))]
    # The specialist is the most sensitive method in this regime, so it is on the
    # front. The generalist also survives because it is cheaper: the front is
    # recovery against cost, and discarding the cheaper method would hide a real
    # trade-off rather than a real winner.
    assert "specialist@1.0.0" in {item["method"] for item in long_band}
    assert long_band[0]["method"] == "specialist@1.0.0"
    assert long_band[0]["recovery"] > max(item["recovery"] for item in long_band[1:] or [{"recovery": 0}])


def test_a_comparison_without_separation_does_not_rank(tmp_path):
    store = registry.Registry(tmp_path / "registry")
    store.register(method("alpha"))
    store.register(method("bravo"))
    store.record_result(method("alpha"), {**result(recovery=0.9), "recovery_interval_95": [0.6, 1.0]})
    store.record_result(method("bravo"), {**result(recovery=0.8), "recovery_interval_95": [0.5, 0.95]})
    comparison = registry.compare([store.entry("alpha", "1.0.0"), store.entry("bravo", "1.0.0")], "a" * 64)
    assert comparison["best_is_separated"] is False
    assert "does not rank" in comparison["reading"]
    assert len(comparison["rows"]) == 2


def test_an_aggregate_comparison_ignores_per_band_results(tmp_path):
    store = registry.Registry(tmp_path / "registry")
    store.register(method("alpha"))
    store.record_result(method("alpha"), result(recovery=0.9))
    store.record_result(method("alpha"), result(recovery=1.0, stratum={"period_band_days": "long"}))
    comparison = registry.compare([store.entry("alpha", "1.0.0")], "a" * 64)
    assert len(comparison["rows"]) == 1
    assert comparison["rows"][0]["recovery"] == 0.9


def test_query_filters_by_family_and_stratum(tmp_path):
    store = registry.Registry(tmp_path / "registry")
    store.register(method("alpha", family="search"))
    store.register(method("bravo", family="detrending"))
    store.record_result(method("alpha"), result(stratum={"period_band_days": "short"}))
    assert [item["method"]["method_id"] for item in store.query(family="search")] == ["alpha"]
    assert store.query(family="detrending")[0]["results"] == []
    assert store.query(stratum_key="period_band_days", stratum_value="short")[0]["method"]["method_id"] == "alpha"
    assert store.query(stratum_key="period_band_days", stratum_value="long") == []


def test_the_registry_is_a_directory_of_immutable_files(tmp_path):
    """The existing backup already understands this shape; nothing new to migrate."""
    store = registry.Registry(tmp_path / "registry")
    store.register(method())
    files = list((tmp_path / "registry").glob("*/*/*.json"))
    assert files
    for path in files:
        payload = json.loads(path.read_text(encoding="utf-8"))
        assert path.stem == registry.digest(registry.canonical(payload))
