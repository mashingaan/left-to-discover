"""A second implementation as a verification stage, not a second opinion by vote.

The worker used to "recompute independently" by running the reference engine with
a different detrending window. That is computational reproducibility (L1): it
proves the bytes came from the code they claim, and it reproduces any error in
that code exactly. This module adds the next level (L2): a detector written from
the same physical question by a different route, so that an indexing error, an
off-by-one in a phase fold, a grid that misses a region, or a statistic that peaks
on the wrong thing shows up as a disagreement instead of being confirmed.

What a disagreement means, and what it does not:

- It is **not** a rejection. Two detectors can disagree because one is wrong,
  because both are right about different features, or because the signal is
  ambiguous by nature (a harmonic, a grazing transit, a blend).
- It is **not** evidence for the signal. Agreement between two implementations
  that share the same photons and the same physical hypothesis is weak evidence
  when both inherit the same noise. `docs/verification-terms.md` says so.
- It **is** a research question. Each status below names the specific question a
  follow-up analysis would have to answer, and `research_task` turns the
  informative ones into an assignment.

The tolerances are deliberately the same as the ephemeris gate so that a reader
does not have to hold two definitions of "the same period" in mind.
"""

import numpy as np

from . import archive, science
from .detectors import folded

LEVEL = "L2_implementation"
DETECTOR = folded.DETECTOR_VERSION
PERIOD_TOLERANCE = 0.015
# A period ratio near one of these is a harmonic ambiguity rather than a
# different signal. A half-period is the common case: two dips per cycle fit a
# real transit almost as well.
HARMONIC_RATIOS = (0.5, 1 / 3, 2.0, 3.0)
HARMONIC_TOLERANCE = 0.02
DEPTH_SIGMA = 3.0

AGREEMENT = "agrees"
HARMONIC = "harmonic_ambiguous"
PERIOD_DIFFERS = "period_differs"
DEPTH_DIFFERS = "depth_differs"
ONLY_REFERENCE = "only_reference"
ONLY_INDEPENDENT = "only_independent"
DETECTOR_UNAVAILABLE = "detector_unavailable"
NOT_APPLICABLE = "not_applicable"

# Statuses that pose a question worth an assignment. `agrees` does not, and
# `detector_unavailable` is an operational fault rather than a scientific one.
RESEARCHABLE = (PERIOD_DIFFERS, HARMONIC, DEPTH_DIFFERS, ONLY_REFERENCE, ONLY_INDEPENDENT)

INTERPRETATION = {
    AGREEMENT: ("A separately written detector recovered the same period and a "
                "compatible depth. The signal is not an artifact of one code path. "
                "This is not evidence that its cause is astrophysical."),
    HARMONIC: ("The two detectors locked onto different harmonics of the same "
               "signal, so the orbital period is ambiguous between them. Neither "
               "period can be quoted as measured until the ambiguity is resolved."),
    PERIOD_DIFFERS: ("The two detectors selected different periods. At least one "
                     "is reporting a peak that the other does not reproduce, so the "
                     "reference period is not established by this submission."),
    DEPTH_DIFFERS: ("Both detectors found the same period but measured materially "
                    "different depths. The difference is in the filter or the "
                    "estimator, not in the orbit, and it propagates to any radius "
                    "estimate."),
    ONLY_REFERENCE: ("The reference engine found a signal that the independent "
                     "detector did not. This is ambiguous by design: it can be a "
                     "reference artifact, or a real signal below the independent "
                     "detector's sensitivity."),
    ONLY_INDEPENDENT: ("The independent detector found a signal the reference "
                       "engine did not. Worth investigating, and not a detection "
                       "until it is reproduced."),
    DETECTOR_UNAVAILABLE: ("The independent detector could not complete, so no "
                           "implementation-level check was performed. Only "
                           "computational reproducibility applies to this result."),
    NOT_APPLICABLE: ("This search does not produce a periodic ephemeris, so the "
                     "periodic independent detector does not apply."),
}


def _raw_for(task, cache):
    """Read the assigned photometry into one cadence array.

    Archive loading is shared infrastructure: reading the same pinned bytes is
    what makes the comparison meaningful. The detectors themselves share no
    scientific code.
    """
    assignment = task["assignment"]
    tic = assignment["tic"]
    pieces = []
    for observation in assignment["observations"]:
        payload = archive.product_bytes(observation, tic, cache)
        checksum = archive.digest(payload)
        if "sha256" in observation and observation["sha256"] != checksum:
            raise ValueError(f"Archive SHA-256 mismatch for {observation['uri']}")
        raw, _ = science.read_product(payload, tic, observation["sector"], observation["pipeline"])
        pieces.append(raw)
    merged = np.concatenate(pieces)
    return merged[np.argsort(merged[:, 0])]


