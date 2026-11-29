"""Compare periodic transit clocks across the verifier's covered windows."""

from .science import MIN_EVENTS

METHOD = "covered_transit_windows_v1"


def compare_periodic(other, reference):
    signal = reference["signal"]
    period, epoch = signal["period_days"], signal["epoch_btjd"]
    centers = reference["diagnostics"].get("covered_transit_centers_btjd", [])
    other_period = other["period_days"]
    if other_period is None:
        return {"method": METHOD, "status": "period_missing", "covered_windows": len(centers)}

    limit = min(signal["duration_days"] / 2, min(other_period, period) / 8)
    difference = abs(other_period - period)
    offsets, numbering = [], set()
    for center in centers:
        orbit = round((center - epoch) / period)
        other_orbit = round((center - other["epoch_btjd"]) / other_period)
        other_center = other["epoch_btjd"] + other_orbit * other_period
        offsets.append(abs(center - other_center))
        numbering.add(other_orbit - orbit)

    matched = sum(offset <= limit for offset in offsets)
    if difference / min(period, other_period) > 0.015:
        status = "period_mismatch"
    elif len(centers) < MIN_EVENTS:
        status = "insufficient_coverage"
    elif matched != len(centers):
        status = "phase_mismatch"
    elif len(numbering) != 1:
        status = "cycle_count_mismatch"
    else:
        status = "agreement"
    return {"method": METHOD, "status": status, "covered_windows": len(centers), "matched_windows": matched,
            "period_offset_minutes": round(difference * 1440, 3), "phase_limit_minutes": round(limit * 1440, 3),
            "max_phase_offset_minutes": round(max(offsets) * 1440, 3) if offsets else None}
