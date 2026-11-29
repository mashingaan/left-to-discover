"""A second implementation must change the verification level, and must not vote.

These tests fix the distinction the project previously blurred: recomputation
(L1) proves the bytes came from the code, and an independent implementation (L2)
asks whether a different code path reaches the same answer. Neither establishes
that the signal is astrophysical, and the tests say so in the same place the code
does.
"""

import json
from pathlib import Path

import pytest

from ltd import heterogeneous

CONTROL = Path(__file__).resolve().parent.parent / "control-fits"
STUDY = Path(__file__).resolve().parent.parent / "ltd" / "data" / "control-study"
TIC = 279569718  # a catalogued eclipsing binary at 3.979 d


def signal(period, depth=0.01, t0=0.0, duration=0.09, error=1e-4):
    return {"period_days": period, "epoch_btjd": t0, "duration_days": duration,
            "depth": depth, "depth_error": error}


def test_the_same_period_and_depth_is_agreement():
    record = heterogeneous.compare(signal(3.5), signal(3.5))
    assert record["status"] == heterogeneous.AGREEMENT
    assert record["harmonic"] == 1.0


def test_a_half_period_is_an_ambiguity_not_a_different_signal():
    record = heterogeneous.compare(signal(7.0), signal(3.5))
    assert record["status"] == heterogeneous.HARMONIC
    assert record["harmonic"] == 0.5


def test_a_third_of_the_period_is_also_a_harmonic():
    record = heterogeneous.compare(signal(9.0), signal(3.0))
    assert record["status"] == heterogeneous.HARMONIC


def test_a_genuinely_different_period_is_reported_as_such():
    record = heterogeneous.compare(signal(3.5), signal(5.1))
    assert record["status"] == heterogeneous.PERIOD_DIFFERS


def test_the_same_period_with_a_materially_different_depth_is_flagged():
    record = heterogeneous.compare(signal(3.5, depth=0.010, error=1e-4),
                                   signal(3.5, depth=0.004, error=1e-4))
    assert record["status"] == heterogeneous.DEPTH_DIFFERS
    assert record["depth_sigma"] > heterogeneous.DEPTH_SIGMA


def test_a_depth_difference_within_the_errors_is_agreement():
    record = heterogeneous.compare(signal(3.5, depth=0.0100, error=1e-3),
                                   signal(3.5, depth=0.0101, error=1e-3))
    assert record["status"] == heterogeneous.AGREEMENT


def test_a_reference_signal_with_no_independent_counterpart_is_recorded():
    record = heterogeneous.compare(signal(3.5), None)
    assert record["status"] == heterogeneous.ONLY_REFERENCE


def test_a_reference_signal_with_no_period_does_not_apply():
    record = heterogeneous.compare({"period_days": None}, signal(3.5))
    assert record["status"] == heterogeneous.NOT_APPLICABLE


def test_every_status_has_an_interpretation():
    statuses = (heterogeneous.AGREEMENT, heterogeneous.HARMONIC,
                heterogeneous.PERIOD_DIFFERS, heterogeneous.DEPTH_DIFFERS,
                heterogeneous.ONLY_REFERENCE, heterogeneous.ONLY_INDEPENDENT,
                heterogeneous.DETECTOR_UNAVAILABLE, heterogeneous.NOT_APPLICABLE)
    for status in statuses:
        assert heterogeneous.INTERPRETATION[status].strip(), status
    # The one that most needs the caveat is the one that reads like success.
    assert "not evidence" in heterogeneous.INTERPRETATION[heterogeneous.AGREEMENT]


def test_agreement_does_not_establish_astrophysics():
    summary = heterogeneous.summarise({"level": heterogeneous.LEVEL,
                                       "status": heterogeneous.AGREEMENT, "applied": True})
    assert summary["establishes"] == "implementation independence"
    assert summary["does_not_establish"] == "astrophysical validation"


def test_only_a_researchable_status_produces_a_task():
    agreement = heterogeneous.research_task("report-id", {"status": heterogeneous.AGREEMENT})
    assert agreement is None
    task = heterogeneous.research_task("report-id", {"status": heterogeneous.HARMONIC,
                                                     "comparison": {"reference_period_days": 7.0,
                                                                    "independent_period_days": 3.5}})
    assert task["kind"] == "detector_disagreement"
    assert task["hypothesis"]
    assert task["analysis"]
    assert "not a rejection" in task["not_a_conclusion"].lower()


def test_a_disabled_stage_reports_the_level_it_actually_reached():
    record = heterogeneous.verify({"variant": "periodic", "assignment": {}},
                                  {"signal": signal(3.5)}, CONTROL, enabled=False)
    assert record["applied"] is False
    assert record["level"] == "L1_recomputation"
    assert record["status"] == "disabled"


def test_a_single_transit_search_is_not_applicable():
    record = heterogeneous.verify({"variant": "single-transit", "assignment": {}},
                                  {"signal": signal(None)}, CONTROL)
    assert record["status"] == heterogeneous.NOT_APPLICABLE


def archived_task(tic=TIC):
    report = json.loads((STUDY / f"tic-{tic}.json").read_text(encoding="utf-8"))
    observations = [{key: observation[key]
                     for key in ("uri", "name", "sha256", "sector", "pipeline")}
                    for observation in report["observations"]]
    return {"variant": "periodic", "tic": tic, "assignment": {"tic": tic, "observations": observations}}


def test_the_independent_detector_runs_on_pinned_archived_photometry():
    """Real FITS, no network: the stage must actually execute."""
    task = archived_task()
    record = heterogeneous.verify(task, {"signal": signal(3.979)}, CONTROL)
    assert record["applied"] is True, record
    assert record["level"] == heterogeneous.LEVEL
    assert record["status"] in (heterogeneous.AGREEMENT, heterogeneous.HARMONIC,
                                heterogeneous.PERIOD_DIFFERS, heterogeneous.DEPTH_DIFFERS,
                                heterogeneous.ONLY_REFERENCE)
    assert record["independent_signal"]["period_days"] is not None
    assert record["resolves"] == "not_planet_validation"


def test_a_disagreement_on_real_photometry_produces_an_executed_adjudication():
    task = archived_task()
    # Claim a period the detector will not reproduce, so the status is researchable.
    record = heterogeneous.verify(task, {"signal": signal(7.13)}, CONTROL)
    adjudication = heterogeneous.adjudicate(task, {"signal": signal(7.13)}, record, CONTROL)
    assert adjudication is not None
    if record["status"] in heterogeneous.RESEARCHABLE:
        assert adjudication["status"] == "executed"
        assert adjudication["conclusion"]
        assert adjudication["candidates"]
        assert "does not establish the cause" in adjudication["not_a_conclusion"]


def test_an_unreadable_archive_is_a_level_reduction_not_a_crash():
    task = {"variant": "periodic", "tic": 1,
            "assignment": {"tic": 1, "observations": [{"uri": "mast:x", "sector": 1,
                                                       "pipeline": "SPOC"}]}}
    record = heterogeneous.verify(task, {"signal": signal(3.5)}, CONTROL)
    assert record["applied"] is False
    assert record["status"] == heterogeneous.DETECTOR_UNAVAILABLE
    assert record["reason"]
