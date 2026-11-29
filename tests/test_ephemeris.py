import pytest

from ltd import ephemeris, worker


@pytest.mark.parametrize(("other_period", "other_epoch", "centers", "expected"), (
    (2, 1504.01, [1500, 1502, 1504], "agreement"),
    (2, 1500.10, [1500, 1502, 1504], "phase_mismatch"),
    (2.02, 1500, [1500, 1502, 1506], "phase_mismatch"),
    (2.02, 1500, [1500, 1502, 1702], "cycle_count_mismatch"),
    (4, 1500, [1500, 1504, 1508], "period_mismatch"),
    (2, 1500, [1500, 1502], "insufficient_coverage"),
))
def test_covered_window_agreement(other_period, other_epoch, centers, expected):
    signal = {"period_days": 2, "epoch_btjd": 1500, "duration_days": 0.1}
    reference = {"signal": signal, "classification": "transit_like_signal", "cohort": "exploration",
                 "observations": [{"sha256": "fixture"}],
                 "diagnostics": {"covered_transit_centers_btjd": centers}}
    # A broad submitted duration cannot enlarge the verifier's match window.
    claim = {**signal, "period_days": other_period, "epoch_btjd": other_epoch, "duration_days": 0.49}
    checked = ephemeris.compare_periodic(claim, reference)
    assert checked["phase_limit_minutes"] == 72
    assert checked["status"] == expected
    if expected == "cycle_count_mismatch":
        assert checked["matched_windows"] == 3
    diagnostic = {}
    result = worker.compare({**reference, "signal": claim}, reference, periodic_check=diagnostic)
    assert diagnostic == checked
    if expected == "agreement":
        assert result == ("published", "follow_up_required")
    else:
        assert result == ("rejected", "ephemeris_not_reproduced")