def detect(task, cache, window_days=0.75):
    """Run the independent detector on the task's pinned photometry.

    A failure here is recorded, never raised: the verification stage is an
    addition to the verdict, and a stage that cannot run must reduce the claimed
    verification level rather than fail the submission. The reference engine has
    already read the same photometry successfully at this point, so a failure is
    a defect in this path or in the archive record, and both are worth seeing.
    """
    try:
        raw = _raw_for(task, cache)
    except (KeyError, ValueError, OSError, IndexError) as error:
        return {"detector": DETECTOR, "status": "archive_unavailable", "signal": None,
                "reason": f"{type(error).__name__}: {str(error)[:180]}"}
    try:
        return folded.detect(raw, window_days=window_days)
    except (ValueError, IndexError, np.linalg.LinAlgError) as error:
        return {"detector": DETECTOR, "status": "detector_failed", "signal": None,
                "reason": f"{type(error).__name__}: {str(error)[:180]}"}


def _depth_agreement(reference, independent):
    """Combined significance of a depth difference between the two estimates."""
    depth = reference.get("depth")
    other = independent.get("depth")
    if depth is None or other is None:
        return None, None
    errors = [reference.get("depth_error"), independent.get("depth_error")]
    if all(value is not None and value > 0 for value in errors):
        combined = float(np.hypot(*errors))
        sigma = abs(float(depth) - float(other)) / combined if combined > 0 else None
    else:
        # Without a covariance on one side, compare the fractional difference and
        # report it without a significance claim.
        sigma = None
    ratio = float(other) / float(depth) if depth else None
    return sigma, ratio


def _phase_offset_minutes(reference, independent):
    period = reference.get("period_days")
    if not period:
        return None
    difference = float(independent.get("epoch_btjd", 0)) - float(reference.get("epoch_btjd", 0))
    # Wrapped to the nearest cycle, then expressed in minutes.
    cycles = round(difference / period)
    return round(abs(difference - cycles * period) * 1440, 3)


def compare(reference, independent):
    """Classify the relation between the two detectors' results.

    `reference` is the engine's signal block; `independent` is the detector's
    signal block or None. The comparison is deliberately conservative: it names
    the question and leaves the answer to a follow-up analysis.
    """
    if independent is None:
        # The detector ran and recovered nothing. That is a disagreement, not an
        # operational failure; `verify` handles the failure case separately.
        return {"status": ONLY_REFERENCE, "reason": "the independent detector recovered no signal",
                "reference_period_days": reference.get("period_days"),
                "independent_period_days": None, "period_ratio": None}
    period = reference.get("period_days")
    other = independent.get("period_days")
    record = {"reference_period_days": period, "independent_period_days": other,
              "period_ratio": (float(other) / float(period)) if period and other else None}
    if period is None:
        return {**record, "status": NOT_APPLICABLE,
                "reason": "the reference signal has no measured period"}
    if other is None:
        return {**record, "status": ONLY_REFERENCE}

    ratio = float(other) / float(period)
    sigma, depth_ratio = _depth_agreement(reference, independent)
    record.update(depth_sigma=sigma, depth_ratio=depth_ratio,
                  phase_offset_minutes=_phase_offset_minutes(reference, independent))

    # Same period: the only remaining comparison is the depth.
    if abs(ratio - 1) <= PERIOD_TOLERANCE:
        if sigma is not None and sigma > DEPTH_SIGMA:
            return {**record, "status": DEPTH_DIFFERS, "harmonic": 1.0}
        return {**record, "status": AGREEMENT, "harmonic": 1.0}
    # A different period that is a known ratio of the first is an ambiguity.
    harmonic = min(HARMONIC_RATIOS, key=lambda value: abs(ratio / value - 1))
    if abs(ratio / harmonic - 1) <= HARMONIC_TOLERANCE:
        return {**record, "status": HARMONIC, "harmonic": harmonic}
    return {**record, "status": PERIOD_DIFFERS}


