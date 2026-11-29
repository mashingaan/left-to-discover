from copy import deepcopy

from ltd import timing, worker


def test_linear_ephemeris_and_timing_disposition():
    seed = {"period_days": 9.5, "epoch_btjd": 2312.0, "duration_days": 0.1, "window_days": 0.2,
            "planet": "Timing test fixture", "source": "Synthetic ephemeris for unit test"}

    def report(residuals):
        events = [{"orbit": orbit, "sector": 65, "status": "measured", "shift_days": shift,
                   "center_btjd": seed["epoch_btjd"] + orbit * seed["period_days"] + shift,
                   "error_days": 0.002, "depth": 0.01, "duration_days": 0.1, "score": 15}
                  for orbit, shift in enumerate(residuals)]
        signal, result, rows = timing.summarize(events, seed)
        assert len(rows) == (len(events) if len(events) >= 3 else 0)
        return {"program": timing.VARIANT, "classification": result["status"], "cohort": "exploration",
                "observations": [{"sha256": "fixture"}], "diagnostics": {"timing": result}, "signal": signal}

    quiet = report([0, 0.001, -0.002, 0, 0.003, 0])
    assert quiet["classification"] == "timing_consistent"
    assert report([0, 0, 0])["classification"] == "timing_insufficient"
    variable = report([-0.025, 0.015, 0.02, 0.025, 0.01, -0.03])
    assert variable["classification"] == "timing_variation"
    timing.validate_events(variable)
    assert worker.compare(variable, variable) == ("published", "timing_variation")
    changed = deepcopy(variable)
    for row in changed["diagnostics"]["timing"]["events"][:2]:
        row["center_btjd"] += 0.01
    assert worker.compare(changed, variable) == ("rejected", "timing_not_reproduced")
