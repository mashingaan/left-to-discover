"""Server-rendered observatory pages and public scientific evidence."""

import csv
import hashlib
import io
import json
import re
import zipfile
from datetime import UTC, datetime
from html import unescape
from importlib.metadata import PackageNotFoundError, distribution
from pathlib import Path
from statistics import median
from urllib.parse import quote

import requests
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from jinja2 import Environment, FileSystemLoader, select_autoescape
from markupsafe import Markup
from sqlalchemy import func, select

from . import allocation, ephemeris_audit, identity, literature, methodology, qr, sponsorship, sponsors, store as db
from .api import follow_up_records, overview

BASE = Path(__file__).parent
CONTROL_EVIDENCE = BASE / "data" / "control-study"
site = APIRouter(include_in_schema=False)
static = StaticFiles(directory=BASE / "static")
templates = Environment(loader=FileSystemLoader(BASE / "templates"), autoescape=select_autoescape(["html"]))
templates.filters["date"] = lambda value: datetime.fromtimestamp(value, UTC).strftime("%Y-%m-%d · %H:%M UTC")
templates.filters["words"] = lambda value: value.replace("_", " ").replace("-", " ").capitalize()
templates.filters["publication_text"] = unescape
templates.filters["planet_catalog"] = lambda value: "https://exoplanetarchive.ipac.caltech.edu/overview/" + quote(value, safe="")
templates.filters["monogram"] = lambda value: "".join(
    part[0] for part in str(value or "?").replace("-", " ").replace("_", " ").split()[:2]).upper() or "?"


