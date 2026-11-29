"""TESS search-space data for the public infographic.

``ltd/data/tess-scale.json`` is the single source of truth. This module
validates that file and derives the values that depend on more than one
published figure, so templates never do arithmetic on the numbers.
"""

from __future__ import annotations

import json
from datetime import date
from hashlib import sha256
from pathlib import Path

DATA_PATH = Path(__file__).parent / "data" / "tess-scale.json"
STYLE_PATH = Path(__file__).parent / "static" / "tess-scale.css"
STATUSES = frozenset({"confirmed", "estimate", "projection", "unavailable"})
COMPARISON_IDS = ("searchable", "observed", "investigated", "still_left")
DISPOSITIONS = ("toi_confirmed", "toi_candidates", "toi_false_positives",
                "toi_known_planets", "toi_ambiguous", "toi_false_alarms")


def _positive_int(inputs: dict, key: str) -> int:
    value = inputs.get(key)
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise ValueError(f"TESS scale input {key!r} must be a non-negative integer")
    return value


def _resolve_value(item: dict, inputs: dict, derived: dict) -> int:
    key = item.get("value_key")
    if key in inputs:
        return _positive_int(inputs, key)
    if key in derived:
        return derived[key]
    raise ValueError(f"Unknown value_key {key!r} in {item.get('id')!r}")


def _format_text(text: str, inputs: dict, derived: dict) -> str:
    """Fill the small set of display placeholders used in the data file."""
    ratio = derived["toi_host_ratio"]
    values = {
        "ctl_stars_m": f"{inputs['ctl_stars'] / 1_000_000:.1f}",
        "toi_hosts": f"{inputs['toi_hosts']:,}",
        "toi_total": f"{inputs['toi_total']:,}",
        "toi_candidates": f"{inputs['toi_candidates']:,}",
        "confirmed_planets": f"{inputs['confirmed_planets']:,}",
        "observed_stars_m": f"{inputs['observed_stars'] / 1_000_000:.1f}",
        "toi_host_ratio": f"1 in {round(ratio / 100) * 100:,}",
        "uninvestigated_share": f"{(1 - inputs['toi_hosts'] / inputs['ctl_stars']) * 100:.1f}%",
    }
    try:
        return text.format(**values)
    except KeyError as error:
        raise ValueError(f"Unknown placeholder {error.args[0]!r} in TESS scale text") from error


def asset_version() -> str:
    """Short digest of the section stylesheet for cache-busted links.

    Static files are served with a multi-hour ``max-age`` and no revalidation, so a
    stylesheet fix would otherwise stay invisible behind the CDN cache.
    """
    return sha256(STYLE_PATH.read_bytes()).hexdigest()[:10]


