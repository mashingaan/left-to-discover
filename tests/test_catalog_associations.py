import pytest

from ltd.science import catalog_associations, classify


@pytest.mark.parametrize(("period", "epoch", "expected"), [
    (2.0, 2458300.02, True),
    (4.0, 2458300.02, True),
    (2.0, 2458300.50, False),
    (2.02, 2458300.00, False),
    (2.0, None, False),
])
def test_only_phase_compatible_catalog_hits_determine_disposition(period, epoch, expected):
    source = {name: {"rows": []} for name in ("confirmed", "toi", "eb", "exofop")}
    source["toi"]["rows"] = [{"toi": "Fixture.01", "pl_orbper": period, "pl_tranmid": epoch,
                              "pl_trandurh": 2.4, "tfopwg_disp": "FP"}]
    signal = {"period_days": 2.0, "epoch_btjd": 1300.0, "duration_days": 0.1, "snr": 20.0}
    matches, hints = catalog_associations(signal, source, 27.0)
    assert (len(matches), len(hints)) == (int(expected), int(not expected))
    diagnostics = {"events": 12, "secondary_at_phase_half": None, "odd_even_sigma": None,
                   "harmonic_delta_log_likelihood": None}
    assert classify(signal, diagnostics, matches) == ("catalogued_false_positive" if expected else "transit_like_signal")
