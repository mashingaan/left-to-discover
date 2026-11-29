"""Coverage-aware, non-periodic box scan of calibrated TESS photometry."""

from dataclasses import dataclass

import numpy as np


VARIANT = "single-transit"
DURATIONS = np.array([0.04, 0.065, 0.095, 0.135, 0.185, 0.24, 0.32])
MIN_SCORE = 8.0
COVERAGE = 0.75
BLOCK_DAYS = 0.5
SEED = 19352


@dataclass(frozen=True)
class TrialGrid:
    duration: float
    center: np.ndarray
    edges: np.ndarray
    weights: np.ndarray
    depth_error: np.ndarray


def trial_grid(time, error, visits):
    prefix = np.r_[0.0, np.cumsum(1 / error ** 2)]
    grids = []
    for visit in visits:
        if len(visit) < 12:
            continue
        t = time[visit]
        cadence = np.median(np.diff(t))
        for duration in DURATIONS:
            offsets = duration * np.array([-1.5, -0.5, 0.5, 1.5])
            edges = np.searchsorted(t, t[:, None] + offsets)
            counts = np.diff(edges, axis=1)
            covered = np.all(counts >= max(3, int(np.ceil(COVERAGE * duration / cadence))), axis=1)
            if not covered.any():
                continue
            edges = edges[covered] + visit[0]
            weights = np.diff(prefix[edges], axis=1)
            sigma = np.sqrt(0.25 / weights[:, 0] + 1 / weights[:, 1] + 0.25 / weights[:, 2])
            grids.append(TrialGrid(float(duration), visit[covered], edges, weights, sigma))
    return grids


def score_grid(flux, error, grids):
    prefix = np.r_[0.0, np.cumsum((flux - 1) / error ** 2)]
    for grid in grids:
        left, inside, right = (np.diff(prefix[grid.edges], axis=1) / grid.weights).T
        depth = (left + right) / 2 - inside
        signed = depth / grid.depth_error
        inflation = max(1.0, 1.4826 * float(np.median(np.abs(signed - np.median(signed)))))
        yield grid, depth, signed / inflation, inflation


def null_maxima(time, flux, error, grids, visits, signal, observed, draws):
    if not draws:
        return None
    rng = np.random.default_rng(SEED)
    blocks = np.empty(len(time), dtype=int)
    offset = 0
    for visit in visits:
        ids = ((time[visit] - time[visit[0]]) / BLOCK_DAYS).astype(int)
        blocks[visit] = ids + offset
        offset += int(ids[-1]) + 1
    centered = flux - 1
    event = np.abs(time - signal["epoch_btjd"]) < signal["duration_days"] / 2
    centered[event] += signal["depth"]
    maxima = []
    for _ in range(draws):
        flipped = 1 + centered * rng.choice([-1, 1], size=offset)[blocks]
        maxima.append(max(float(np.max(scores)) for _, _, scores, _ in score_grid(flipped, error, grids)))
    return {"method": "Half-day residual block sign flips after removing the selected box",
            "block_days": BLOCK_DAYS, "draws": draws, "seed": SEED, "max_score": maxima,
            "empirical_p": (1 + sum(value >= observed for value in maxima)) / (draws + 1)}


def injection_recovery(time, flux, error, grids, signal):
    duration, depth = 0.135, 0.0015
    available = [grid.center[np.abs(time[grid.center] - signal["epoch_btjd"]) > 1]
                 for grid in grids if grid.duration == duration]
    if not available or not any(len(indices) for indices in available):
        return {"status": "insufficient_coverage"}
    centers = np.concatenate(available)
    epoch = float(time[centers[len(centers) // 2]])
    injected = flux.copy()
    injected[np.abs(time - signal["epoch_btjd"]) < signal["duration_days"] / 2] += signal["depth"]
    injected[np.abs(time - epoch) < duration / 2] -= depth
    strongest = max((float(scores[k]), float(time[grid.center[k]]))
                    for grid, _, scores, _ in score_grid(injected, error, grids)
                    for k in (int(np.argmax(scores)),))
    score, peak_epoch = strongest
    return {"stage": "post_detrending", "injected_epoch_btjd": epoch, "injected_duration_days": duration,
            "injected_depth": depth, "peak_epoch_btjd": peak_epoch, "peak_score": score,
            "recovered": score >= MIN_SCORE and abs(peak_epoch - epoch) <= duration / 2}


def search(time, flux, error, sectors, draws):
    boundaries = np.flatnonzero((np.diff(time) > 0.12) | (np.diff(sectors) != 0)) + 1
    visits = np.split(np.arange(len(time)), boundaries)
    grids = trial_grid(time, error, visits)
    if not grids:
        raise ValueError("No single-transit windows have sufficient in-event and baseline coverage")
    per_epoch = np.full(len(time), -np.inf)
    highest = -np.inf
    peak = None
    rows = list(score_grid(flux, error, grids))
    for grid, depth, scores, inflation in rows:
        score_index = int(np.argmax(scores))
        per_epoch[grid.center] = np.maximum(per_epoch[grid.center], scores)
        if scores[score_index] > highest:
            highest = float(scores[score_index])
            peak = (grid, score_index, depth, inflation)
    grid, index, depth, inflation = peak
    location = grid.center[index]
    epoch = float(time[location])
    signal = {"period_days": None, "epoch_btjd": epoch, "duration_days": grid.duration,
              "depth": max(0.0, float(depth[index])), "depth_white_error": float(grid.depth_error[index]),
              "depth_scatter_error": float(grid.depth_error[index] * inflation), "snr": max(0.0, highest)}
    significant = signal["snr"] >= MIN_SCORE
    competitors = [
        float(np.max(scores[mask]))
        for other, depths, scores, _ in rows
        if (mask := ((np.abs(time[other.center] - epoch) > 2 * max(grid.duration, other.duration)) &
                     (depths >= 0.6 * signal["depth"]))).any()
    ]
    alternate = max(0.0, *competitors) if competitors else 0.0
    test = null_maxima(time, flux, error, grids, visits, signal, highest, draws) if significant else None
    covered = np.flatnonzero(np.isfinite(per_epoch))
    # Preserve maxima while bounding the size of the public score CSV.
    if len(covered) > 60000:
        chunks = np.array_split(covered, 60000)
        covered = np.array([part[np.argmax(per_epoch[part])] for part in chunks])
    spectrum = np.column_stack((time[covered], per_epoch[covered]))
    stats = {"events": int(significant), "sector": int(sectors[location]),
             "in_event_cadences": int(grid.edges[index, 2] - grid.edges[index, 1]),
             "tested_windows": sum(len(item.center) for item in grids),
             "eligible_epochs": int(np.isfinite(per_epoch).sum()), "scatter_inflation": inflation,
             "competing_dip_score": alternate, "isolated": alternate < max(MIN_SCORE, 0.6 * highest),
             "injection_recovery": injection_recovery(time, flux, error, grids, signal),
             "null": test, "centroid": "not_run", "difference_image": "not_run",
             "astrophysical_false_positive_probability": "not_estimated"}
    return signal, stats, spectrum