def load(path: Path | str = DATA_PATH) -> dict:
    """Load, validate and derive the TESS search-space dataset."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if data.get("schema") != 1:
        raise ValueError("Unsupported TESS scale schema")
    inputs = data.get("inputs")
    if not isinstance(inputs, dict):
        raise ValueError("TESS scale data is missing inputs")

    for key in ("sectors_begun", "tic_point_sources", "ctl_stars",
                "observed_stars", "toi_total", "toi_hosts", "toi_candidates",
                "confirmed_planets", "toi_unclassified", *DISPOSITIONS):
        _positive_int(inputs, key)

    if inputs["ctl_stars"] <= inputs["toi_hosts"]:
        raise ValueError("The Candidate Target List must be larger than the TOI host count")
    if inputs["toi_total"] < inputs["toi_hosts"]:
        raise ValueError("The TOI count cannot be smaller than the TOI host count")
    if inputs["toi_total"] < inputs["toi_candidates"]:
        raise ValueError("The TOI count cannot be smaller than the candidate count")
    if inputs["observed_stars"] <= inputs["toi_hosts"]:
        raise ValueError("The observed sample must be larger than the TOI host count")
    if inputs["toi_total"] != sum(inputs[key] for key in DISPOSITIONS) + inputs["toi_unclassified"]:
        raise ValueError("TOI dispositions do not add up to the TOI total")

    derived = {
        "remaining_ctl": inputs["ctl_stars"] - inputs["toi_hosts"],
        "toi_host_ratio": inputs["ctl_stars"] / inputs["toi_hosts"],
    }

    statuses = data.get("statuses")
    if not isinstance(statuses, dict) or not STATUSES.issubset(statuses):
        raise ValueError("TESS scale statuses are incomplete")
    sources = {}
    for source in data.get("sources", []):
        if source.get("id") in sources:
            raise ValueError(f"Duplicate TESS scale source id {source.get('id')!r}")
        sources[source.get("id")] = source
    if not sources:
        raise ValueError("TESS scale data has no sources")

    def check_sources(item: dict) -> None:
        for source_id in item.get("source_ids", []):
            if source_id not in sources:
                raise ValueError(f"Unknown source id {source_id!r} in {item.get('id')!r}")

    metrics = data.get("metrics")
    if not isinstance(metrics, list) or not 3 <= len(metrics) <= 6:
        raise ValueError("TESS scale metrics must contain between three and six entries")
    for metric in metrics:
        metric["value"] = _resolve_value(metric, inputs, derived)
        if metric.get("status") not in STATUSES:
            raise ValueError(f"Unknown status in metric {metric.get('id')!r}")
        metric["status_label"] = statuses[metric["status"]]["label"]
        metric["note"] = _format_text(metric["note"], inputs, derived)
        check_sources(metric)

    comparison = data.get("comparison")
    if not isinstance(comparison, dict):
        raise ValueError("TESS scale data is missing the comparison")
    max_key = comparison.get("max_value_key")
    if max_key not in inputs:
        raise ValueError("TESS scale comparison needs a max_value_key that names an input")
    maximum = inputs[max_key]
    rows = comparison.get("rows")
    if not isinstance(rows, list) or tuple(row.get("id") for row in rows) != COMPARISON_IDS:
        raise ValueError("TESS scale comparison must contain searchable, observed, investigated and still_left")
    for row in rows:
        row["value"] = _resolve_value(row, inputs, derived)
        if row["value"] > maximum:
            raise ValueError(f"Comparison value {row['value']} for {row['id']!r} exceeds the catalog size")
        if row.get("status") not in STATUSES:
            raise ValueError(f"Unknown status in comparison row {row.get('id')!r}")
        row["status_label"] = statuses[row["status"]]["label"]
        row["note"] = _format_text(row["note"], inputs, derived)
        share = row["value"] / maximum * 100
        row["pct"] = round(share, 2)
        row["pct_label"] = f"{share:.1f}%" if share >= 1 else f"{share:.2f}%"
        # Bars are drawn as SVG geometry so no inline style is needed; the production
        # Content-Security-Policy blocks style attributes. Sub-pixel shares are drawn at a
        # hairline so the bar stays visible, while the label keeps the exact percentage.
        row["bar_width"] = f"{max(share, 0.25):.2f}"
        row["aria"] = f"{row['label']}: {row['display']}, {row['pct_label']} of the catalog, {row['status_label'].lower()}. {row['note']}"
        check_sources(row)

    # The axis draws its five labels from four equal columns plus an end-pinned last
    # label, so a different tick set would misplace them. Keep the contract explicit.
    ticks = comparison.get("ticks", [])
    if len(ticks) != 5 or ticks != [0, 25, 50, 75, 100]:
        raise ValueError("TESS scale comparison ticks must be 0, 25, 50, 75, 100")
    comparison["ticks"] = [{"pct": tick, "label": f"{tick}%"} for tick in ticks]

    callout = data.get("callout")
    if not isinstance(callout, dict):
        raise ValueError("TESS scale data is missing the callout")
    ratio = derived["toi_host_ratio"]
    callout["value"] = f"1 in {round(ratio / 100) * 100:,}"
    callout["note"] = _format_text(callout["note"], inputs, derived)
    callout["status_label"] = statuses["estimate"]["label"]
    check_sources(callout)

    hook = data.get("hook")
    if not isinstance(hook, dict) or not isinstance(hook.get("lines"), list):
        raise ValueError("TESS scale data is missing the hook")
    for line in hook["lines"]:
        if line.get("status") not in STATUSES:
            raise ValueError("Unknown status in a hook line")
        line["value"] = _format_text(line["value"], inputs, derived)
        line["text"] = _format_text(line["text"], inputs, derived)
        line["status_label"] = statuses[line["status"]]["label"]
        check_sources(line)
    hook["closing"] = _format_text(hook["closing"], inputs, derived)

    data["updated_label"] = date.fromisoformat(data["updated"]).strftime("%d %B %Y")
    data["asset_version"] = asset_version()
    return data