def verify(task, reference, cache, *, enabled=True, window_days=0.75):
    """The whole L2 stage: run the detector, compare, and explain the outcome."""
    if task.get("variant") not in ("periodic", "residual"):
        return {"level": LEVEL, "detector": DETECTOR, "status": NOT_APPLICABLE,
                "applied": False, "interpretation": INTERPRETATION[NOT_APPLICABLE]}
    if not enabled:
        return {"level": "L1_recomputation", "detector": None, "status": "disabled",
                "applied": False,
                "interpretation": ("The independent implementation stage was disabled "
                                   "by the operator, so only computational "
                                   "reproducibility applies to this result.")}
    output = detect(task, cache, window_days=window_days)
    if output.get("status") != "ok" or not output.get("signal"):
        return {"level": LEVEL, "detector": DETECTOR,
                "status": DETECTOR_UNAVAILABLE, "applied": False,
                "detector_status": output.get("status"),
                "reason": output.get("reason"),
                "interpretation": INTERPRETATION[DETECTOR_UNAVAILABLE]}
    comparison = compare(reference["signal"], output["signal"])
    status = comparison["status"]
    return {"level": LEVEL, "detector": DETECTOR, "applied": True,
            "status": status, "comparison": comparison,
            "independent_signal": output["signal"],
            "independent_statistic": output.get("statistic"),
            "independent_coverage": output.get("coverage"),
            "independent_grid": output.get("grid"),
            "window_days": window_days,
            "interpretation": INTERPRETATION.get(status, ""),
            "resolves": "not_planet_validation"}


def research_task(reference_report, record):
    """A structured follow-up question for an informative disagreement.

    Returns None when the record poses no question. The task carries a testable
    hypothesis and the analysis that would test it, so an assignment is not a
    request to "look again" but a specific check with a defined answer.
    """
    status = (record or {}).get("status")
    if status not in RESEARCHABLE:
        return None
    comparison = record.get("comparison") or {}
    questions = {
        PERIOD_DIFFERS: {
            "hypothesis": ("The reference peak is not the signal the independent "
                           "detector recovers; one of the two periods is a grid or "
                           "harmonic artifact."),
            "analysis": ["run both detectors on a denser period grid around each "
                         "candidate period",
                         "compare the folded chi-square at both periods on the same "
                         "photometry",
                         "report which period, if either, predicts a dip at an "
                         "independent epoch"],
        },
        HARMONIC: {
            "hypothesis": (f"The true period is {comparison.get('reference_period_days')} d "
                           f"and {comparison.get('independent_period_days')} d is its "
                           f"harmonic, or the reverse."),
            "analysis": ["compare odd and even transit depths at the longer period",
                         "check whether every second predicted transit is absent",
                         "report the duration ratio, which differs between a true "
                         "period and its harmonic"],
        },
        DEPTH_DIFFERS: {
            "hypothesis": ("The two depths differ because the detrending filters or "
                           "the estimators differ, not because the orbit does."),
            "analysis": ["re-measure the depth on photometry detrended with a window "
                         "longer than the orbit",
                         "report the depth under both filters with uncertainties",
                         "state whether the radius estimate is affected"],
        },
        ONLY_REFERENCE: {
            "hypothesis": ("Either the reference peak is an artifact of its own "
                           "pipeline, or the signal is below the independent "
                           "detector's sensitivity."),
            "analysis": ["inject a transit of the reported depth and duration into "
                         "the same photometry and measure independent recovery",
                         "report whether the independent detector's grid covers the "
                         "reported period at adequate resolution"],
        },
        ONLY_INDEPENDENT: {
            "hypothesis": ("The independent detector recovers a signal the reference "
                           "grid or statistic misses."),
            "analysis": ["re-run the reference engine with a denser grid around the "
                         "independent period",
                         "report the reference statistic at that period",
                         "check the independent peak against the catalogues"],
        },
    }
    question = questions[status]
    return {"kind": "detector_disagreement", "status": status,
            "reference_report": reference_report,
            "comparison": comparison,
            "hypothesis": question["hypothesis"],
            "analysis": question["analysis"],
            "not_a_conclusion": ("A disagreement is a research question. It is not a "
                                 "rejection of the reference result and not evidence "
                                 "for the independent one.")}


def summarise(record):
    """A short public form: the level reached and what it establishes."""
    if not record:
        return {"level": None, "status": None}
    return {"level": record.get("level"), "detector": record.get("detector"),
            "status": record.get("status"), "applied": record.get("applied"),
            "establishes": ("implementation independence" if record.get("status") == AGREEMENT
                            else "computational reproducibility only"),
            "does_not_establish": "astrophysical validation"}


# ---------------------------------------------------------------------------
# Adjudication: run the test the disagreement implies
# ---------------------------------------------------------------------------

