"""The independent detector must be independent, and must say when it fails."""

import ast
from pathlib import Path

import numpy as np

from ltd.detectors import folded

CADENCE = 120 / 86400


def phase(time, period, epoch):
    return (time - epoch + period / 2) % period - period / 2


def curve(period=None, duration=0.09, depth_ppm=0.0, noise_ppm=1000.0, sectors=2, seed=5):
    rng = np.random.default_rng(seed)
    times = [np.arange(k * 29.0, k * 29.0 + 27.0, CADENCE) for k in range(sectors)]
    t = np.concatenate(times)
    epoch = float(t[0] + 1.234)
    y = 1 + rng.normal(0, noise_ppm * 1e-6, t.size)
    if period and depth_ppm:
        y = y - depth_ppm * 1e-6 * (np.abs(phase(t, period, epoch)) < duration / 2)
    raw = np.column_stack((t, y, np.full(t.size, noise_ppm * 1e-6), np.zeros(t.size, dtype=int)))
    return raw, epoch


def test_the_detector_does_not_import_the_reference_engine():
    """Independence is a checked property, not a claim in a docstring."""
    root = Path(folded.__file__).parent
    imported = set()
    for path in root.glob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                imported.add(node.module)
            elif isinstance(node, ast.Import):
                imported.update(alias.name for alias in node.names)
    assert not any(name == "science" or name.endswith(".science") for name in imported)
    assert not any(name.startswith("ltd") for name in imported)


def test_a_synthetic_transit_is_recovered():
    raw, epoch = curve(period=3.5, duration=0.09, depth_ppm=1000.0)
    result = folded.detect(raw)
    assert result["status"] == "ok"
    signal = result["signal"]
    assert abs(signal["period_days"] / 3.5 - 1) <= 0.015
    assert signal["depth"] > 0
    assert signal["depth_error"] > 0
    assert result["coverage"]["covered_events"] >= folded.MIN_COVERED_EVENTS
    assert result["statistic"]["gaussian_equivalent"] > 8


def test_a_short_period_transit_is_recovered():
    raw, epoch = curve(period=0.8, duration=0.145, depth_ppm=1000.0)
    result = folded.detect(raw)
    assert result["status"] == "ok"
    assert abs(result["signal"]["period_days"] / 0.8 - 1) <= 0.015


def test_noise_does_not_produce_a_positive_depth():
    """The statistic alone can peak on noise; a dip still has to be a dip."""
    raw, epoch = curve()
    result = folded.detect(raw)
    assert result["status"] == "ok"
    assert result["signal"]["depth"] < 0 or result["statistic"]["gaussian_equivalent"] < 8


def test_too_few_cadences_is_an_explicit_failure():
    raw, _ = curve()
    result = folded.detect(raw[:100])
    assert result["status"] == "insufficient_cadence"
    assert result["signal"] is None


def test_a_short_baseline_is_an_explicit_failure():
    raw, _ = curve()
    short = raw[raw[:, 0] < raw[0, 0] + 0.7]
    result = folded.detect(short)
    assert result["status"] in ("insufficient_cadence", "insufficient_baseline")
    assert result["signal"] is None


def test_flagged_cadences_are_rejected_before_detection():
    raw, _ = curve()
    flagged = raw.copy()
    flagged[::2, 3] = 1
    usable = folded.quality_mask(flagged)
    assert usable.sum() == len(flagged) // 2


def test_the_grid_reports_its_realized_resolution():
    raw, _ = curve()
    prepared, failure = folded.prepare(raw)
    assert failure is None
    periods, grid, failure = folded.period_grid(prepared["time"])
    assert failure is None
    assert grid["count"] == len(periods)
    assert grid["step_per_day"] >= grid["ideal_step_per_day"]
    assert periods.min() >= folded.PERIOD_MIN_DAYS - 1e-9
    assert periods.max() <= folded.PERIOD_MAX_DAYS + 1e-9


def test_detrending_leaves_a_flat_curve_flat():
    rng = np.random.default_rng(3)
    time = np.arange(0, 20, CADENCE)
    flux = 1 + 0.002 * np.sin(time / 3) + rng.normal(0, 1e-3, time.size)
    error = np.full(time.size, 1e-3)
    raw = np.column_stack((time, flux, error, np.zeros(time.size, dtype=int)))
    prepared, failure = folded.prepare(raw)
    assert failure is None
    assert abs(np.median(prepared["flux"]) - 1) < 5e-3
