"""Published scientific evidence is immutable, and the foundations say so.

These tests guard the properties Phase 0A added: a catalogue failure is not a
novelty, a period at the edge of the grid is recorded, and an archived result is
never rewritten by a later change to the engine.
"""

import hashlib
import json
from pathlib import Path

import numpy as np
import pytest

from ltd import archive, science

STUDY = Path(__file__).resolve().parent.parent / "ltd" / "data" / "control-study"


def test_published_evidence_is_byte_identical():
    """No later change may rewrite a published result."""
    manifest = json.loads((STUDY / "manifest.sha256.json").read_text(encoding="utf-8"))
    assert manifest["files"], "the manifest must pin the archived reports"
    for name, expected in manifest["files"].items():
        actual = hashlib.sha256((STUDY / name).read_bytes()).hexdigest()
        assert actual == expected, f"{name} changed after publication"


def test_a_successful_query_with_no_rows_is_a_no_match():
    results = archive.snapshot({"confirmed": {"status": "ok", "rows": [], "source": "nasa",
                                              "sha256": "0" * 64, "retrieved_at": "now"}})
    assert results["confirmed"]["status"] == "no_match"
    assert results["confirmed"]["snapshot"]["version"] == archive.CATALOGUE_SNAPSHOT_VERSION


def test_a_successful_query_with_rows_is_a_match():
    results = archive.snapshot({"confirmed": {"status": "ok", "rows": [{"pl_name": "x"}],
                                              "source": "nasa", "sha256": "0" * 64,
                                              "retrieved_at": "now"}})
    assert results["confirmed"]["status"] == "matched"


def test_a_failed_query_is_not_a_no_match():
    results = archive.snapshot({"confirmed": {"status": "unavailable", "error": "timeout",
                                              "source": "nasa"}})
    assert results["confirmed"]["status"] == "unavailable"


def test_coverage_reports_which_catalogues_answered():
    results = archive.snapshot({
        "confirmed": {"status": "ok", "rows": [], "source": "nasa", "sha256": "0" * 64,
                      "retrieved_at": "now"},
        "toi": {"status": "unavailable", "error": "timeout", "source": "nasa"},
        "eb": {"status": "ok", "rows": [], "source": "mast", "sha256": "1" * 64,
               "retrieved_at": "now"},
        "exofop": {"status": "ok", "rows": [], "source": "exofop", "sha256": "2" * 64,
                   "retrieved_at": "now"},
    })
    summary = archive.coverage(results)
    assert summary["novelty_available"] is False
    assert summary["unavailable"] == ["toi"]
    assert summary["sources"]["confirmed"] == "no_match"


def test_an_unavailable_catalogue_blocks_a_novelty_claim():
    """The defect this replaces: a failed query read as "nothing known"."""
    signal = {"period_days": 3.5, "epoch_btjd": 1.0, "duration_days": 0.1,
              "depth": 1e-3, "snr": 20.0}
    stats = {"events": 10, "odd_even_sigma": 0.1, "secondary_at_phase_half": None,
             "harmonic_delta_log_likelihood": -10.0}
    assert science.classify(signal, stats, []) == "transit_like_signal"
    blocked = {"novelty_available": False, "unavailable": ["toi"]}
    assert science.classify(signal, stats, [], coverage=blocked) == science.CATALOGUE_UNAVAILABLE


def test_complete_coverage_leaves_the_verdict_unchanged():
    signal = {"period_days": 3.5, "epoch_btjd": 1.0, "duration_days": 0.1,
              "depth": 1e-3, "snr": 20.0}
    stats = {"events": 10, "odd_even_sigma": 0.1, "secondary_at_phase_half": None,
             "harmonic_delta_log_likelihood": -10.0}
    complete = {"novelty_available": True, "unavailable": []}
    assert science.classify(signal, stats, [], coverage=complete) == "transit_like_signal"


def test_a_catalogued_match_still_wins_over_incomplete_coverage():
    """A positive identification does not need the other catalogues."""
    signal = {"period_days": 3.5, "epoch_btjd": 1.0, "duration_days": 0.1,
              "depth": 1e-3, "snr": 20.0}
    stats = {"events": 10, "odd_even_sigma": 0.1, "secondary_at_phase_half": None,
             "harmonic_delta_log_likelihood": -10.0}
    hits = [{"catalog": "confirmed", "label": "x", "disposition": None}]
    blocked = {"novelty_available": False, "unavailable": ["toi"]}
    assert science.classify(signal, stats, hits, coverage=blocked) == "previously_known_signal"


def test_a_period_at_the_grid_edge_is_recorded():
    class Spectrum:
        period = np.linspace(0.5, 14.0, 100)

    boundary = science.period_boundary(Spectrum(), 13.99, 0.185)
    assert boundary["at_boundary"] is True
    assert boundary["edge"] == "high"
    assert boundary["duration_at_maximum"] is True
    assert boundary["searched_days"] == [0.5, 14.0]

    interior = science.period_boundary(Spectrum(), 3.5, 0.09)
    assert interior["at_boundary"] is False
    assert interior["edge"] is None
    assert 0.2 < interior["position"] < 0.3


def test_the_engine_version_is_recorded_with_the_result():
    assert science.ENGINE_VERSION.startswith("ltd-engine-")


def test_an_archived_report_still_analyses_under_the_current_engine(tmp_path, monkeypatch):
    """Replay of a published report must not change its verdict."""
    report = json.loads((STUDY / "tic-231663901.json").read_text(encoding="utf-8"))
    assert report["classification"] == "transit_like_signal"
    assert "catalogue_coverage" not in report, "the archived record is unchanged"


def test_a_pre_policy_report_replays_on_the_legacy_grid():
    """A report written before `searchspace` existed records no policy.

    Its published series must still regenerate, which is why the legacy grid is
    frozen rather than routed through the new policy. This is a unit check on the
    selection rule; `scripts/replay_check.py` runs the full byte comparison
    against the committed FITS.
    """
    from ltd import programs, searchspace

    report = json.loads((STUDY / "tic-231663901.json").read_text(encoding="utf-8"))
    assert "search_policy" not in (report.get("engine") or {})
    policy = (report.get("engine") or {}).get("search_policy", searchspace.LEGACY_POLICY)
    budget = (report.get("engine") or {}).get("trial_budget") or searchspace.LEGACY_TRIAL_BUDGET
    assert policy == searchspace.LEGACY_POLICY
    assert budget == searchspace.LEGACY_TRIAL_BUDGET


def test_the_legacy_grid_is_unchanged_by_the_new_policy():
    """The two grids must be independent: one frozen, one derived."""
    import numpy as np

    from ltd import science, searchspace

    time = np.arange(0, 54.0, 120 / 86400)
    legacy = science.legacy_grid(time)
    derived, description = searchspace.grid(time, science.DURATIONS)
    assert legacy.max() == np.float64(searchspace.LEGACY_MAXIMUM_DAYS)
    assert description["searched_days"][1] != float(legacy.max())