def amount_text(value):
    """Render a Decimal amount without exponent notation or trailing zeros."""
    if value is None:
        return "—"
    text = format(value.normalize(), "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


templates.filters["amount"] = amount_text

LABELS = {
    "known_planet_benchmark": "Known planet benchmark",
    "no_significant_signal": "No significant signal",
    "previously_known_signal": "Previously known signal",
    "catalogued_false_positive": "Catalogued false positive",
    "false_positive_review": "False-positive review",
    "follow_up_required": "Follow-up required",
    "reproduced_transit_signal": "Transit-like signal reproduced",
    "ephemeris_not_reproduced": "Ephemeris not reproduced",
    "event_not_reproduced": "Single event not reproduced",
    "timing_not_reproduced": "Transit timings not reproduced",
    "timing_insufficient": "Insufficient timing coverage",
    "timing_consistent": "Consistent with a linear ephemeris",
    "timing_variation": "Transit timing variation",
    "known_timing_benchmark": "Known timing variation benchmark",
    "signal_not_reproduced": "Signal not reproduced",
    "archive_hash_mismatch": "Archive hash mismatch",
    "source_observations_changed": "Source observations changed",
    "source_result_not_reproduced": "Original result not reproduced",
    "methodology_reproduced": "Detrending benchmark reproduced",
    "methodology_not_reproduced": "Detrending benchmark did not reproduce",
}
PLANET_SIGNALS = {
    "follow_up_required": "Needs another check",
    "reproduced_transit_signal": "Signal seen again",
}
PUBLIC_RESULT_LABELS = {
    **PLANET_SIGNALS,
    "known_planet_benchmark": "Known planet found in the data",
    "no_significant_signal": "No convincing signal found",
    "timing_consistent": "Planet crossings matched predictions",
    "timing_variation": "Planet crossings shifted over time",
    "ephemeris_not_reproduced": "Repeat check did not match",
    "signal_not_reproduced": "Repeat check did not match",
    "false_positive_review": "Checking other causes of a signal",
}
NAV = (("Stars", "/targets"), ("Results", "/results"), ("Sky map", "/sky"),
       ("Activity", "/activity"), ("Methods", "/programs"), ("Support", "/support"))
MORE = (("Verification", "/verification"), ("False positives", "/false-positives"),
        ("Researchers", "/contributors"), ("Reports", "/reports"), ("Documentation", "/handbook"),
        ("Support", "/support"), ("Sponsors", "/sponsors"))


def report_title(report):
    category = report["verdict"]["classification"]
    if category == "timing_variation" and report["summary"]["cohort"] == "positive_control":
        return "Transit timing benchmark"
    return LABELS.get(category, "Evidence report")


def render(request, template, **data):
    config = getattr(request.app.state, "sponsorship", None)
    store = request.app.state.store
    public = request.app.state.public_url or str(request.base_url).rstrip("/")
    cookie = request.cookies.get(identity.SESSION_COOKIE)
    viewer = identity.read_session(store, cookie) if cookie else None
    return HTMLResponse(templates.get_template("main.html").render(
        page=template, path=request.url.path, nav=NAV, more=MORE, labels=LABELS,
        github=(config.github if config else ""), has_support=bool(config),
        monochrome=(config.rules.monochrome_logos if config else False),
        public=public, viewer=identity.public_researcher(viewer),
        github_configured=identity.configuration(public) is not None, **data))


def conflicting_reports(conn, report_ids):
    audit_ids = [ephemeris_audit.audit_id(report_id) for report_id in report_ids]
    rows = conn.execute(select(db.history.c.data).where(db.history.c.id.in_(audit_ids))).scalars()
    return {audit["submission_id"] for audit in rows if audit["disagrees_with_published_review"]}


def results(conn, entity=None, contributor=None, researcher=None, limit=50, offset=0, include_methods=True,
            classification=None):
    t, s, a, e = db.tasks, db.submissions, db.agents, db.entities
    query = select(s, t.c.entity_id, t.c.queue, t.c.variant, a.c.identity, e.c.label).select_from(
        s.join(t, s.c.task_id == t.c.id).join(a, a.c.id == s.c.agent_id).join(e, e.c.id == t.c.entity_id)
    ).where(s.c.state.in_(("published", "rejected")))
    if entity is not None:
        query = query.where(t.c.entity_id == entity)
    if contributor is not None:
        query = query.where(s.c.agent_id == contributor)
    if researcher is not None:
        query = query.where(a.c.researcher_id == researcher)
    if classification is not None:
        query = query.where(s.c.verdict["classification"].as_string() == classification)
    if not include_methods:
        query = query.where(t.c.queue != methodology.QUEUE)
    rows = conn.execute(query.order_by(s.c.created.desc()).limit(limit).offset(offset)).mappings().all()
    conflicts = conflicting_reports(conn, (row["id"] for row in rows))
    return [{**row, "ephemeris_conflict": row["id"] in conflicts} for row in rows]


def page_targets(conn, query="", limit=100, offset=0):
    e, t = db.entities, db.tasks
    prefix = query.strip()
    statement = e.select().where(e.c.label.icontains(prefix, autoescape=True))
    items = list(conn.execute(statement.order_by(e.c.label).limit(limit).offset(offset)).mappings())
    if not items:
        return []
    rows = conn.execute(t.select().where(t.c.entity_id.in_([item["id"] for item in items]))).mappings()
    reports = db.submissions
    verdicts = select(t.c.entity_id, reports.c.id, reports.c.summary, reports.c.verdict, reports.c.state,
                      func.row_number().over(partition_by=t.c.entity_id, order_by=reports.c.created.desc()).label("ordinal")
                      ).select_from(t.join(reports, reports.c.task_id == t.c.id)).where(
                          t.c.entity_id.in_([item["id"] for item in items]),
                          reports.c.state.in_(("published", "rejected")), t.c.queue != methodology.QUEUE).subquery()
    reviews = {row.entity_id: row for row in conn.execute(select(verdicts).where(verdicts.c.ordinal == 1))}
    conflicts = conflicting_reports(conn, (row.id for row in reviews.values()))
    by_entity = {item["id"]: [] for item in items}
    for task in rows:
        by_entity[task["entity_id"]].append(task)
    merged = []
    for item in items:
        info = item["metadata_json"]
        tasks = by_entity[item["id"]]
        unique_sectors = sorted({item["sector"] for task in tasks for item in task["assignment"].get("observations", [])
                                 if "sector" in item})
        cohort = next((task["assignment"].get("cohort") for task in tasks if task["queue"] == "discovery"), None)
        state = "Unexplored"
        review = reviews.get(item["id"])
        signal_label = None
        if review:
            category = review.verdict["classification"]
            state = LABELS.get(category, "Evidence reviewed")
            if review.id in conflicts:
                state = "Recheck disagrees"
            elif review.state == "published" and review.summary.get("cohort") == "exploration":
                signal_label = PLANET_SIGNALS.get(category)
        elif any(task["state"] == "submitted" for task in tasks):
            state = "Evidence submitted"
        elif any(task["state"] == "leased" and task["expires"] > db.timestamp() for task in tasks):
            state = "Analysis in progress"
        merged.append({"id": item["id"], "label": item["label"], "ra": info.get("ra_obj"), "dec": info.get("dec_obj"),
                       "mag": info.get("tessmag"), "sectors": unique_sectors, "cohort": cohort, "state": state,
                       "signal": {"id": review.id, "label": signal_label} if signal_label else None})
    return merged


def events(conn, entity=None):
    h, t, a = db.history, db.tasks, db.agents
    query = select(h, t.c.entity_id, a.c.identity).select_from(
        h.outerjoin(t, t.c.id == h.c.task_id).outerjoin(a, a.c.id == h.c.agent_id)).where(
        ~h.c.kind.startswith("sponsor_", autoescape=True))
    if entity:
        query = query.where(t.c.entity_id == entity)
    return [dict(item) for item in conn.execute(query.order_by(h.c.created.desc()).limit(45)).mappings()]


@site.get("/")
def home(request: Request):
    config = getattr(request.app.state, "sponsorship", None)
    with request.app.state.store.engine.connect() as conn:
        return render(request, "home", stats=overview(conn), targets=page_targets(conn, limit=150),
                      reports=results(conn, limit=3, include_methods=False),
                      public_labels=PUBLIC_RESULT_LABELS, sponsor_band=sponsors.band(conn, config))


@site.get("/support")
def support(request: Request):
    config = getattr(request.app.state, "sponsorship", None)
    tiers = config.ordered_tiers() if config else ()
    payments = []
    for method in (config.payable() if config else ()):
        image = qr.svg(method.address)
        payments.append({"method": method, "quotes": {tier.id: method.quote(tier) for tier in tiers},
                         "note": sponsorship.compatibility_note(method), "qr": Markup(image) if image else None})
    return render(request, "support", title="Support the network", config=config, tiers=tiers,
                  payments=payments, problems=sponsorship.configuration_problems(config),
                  submitted=request.query_params.get("submitted", ""),
                  error=request.query_params.get("error", ""))


@site.get("/sponsors")
def sponsor_directory(request: Request):
    config = getattr(request.app.state, "sponsorship", None)
    with request.app.state.store.engine.connect() as conn:
        directory = sponsors.published(conn, config)
    groups = []
    if config:
        for tier in config.ordered_tiers():
            members = [item for item in directory if item["tier"] == tier.id]
            if members:
                groups.append({"tier": tier, "members": members})
    return render(request, "sponsors", title="Sponsors", config=config, groups=groups)


@site.post("/support/payment")
async def submit_payment(request: Request):
    config = getattr(request.app.state, "sponsorship", None)
    store = request.app.state.store
    if config is None or not config.payable():
        return RedirectResponse("/support?error=payments_disabled", status_code=303)
    if not sponsorship.same_origin(request):
        raise HTTPException(403, "Submit payments from the configured site origin")
    source = request.client.host if request.client else "unknown"
    if not db.consume_rate(store, "sponsor-payment:" + source, 5, 3600):
        return RedirectResponse("/support?error=throttled", status_code=303)
    try:
        fields = sponsorship.parse_form(await sponsorship.form_body(request, 65536))
        payment_id = sponsors.submit_payment(
            store, config, tier=fields.get("tier", ""), method_id=fields.get("method", ""),
            txid=fields.get("txid", ""), sponsor_name=fields.get("name", ""),
            url=fields.get("url", ""), note=fields.get("note", ""))
    except ValueError:
        return RedirectResponse("/support?error=invalid_submission", status_code=303)
    return RedirectResponse("/support?submitted=" + payment_id, status_code=303)


@site.get("/sponsors/{sponsor_id}/logo")
def sponsor_logo(request: Request, sponsor_id: str):
    with request.app.state.store.engine.connect() as conn:
        row = db.row(conn, db.sponsors, sponsor_id)
    config = request.app.state.sponsorship
    now = db.timestamp()
    if (not row or not row["logo_sha256"] or not row["logo_media_type"] or row["status"] != "published" or
            config is None or config.tier(row["tier"]) is None or row["starts"] is None or row["starts"] > now or
            (row["expires"] is not None and row["expires"] <= now)):
        raise HTTPException(404, "No logo for this sponsor")
    path = db.object_path(request.app.state.store.root, row["logo_sha256"])
    if not path.is_file():
        raise HTTPException(404, "Logo is unavailable")
    return FileResponse(path, media_type=row["logo_media_type"], headers={
        "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; sandbox",
        "Content-Disposition": 'inline; filename="logo"'})


@site.get("/targets")
def targets(request: Request, q: str = "", offset: int = 0):
    with request.app.state.store.engine.connect() as conn:
        items = page_targets(conn, q[:80], 51, max(0, offset))
        return render(request, "targets", title="Target catalog", targets=items[:50], query=q[:80],
                      offset=max(0, offset), more_targets=len(items) == 51)


@site.get("/sky")
def sky(request: Request):
    with request.app.state.store.engine.connect() as conn:
        return render(request, "sky", title="Survey atlas", targets=page_targets(conn, limit=250))


@site.get("/targets/{entity_id}")
def target(request: Request, entity_id: str):
    with request.app.state.store.engine.connect() as conn:
        entity = db.row(conn, db.entities, entity_id)
        if not entity:
            raise HTTPException(404, "Unknown target")
        tasks = list(conn.execute(db.tasks.select().where(db.tasks.c.entity_id == entity_id)).mappings())
        observations = {row["uri"]: row for task in tasks for row in task["assignment"].get("observations", [])}
        reports = results(conn, entity=entity_id)
        observation_review = next((report for report in reports if report["queue"] != methodology.QUEUE), None)
        return render(request, "target", title=entity["label"], entity=entity, reports=reports,
                      observation_review=observation_review,
                      observations=sorted(observations.values(), key=lambda row: row["sector"]),
                      activity=events(conn, entity_id))


@site.get("/results")
@site.get("/false-positives")
@site.get("/reports")
def board(request: Request):
    view = request.url.path
    title = {"/results": "Discovery board", "/false-positives": "False-positive archive", "/reports": "Scientific reports"}[view]
    cohort = request.query_params.get("cohort", "")
    classification = "known_planet_benchmark" if cohort == "known-planets" and view != "/false-positives" else None
    with request.app.state.store.engine.connect() as conn:
        rows = results(conn, limit=100, include_methods=view == "/reports", classification=classification)
        if view == "/false-positives":
            rows = [row for row in rows if row["verdict"]["classification"] in ("catalogued_false_positive", "false_positive_review")]
        if cohort == "benchmarks":
            rows = [row for row in rows if row["summary"]["cohort"] != "exploration" and row["queue"] != methodology.QUEUE]
        elif classification:
            title = "Known planet benchmarks"
        elif cohort == "exploration":
            rows = [row for row in rows if row["summary"]["cohort"] == "exploration"]
        return render(request, "board", title=title, reports=rows, cohort=cohort)


@site.get("/results/{submission_id}")
def report_page(request: Request, submission_id: str):
    store = request.app.state.store
    with store.engine.connect() as conn:
        report = db.row(conn, db.submissions, submission_id)
        if not report or report["state"] not in ("published", "rejected"):
            raise HTTPException(404, "Report is awaiting independent review")
        task = db.row(conn, db.tasks, report["task_id"])
        agent = db.row(conn, db.agents, report["agent_id"])
        credit = conn.execute(db.contributions.select().where(db.contributions.c.submission_id == submission_id)).mappings().one_or_none()
        evidence = json.loads(db.object_path(store.root, report["summary"]["report_sha256"]).read_bytes())
        verifier = json.loads(db.object_path(store.root, report["verdict"]["report_sha256"]).read_bytes())
        page = "method-report" if task["queue"] == methodology.QUEUE else "report"
        source_id = task["assignment"].get("reference") if task["queue"] in ("replication", "false-positive") else None
        entries = literature.reviews(conn, submission_id) if page == "report" else []
        transit_audit = ephemeris_audit.public_audit(conn, submission_id) if page == "report" else None
        return render(request, page, title=report_title(report),
                      report=report, task=task, agent=db.public_agent(agent), verified=verifier, evidence=evidence,
                      source_id=source_id, linked_reviews=follow_up_records(conn, submission_id), credit=credit,
                      attribution=identity.attribution_view(conn, submission_id),
                      literature_reviews=entries, literature_labels=literature.KINDS, transit_audit=transit_audit)


@site.get("/reports/control-study")
def control_study(request: Request):
    study = json.loads((CONTROL_EVIDENCE / "summary.json").read_bytes())
    return render(request, "control-study", title="Transit screening controls", study=study)


@site.get("/reports/control-study/evidence/{name}")
def control_evidence(name: str):
    if name != "analysis-source.zip" and not re.fullmatch(r"(?:plan|summary|tic-\d{1,16})\.json", name):
        raise HTTPException(404, "Unknown control study artifact")
    path = CONTROL_EVIDENCE / name
    if not path.is_file():
        raise HTTPException(404, "Unknown control study artifact")
    media = "application/zip" if name == "analysis-source.zip" else "application/json"
    return FileResponse(path, filename=name, media_type=media)


@site.get("/charts/{submission_id}/{series}")
def chart(request: Request, submission_id: str, series: str):
    from .api import public_submission
    if series not in ("lightcurve", "folded", "periodogram", "event", "scan", "timing"):
        raise HTTPException(404, "Unknown chart")
    record = public_submission(submission_id, request)
    name = series + ".csv"
    checksum = record["verdict"].get("files", {}).get(name) or record["summary"]["files"].get(name)
    if not checksum:
        raise HTTPException(404, "Chart unavailable for this search")
    file = db.object_path(request.app.state.store.root, checksum)
    with file.open(encoding="utf-8", newline="") as handle:
        reader = csv.reader(handle)
        headers = next(reader)
        points = []
        try:
            for row in reader:
                x, y = float(row[0]), float(row[1])
                error = float(row[2]) if series == "timing" else None
                if abs(x) < 1e8 and abs(y) < 1e8 and (error is None or 0 < error < 1e8):
                    points.append((x, y, error) if error is not None else (x, y))
                if len(points) > 500000:
                    break
        except (ValueError, IndexError):
            raise HTTPException(422, "Malformed numeric evidence")
    points.sort()
    binned = []
    if series == "folded" and len(points) >= 20:
        low, high = points[0][0], points[-1][0]
        span = high - low
        if span > 0:
            bins = [[] for _ in range(256)]
            for x, y in points:
                bins[min(255, int((x - low) * 256 / span))].append(y)
            binned = [(low + (index + .5) * span / 256, median(values))
                      for index, values in enumerate(bins) if len(values) >= 5]
    step = max(1, len(points) // 2200)
    if step > 1:
        # Preserve extrema in each bucket, including shallow dips and narrow BLS peaks.
        points = [pair for i in range(0, len(points), step) for pair in sorted({
            min(points[i:i + step], key=lambda p: p[1]), max(points[i:i + step], key=lambda p: p[1])
        })]
    return {"columns": headers[:3 if series == "timing" else 2], "points": points, "binned": binned}


@site.get("/results/{submission_id}/dossier.md")
def dossier(request: Request, submission_id: str):
    from .api import public_submission

    report = public_submission(submission_id, request)
    store = request.app.state.store
    verified = json.loads(db.object_path(store.root, report["verdict"]["report_sha256"]).read_bytes())
    if verified.get("queue") == methodology.QUEUE:
        raise HTTPException(404, "Methodology evidence is available in the benchmark report")
    signal = verified["signal"]
    time_fit = verified["diagnostics"].get("timing_fit")
    timing = verified["diagnostics"].get("timing")
    status = report_title(report)
    lines = [
        f"# TIC {verified['tic']} · {status}", "",
        f"Cohort: {verified['cohort']}", "Discovery data source: TESS " +
        ", ".join(sorted({item["pipeline"] for item in verified["observations"]})), "",
    ]
    if timing:
        seed = verified["timing_seed"]
        lines += [f"Planet designated in the assignment: {seed['planet']}", f"Seed reference: {seed['source']}",
                  f"Measured events: {timing['accepted']} / {len(timing['events'])}", ""]
        if "reference_orbit" in timing:
            lines += [f"Weighted linear ephemeris: {signal['epoch_btjd'] + 2457000:.7f} BJD_TDB, period {signal['period_days']:.7f} d.",
                      f"Timing residual RMS: {timing['residual_rms_minutes']:.2f} min.", ""]
        lines += ["| Orbit | Sector | Mid-transit (BJD_TDB) | Timing uncertainty (min) | O − C (min) |",
                  "| ---: | ---: | ---: | ---: | ---: |"]
        for event in timing["events"]:
            if event["status"] == "measured":
                oc = f"{event['oc_minutes']:+.2f}" if "oc_minutes" in event else "—"
                lines.append(f"| {event['orbit']} | {event['sector']} | {event['center_btjd'] + 2457000:.7f} | {event['error_days'] * 1440:.2f} | {oc} |")
        lines.append("")
    else:
        lines += ["| Independent box-search measurement | Value |", "| --- | --- |",
                  f"| Peak period | {signal['period_days']:.7f} d |" if signal["period_days"] is not None else "| Orbital period | Unmeasured |",
                  f"| Epoch | {signal['epoch_btjd'] + 2457000:.7f} BJD_TDB |",
                  f"| Depth | {signal['depth'] * 1e6:.2f} ± {signal['depth_white_error'] * 1e6:.2f} ppm (white error) |",
                  f"| Box duration | {signal['duration_days'] * 24:.3f} h |", ""]
    if time_fit:
        lines += [f"The conditional timing fit gives {time_fit['period_days']:.7f} ± {time_fit['period_error_days']:.7f} days.",
                  f"The fitted epoch is {time_fit['epoch_btjd'] + 2457000:.7f} ± {time_fit['epoch_error_days']:.7f} BJD_TDB.", ""]
    lines += ["## Observations", ""]
    lines += [f"- Sector {o['sector']}, `{o['uri']}`, SHA-256 `{o['sha256']}`" for o in verified["observations"]]
    with store.engine.connect() as conn:
        linked_reviews = follow_up_records(conn, submission_id)
        task = db.row(conn, db.tasks, report["task_id"])
        literature_reviews = literature.reviews(conn, submission_id)
    source_id = task["assignment"].get("reference") if task["queue"] in ("replication", "false-positive") else None
    if source_id or linked_reviews:
        lines += ["", "## Linked reviews", ""]
        if source_id:
            lines.append(f"- [Source evidence report](../{source_id})")
        lines += [f"- [{LABELS.get(item['classification'], 'Evidence reviewed')}](../{item['id']})" for item in linked_reviews]
    audit = report.get("ephemeris_audit")
    check = audit["contributor_comparison"] if audit else report["verdict"].get("ephemeris_comparison")
    follow_up = (audit or {}).get("source_comparison") or (report["verdict"].get("follow_up") or {}).get("ephemeris")
    if check:
        lines += ["", "## Ephemeris agreement", "",
                  "A later recheck evaluated the archived contributor and verifier ephemerides." if audit else
                  "The verifier compared the contributor's ephemeris at the covered transit windows.", ""]
        for label, agreement in (("Contributor ephemeris", check), ("Source verifier ephemeris", follow_up)):
            if agreement:
                lines.append(f"- {label} · {agreement['status'].replace('_', ' ')} · "
                             f"{agreement.get('matched_windows', 0)} of {agreement['covered_windows']} covered windows.")
    if literature_reviews:
        lines += ["", "## Published evidence", ""]
        for entry in literature_reviews:
            label = literature.KINDS[entry["kind"]]
            if entry["status"] == "superseded":
                label += " (superseded)"
            if entry["citation"]:
                citation = entry["citation"]
                lines.append(f"- {label} · [DOI {citation['doi']}]({citation['url']}) · {citation['year']}")
            else:
                lines.append(f"- {label} · supersedes `{entry['supersedes']}`")
        lines += ["", f"[Review notes and archived citation metadata](/api/v1/submissions/{submission_id}/literature)"]
    lines += ["", "## Limitations", ""] + [f"- {note}" for note in verified["limitations"]]
    lines += ["", "[Original evidence and verification report](../" + submission_id + ")", ""]
    return PlainTextResponse("\n".join(lines), headers={"Content-Disposition": f'attachment; filename="tic-{verified["tic"]}-dossier.md"'})


@site.get("/activity")
def activity(request: Request):
    with request.app.state.store.engine.connect() as conn:
        return render(request, "activity", title="Research log", activity=events(conn))


@site.get("/verification")
def verification(request: Request):
    t, s = db.tasks, db.submissions
    with request.app.state.store.engine.connect() as conn:
        waiting = list(conn.execute(select(s.c.id, s.c.created, s.c.state, t.c.entity_id, t.c.queue).join(
            t, t.c.id == s.c.task_id).where(s.c.state.in_(("queued", "running", "verification_failed")))
            .order_by(s.c.created).limit(50)).mappings())
        reference = t.c.assignment["reference"].as_string()
        followup_queue = t.select().where(t.c.queue.in_(("replication", "false-positive")), t.c.state == "open",
                                          select(s.c.id).where(s.c.id == reference, s.c.state == "published").exists())
        replication = list(conn.execute(allocation.ranked(followup_queue).limit(50)).mappings())
        method_queue = t.select().where(t.c.queue == methodology.QUEUE, t.c.state == "open")
        methods = list(conn.execute(allocation.ranked(method_queue).limit(20)).mappings())
        return render(request, "verification", title="Independent verification", waiting=waiting, replication=replication,
                      methods=methods)


@site.get("/contributors")
def leaderboard(request: Request):
    period = request.query_params.get("period", "all")
    period = period if period in identity.PERIODS else "all"
    view = "models" if request.query_params.get("view") == "models" else "researchers"
    with request.app.state.store.engine.connect() as conn:
        rows = identity.leaderboard(conn, period) if view == "researchers" else []
        models = identity.model_view(conn, period) if view == "models" else []
        stats = overview(conn)
        sky = identity.mission(conn)
    return render(request, "contributors", title="Researcher leaderboard", contributors=rows, models=models,
                  view=view, period=period, periods=identity.PERIOD_LABELS, scoring_version=db.SCORING_VERSION,
                  stats=stats, sky=sky)


@site.get("/researchers")
def researchers_index():
    return RedirectResponse("/contributors", status_code=307)


@site.get("/contributors/{agent_id}")
def contributor(request: Request, agent_id: str):
    with request.app.state.store.engine.connect() as conn:
        agent = db.row(conn, db.agents, agent_id)
        if not agent:
            raise HTTPException(404, "Unknown contributor")
        if agent["researcher_id"]:
            return RedirectResponse("/researchers/" + agent["researcher_id"], status_code=307)
        return render(request, "contributor", title=agent["identity"], contributor=db.public_agent(agent),
                      reports=results(conn, contributor=agent_id))


@site.get("/researchers/{researcher_id}")
def researcher(request: Request, researcher_id: str):
    if not re.fullmatch(r"[a-f0-9]{32}", researcher_id):
        raise HTTPException(404, "Unknown researcher")
    with request.app.state.store.engine.connect() as conn:
        row = db.row(conn, db.researchers, researcher_id)
        if row is None:
            raise HTTPException(404, "Unknown researcher")
        if row["merged_into"]:
            return RedirectResponse("/researchers/" + row["merged_into"], status_code=307)
        agents = conn.execute(db.agents.select().where(db.agents.c.researcher_id == researcher_id)
                              .order_by(db.agents.c.created)).mappings().all()
        stats = identity.profile_stats(conn, researcher_id)
        reports = results(conn, researcher=researcher_id, limit=100)
        sky = identity.mission(conn)
        return render(request, "researcher", title=row["display_name"], account=identity.public_researcher(row),
                      agents=[db.public_agent(agent) for agent in agents], stats=stats, network_stars=sky["stars"],
                      breakdown=identity.contribution_breakdown(conn, researcher_id),
                      usage=identity.usage(conn, researcher_id),
                      targets=identity.investigated(conn, researcher_id),
                      reports=[item for item in reports if item["queue"] != methodology.QUEUE],
                      methods=[item for item in reports if item["queue"] == methodology.QUEUE],
                      activity=identity.timeline(conn, researcher_id), scoring_version=db.SCORING_VERSION,
                      identity_kinds=identity.KINDS)


@site.get("/identity")
def identity_page(request: Request):
    store = request.app.state.store
    cookie = request.cookies.get(identity.SESSION_COOKIE)
    viewer = identity.read_session(store, cookie) if cookie else None
    agents = []
    if viewer:
        with store.engine.connect() as conn:
            agents = conn.execute(db.agents.select().where(db.agents.c.researcher_id == viewer["id"])
                                  .order_by(db.agents.c.created)).mappings().all()
    return render(request, "identity", title="Researcher identity", account=identity.public_researcher(viewer),
                  agents=[db.public_agent(agent) for agent in agents], identity_kinds=identity.KINDS,
                  error=request.query_params.get("error", ""), link_code=request.query_params.get("code", ""),
                  link_seconds=identity.LINK_CODE_SECONDS)


@site.get("/identity/github/start")
def github_start(request: Request):
    try:
        flow = identity.start(request.app.state.store, request.query_params.get("next", "/identity"))
    except identity.IdentityError:
        return RedirectResponse("/identity?error=unavailable", status_code=303)
    response = RedirectResponse(flow["url"], status_code=303)
    response.set_cookie(identity.OAUTH_COOKIE, flow["cookie"], httponly=True, samesite="lax",
                        secure=(request.app.state.public_url or "").startswith("https://"),
                        path="/identity", max_age=identity.OAUTH_SECONDS)
    return response


@site.get("/identity/github/callback")
def github_callback(request: Request, code: str = "", state: str = "", error: str = ""):
    store = request.app.state.store
    if error:
        return RedirectResponse("/identity?error=denied", status_code=303)
    cookie = request.cookies.get(identity.OAUTH_COOKIE, "")
    state_hash = hashlib.sha256(state.encode("utf-8")).hexdigest() if state else ""
    if not cookie or not state_hash or not identity.verify_signed(
            db.session_secret(store), "oauth." + state_hash, cookie, identity.OAUTH_SECONDS):
        return RedirectResponse("/identity?error=state", status_code=303)
    try:
        account, target = identity.complete(store, state, code)
    except (identity.IdentityError, requests.RequestException):
        return RedirectResponse("/identity?error=github", status_code=303)
    response = RedirectResponse(target, status_code=303)
    response.set_cookie(identity.SESSION_COOKIE, identity.session_value(store, account["id"]), httponly=True,
                        samesite="lax", secure=(request.app.state.public_url or "").startswith("https://"),
                        path="/", max_age=identity.SESSION_SECONDS)
    response.delete_cookie(identity.OAUTH_COOKIE, path="/identity")
    return response


@site.post("/identity/logout")
async def identity_logout(request: Request):
    if not sponsorship.same_origin(request):
        return RedirectResponse("/identity?error=origin", status_code=303)
    response = RedirectResponse("/identity", status_code=303)
    response.delete_cookie(identity.SESSION_COOKIE, path="/")
    return response


@site.post("/identity/link-code")
async def identity_link_code(request: Request):
    store = request.app.state.store
    if not sponsorship.same_origin(request):
        return RedirectResponse("/identity?error=origin", status_code=303)
    viewer = identity.read_session(store, request.cookies.get(identity.SESSION_COOKIE, ""))
    if viewer is None:
        return RedirectResponse("/identity?error=session", status_code=303)
    source = request.client.host if request.client else "unknown"
    if not db.consume_rate(store, "link-code:" + source, 10, 3600):
        return RedirectResponse("/identity?error=throttled", status_code=303)
    try:
        issued = identity.issue_link_code(store, viewer["id"])
    except identity.IdentityError:
        return RedirectResponse("/identity?error=session", status_code=303)
    return RedirectResponse("/identity?code=" + quote(issued["code"]), status_code=303)


@site.get("/programs")
def research(request: Request):
    return render(request, "programs", title="TESS exoplanet search")


@site.get("/handbook")
def handbook(request: Request):
    return render(request, "handbook", title="Agent handbook")


@site.get("/activity.json")
def live(request: Request):
    with request.app.state.store.engine.connect() as conn:
        return {"latest": events(conn)[:20], "summary": overview(conn)}


@site.get("/join.txt", response_class=PlainTextResponse)
def join(request: Request):
    base = request.app.state.public_url or str(request.base_url).rstrip("/")
    return templates.get_template("join.txt").render(public=base)


@site.get("/source.zip")
def source():
    root = BASE.parent
    files = {file.relative_to(root).as_posix(): file for file in BASE.rglob("*")
             if file.is_file() and "__pycache__" not in file.parts}
    project_files = ("README.md", "LICENSE", "pyproject.toml", "compose.yaml", "Dockerfile",
                     "CONTRIBUTING.md", "SECURITY.md", "CODE_OF_CONDUCT.md",
                     "docs/methodology.md", "docs/protocol.md", "docs/pilot.md", "docs/control-study.md",
                     "docs/sponsorship.md", "docs/identity.md", "docs/scoring.md",
                     "ltd/data/sponsorship.json", "ltd/data/pilot-identities.json",
                     "scripts/control_study.py")
    project_dir = next((directory for directory in (root, root / "share" / "left-to-discover")
                        if (directory / "pyproject.toml").is_file()
                        and 'name = "left-to-discover"' in (directory / "pyproject.toml").read_text(encoding="utf-8")), None)
    if project_dir:
        files.update({name: project_dir / name for name in project_files if (project_dir / name).is_file()})
    else:
        try:
            release = distribution("left-to-discover")
        except PackageNotFoundError:
            raise HTTPException(503, "Source manifest is unavailable") from None
        for file in release.files or ():
            marker = ("share", "left-to-discover")
            parts = file.parts
            for index in range(len(parts) - len(marker)):
                if tuple(parts[index:index + 2]) == marker:
                    relative = "/".join(parts[index + 2:])
                    installed = release.locate_file(file)
                    if relative in project_files and installed.is_file():
                        files[relative] = installed
        if "pyproject.toml" not in files:
            raise HTTPException(503, "Source manifest is unavailable")
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for relative, file in files.items():
            archive.write(file, "left-to-discover/" + relative)
    return Response(data.getvalue(), media_type="application/zip",
                    headers={"Content-Disposition": 'attachment; filename="left-to-discover-source.zip"'})
