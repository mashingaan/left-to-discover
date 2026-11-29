import pytest

from ltd import tess_scale


@pytest.fixture(scope="module")
def scale():
    return tess_scale.load()


def test_every_metric_is_sourced_and_classified(scale):
    assert 3 <= len(scale["metrics"]) <= 6
    for metric in scale["metrics"]:
        assert metric["source_ids"], metric["id"]
        assert metric["status"] in tess_scale.STATUSES
        assert "{" not in metric["note"], metric["id"]


def test_toi_dispositions_account_for_the_total(scale):
    inputs = scale["inputs"]
    accounted = sum(inputs[key] for key in tess_scale.DISPOSITIONS) + inputs["toi_unclassified"]
    assert accounted == inputs["toi_total"]
    assert inputs["toi_candidates"] + inputs["toi_confirmed"] < inputs["toi_total"]


def test_comparison_is_a_share_of_one_catalog(scale):
    comparison = scale["comparison"]
    rows = comparison["rows"]
    assert tuple(row["id"] for row in rows) == tess_scale.COMPARISON_IDS
    assert rows[0]["value"] == scale["inputs"]["ctl_stars"]
    assert rows[0]["pct"] == pytest.approx(100.0)
    for row in rows:
        assert 0 <= row["pct"] <= 100
        assert row["pct_label"].endswith("%")
        assert row["status"] in tess_scale.STATUSES


def test_still_left_is_the_catalog_minus_investigated_hosts(scale):
    inputs = scale["inputs"]
    still_left = next(row for row in scale["comparison"]["rows"] if row["id"] == "still_left")
    assert still_left["value"] == inputs["ctl_stars"] - inputs["toi_hosts"]
    assert still_left["status"] == "estimate"
    assert still_left["value"] < inputs["ctl_stars"]


def test_ratio_callout_is_derived_not_published(scale):
    callout = scale["callout"]
    assert callout["status_label"] == "Estimate"
    assert callout["value"].startswith("1 in ")
    assert "not a completeness estimate" in callout["note"]


def test_hook_lines_resolve_placeholders(scale):
    for line in scale["hook"]["lines"]:
        assert "{" not in line["value"]
        assert "{" not in line["text"]
    assert "{" not in scale["hook"]["closing"]


def test_section_renders_all_four_stages(scale):
    from jinja2 import Environment, FileSystemLoader, select_autoescape

    env = Environment(
        loader=FileSystemLoader(tess_scale.DATA_PATH.parents[1] / "templates"),
        autoescape=select_autoescape(["html"]),
    )
    html = env.get_template("_tess_scale.html").render(scale=scale)
    for row in scale["comparison"]["rows"]:
        assert f"scale-row-fill-{row['id'].replace('_', '-')}" in html
    assert "{" not in html
    assert html.count('class="scale-metric"') == len(scale["metrics"])
    assert "scale-tag-estimate" in html
