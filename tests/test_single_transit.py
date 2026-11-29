import numpy as np

from ltd.single_transit import search
from ltd.worker import compare, single_event_agrees


def test_single_event_does_not_use_a_gap_or_invent_a_period():
    time = np.arange(0, 8, 0.005)
    time = time[(time < 2.8) | (time > 3.3)]
    sector = np.ones_like(time)
    error = np.full_like(time, 0.001)
    flux = 1 + 0.0007 * np.sin(time * 55)
    flux[np.abs(time - 5) <= 0.085] -= 0.012
    flux[(time > 3.3) & (time < 3.34)] -= 0.02

    signal, diagnostics, surface = search(time, flux, error, sector, draws=3)
    assert abs(signal["epoch_btjd"] - 5) < 0.04
    assert signal["period_days"] is None
    assert diagnostics["isolated"]
    assert len(diagnostics["null"]["max_score"]) == 3
    assert np.all(np.isfinite(surface))
    assert not np.any(np.abs(surface[:, 0] - 3.32) < 0.015)


def test_independent_review_matches_absolute_event_epoch():
    event = {"period_days": None, "epoch_btjd": 1711.96, "duration_days": 0.18}
    replayed = {**event, "epoch_btjd": 1711.98}
    displaced = {**event, "epoch_btjd": 1721.96}
    assert single_event_agrees(event, replayed)
    assert not single_event_agrees(event, displaced)
    reference = {"signal": replayed, "observations": [{"sha256": "x"}],
                 "classification": "transit_like_signal", "cohort": "exploration"}
    assert compare({**reference, "signal": event}, reference) == ("published", "follow_up_required")
    assert compare({**reference, "signal": displaced}, reference) == ("rejected", "event_not_reproduced")