def _folded_measurement(time, flux, error, period, duration):
    """Box depth, its signal-to-noise, and odd/even consistency at one period.

    This is the primitive every adjudication below needs: at a candidate period,
    is there a dip, how significant is it, and does every transit show it? The
    last question is what separates a true period from its half.
    """
    phase = ((time - time.min()) / period) % 1.0
    half = (duration / period) / 2
    inside = np.abs(((phase + 0.5) % 1.0) - 0.5) < half
    if inside.sum() < 6:
        return {"period_days": float(period), "status": "insufficient_coverage"}
    outside = np.abs(((phase + 0.5) % 1.0) - 0.5) < 0.25
    outside &= ~inside
    if outside.sum() < 20:
        return {"period_days": float(period), "status": "insufficient_baseline"}
    weights = 1 / error ** 2
    reference = float(np.sum(weights[outside] * flux[outside]) / np.sum(weights[outside]))
    core = float(np.sum(weights[inside] * flux[inside]) / np.sum(weights[inside]))
    error_depth = float(np.sqrt(1 / np.sum(weights[inside]) + 1 / np.sum(weights[outside])))
    depth = reference - core
    cycles = np.rint((time - time.min()) / period).astype(int)
    odd, even = [], []
    for parity, bucket in ((0, even), (1, odd)):
        selected = inside & (cycles % 2 == parity)
        if selected.sum() >= 3:
            mean = float(np.sum(weights[selected] * flux[selected]) / np.sum(weights[selected]))
            bucket.append(reference - mean)
    parity_sigma = None
    if len(odd) == 1 and len(even) == 1:
        spread = float(np.sqrt(2 * error_depth ** 2))
        parity_sigma = abs(odd[0] - even[0]) / spread if spread > 0 else None
    return {"period_days": float(period), "status": "measured",
            "depth": depth, "depth_error": error_depth,
            "snr": float(depth / error_depth) if error_depth > 0 else None,
            "in_transit_cadences": int(inside.sum()),
            "covered_events": int(np.unique(cycles[inside]).size),
            "odd_even_sigma": parity_sigma}

def adjudicate(task, reference, record, cache, window_days=0.75):
    """Run the test a disagreement implies and record what it establishes.

    The point of a disagreement is not to be resolved by preference. Each case
    below is a measurement with a defined answer, so the record carries evidence
    rather than a verdict about which detector is "better".
    """
    status = (record or {}).get("status")
    comparison = (record or {}).get("comparison") or {}
    period = comparison.get("reference_period_days")
    other = comparison.get("independent_period_days")
    if status not in RESEARCHABLE or period is None:
        return None
    try:
        raw = _raw_for(task, cache)
    except (KeyError, ValueError, OSError, IndexError) as error:
        return {"status": "not_executed", "reason": f"{type(error).__name__}: {str(error)[:180]}"}
    usable = folded.quality_mask(raw)
    if usable.sum() < folded.MIN_CADENCES:
        return {"status": "not_executed", "reason": "insufficient usable cadences"}
    time, flux, error = raw[usable, :3].T
    order = np.argsort(time)
    time, flux, error = time[order], flux[order], error[order]
    level = float(np.median(flux))
    if not np.isfinite(level) or level <= 0:
        return {"status": "not_executed", "reason": "invalid flux level"}
    flux, error = flux / level, error / level
    duration = reference["signal"].get("duration_days") or 0.09

    candidates = [value for value in (period, other) if value]
    measured = [_folded_measurement(time, flux, error, value, duration) for value in candidates]
    measured = [item for item in measured if item["status"] == "measured"]
    result = {"status": "executed", "method": "box depth and odd/even consistency at each candidate period",
              "candidates": measured, "duration_days": duration}
    if len(measured) < 2:
        result["conclusion"] = "insufficient_measurement"
        return result

    # A half-period hypothesis predicts that every second transit at the longer
    # period is absent, so odd and even depths differ strongly there.
    longer = max(measured, key=lambda item: item["period_days"])
    shorter = min(measured, key=lambda item: item["period_days"])
    parity = longer.get("odd_even_sigma")
    if status == HARMONIC and parity is not None:
        result["half_period_test"] = {
            "longer_period_days": longer["period_days"],
            "odd_even_sigma": parity,
            "reading": ("every second transit is missing, so the shorter period is "
                        "supported" if parity > 3.0 else
                        "transits appear at every cycle, so the longer period is "
                        "supported")}
        result["conclusion"] = ("shorter_period" if parity > 3.0 else "longer_period")
    else:
        best = max(measured, key=lambda item: item["snr"] or -np.inf)
        result["conclusion"] = f"strongest_at_{best['period_days']:.5f}_days"
    result["not_a_conclusion"] = ("A depth measurement at a candidate period "
                                  "establishes which period the photometry supports. "
                                  "It does not establish the cause of the dip.")
    return result

