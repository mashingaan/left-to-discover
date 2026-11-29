"""The benchmark contract must refuse to leak labels or overstate a result."""

import numpy as np
import pytest

from ltd import benchmark


def targets():
    return [
        {"tic": 1001, "cohort": "known_planet",
         "observations": [{"uri": "mast:a", "sha256": "0" * 64, "sector": 1}],
         "truth": {"period_days": 3.5, "depth": 0.001}},
        {"tic": 1002, "cohort": "noise_control",
         "observations": [{"uri": "mast:b", "sha256": "1" * 64, "sector": 1}],
         "truth": None},
    ]


def test_a_manifest_never_carries_truth():
    manifest, labels = benchmark.build(targets(), "salt", "v1")
    for target in manifest["targets"]:
        assert "truth" not in target
    assert benchmark.validate(manifest, labels)


def test_the_sealed_labels_are_digest_pinned():
    manifest, labels = benchmark.build(targets(), "salt", "v1")
    labels["targets"][0]["truth"]["period_days"] = 9.9
    with pytest.raises(ValueError):
        benchmark.validate(manifest, labels)


def test_the_split_is_stable_and_target_level():
    first, _ = benchmark.build(targets(), "salt", "v1")
    second, _ = benchmark.build(targets(), "salt", "v1")
    assert [t["split"] for t in first["targets"]] == [t["split"] for t in second["targets"]]
    # A different salt is a different randomisation, and must not be assumed equal.
    other, _ = benchmark.build(targets(), "different-salt", "v1")
    assert all(t["split"] in benchmark.SPLITS for t in other["targets"])


def test_an_observation_cannot_change_split():
    manifest, _ = benchmark.build(targets(), "salt", "v1")
    manifest["targets"][0]["observations"][0]["split"] = (
        "evaluation" if manifest["targets"][0]["split"] == "development" else "development")
    with pytest.raises(ValueError):
        benchmark.validate(manifest)


def test_an_unknown_cohort_is_refused():
    broken = targets()
    broken[0]["cohort"] = "interesting"
    with pytest.raises(ValueError):
        benchmark.build(broken, "salt", "v1")


def test_observations_for_filters_by_split_and_cohort():
    manifest, _ = benchmark.build(targets(), "salt", "v1")
    for split in ("development", "evaluation"):
        selected = benchmark.observations_for(manifest, split)
        assert all(item["split"] == split for item in selected)
        assert all("truth" not in item for item in selected)


def test_the_threshold_comes_from_the_null_distribution():
    nulls = list(np.linspace(0, 10, 101))
    cut = benchmark.threshold_at_false_alarm(nulls, 0.1)
    assert 8.5 <= cut <= 9.5


def test_the_wilson_interval_stays_inside_the_unit_range():
    low, high = benchmark.wilson(0, 10)
    assert 0 <= low <= high <= 1
    low, high = benchmark.wilson(10, 10)
    assert 0 <= low <= high <= 1
    assert benchmark.wilson(0, 0) is None


def test_scoring_uses_the_null_threshold_and_counts_a_period_match():
    null_outputs = [{"statistic": value} for value in np.linspace(0, 10, 101)]
    outputs = [
        {"tic": 1, "status": "ok", "statistic": 20.0, "period_days": 3.51, "depth": 0.001},
        {"tic": 2, "status": "ok", "statistic": 20.0, "period_days": 7.0, "depth": 0.001},
        {"tic": 3, "status": "ok", "statistic": 1.0, "period_days": 3.5, "depth": 0.001},
    ]
    truths = [{"period_days": 3.5}, {"period_days": 3.5}, {"period_days": 3.5}]
    result = benchmark.score(outputs, truths, null_outputs, target_false_alarm=0.1)
    assert result.trials == 3
    assert result.recovered == 1
    # The cut is inclusive, so the realized rate is at or just above the request.
    assert 9 <= result.false_alarms <= 11
    assert result.summary()["recovery_interval_95"] is not None


def test_a_negative_depth_is_not_a_detection():
    null_outputs = [{"statistic": value} for value in np.linspace(0, 10, 101)]
    outputs = [{"tic": 1, "status": "ok", "statistic": 30.0, "period_days": 3.5, "depth": -0.001}]
    result = benchmark.score(outputs, [{"period_days": 3.5}], null_outputs)
    assert result.recovered == 0


def test_injection_happens_before_detrending():
    time = np.arange(0, 10, 120 / 86400)
    raw = np.column_stack((time, np.ones(time.size), np.full(time.size, 1e-3),
                           np.zeros(time.size, dtype=int)))
    injected = benchmark.inject(raw, 3.5, 1.0, 0.1, 0.001)
    assert np.allclose(raw[:, 1], 1.0)
    assert injected[:, 1].min() < 1.0
    assert injected[:, 1].min() > 0.998


def test_the_manifest_digest_changes_with_the_content():
    manifest, _ = benchmark.build(targets(), "salt", "v1")
    before = benchmark.manifest_digest(manifest)
    manifest["targets"][0]["cohort"] = "eclipsing_binary"
    assert benchmark.manifest_digest(manifest) != before


def test_the_manifest_digest_is_stable_across_rebuilds(monkeypatch):
    """A digest that changes with the clock cannot identify an input."""
    monkeypatch.setattr(benchmark, "_now", lambda: "2026-11-29T00:00:00+00:00")
    first, _ = benchmark.build(targets(), "salt", "v1")
    monkeypatch.setattr(benchmark, "_now", lambda: "2027-04-01T12:34:56+00:00")
    second, _ = benchmark.build(targets(), "salt", "v1")
    assert first["created_at"] != second["created_at"]
    assert benchmark.manifest_digest(first) == benchmark.manifest_digest(second)
    assert first["manifest_sha256"] == second["manifest_sha256"]


def test_the_stored_digest_matches_the_recomputed_one():
    manifest, _ = benchmark.build(targets(), "salt", "v1")
    assert manifest["manifest_sha256"] == benchmark.manifest_digest(manifest)


def test_a_development_only_study_marks_every_target_as_burned():
    manifest, _ = benchmark.build(targets(), "salt", "v1", force_split="development")
    assert {t["split"] for t in manifest["targets"]} == {"development"}
    assert benchmark.burned(manifest) == sorted(t["tic"] for t in targets())


def test_an_evaluation_cohort_cannot_reuse_a_burned_target():
    manifest, _ = benchmark.build(targets(), "salt", "v1", force_split="evaluation")
    with pytest.raises(ValueError):
        benchmark.exclude_burned(manifest, [targets()[0]["tic"]])
    assert benchmark.exclude_burned(manifest, [999999])
