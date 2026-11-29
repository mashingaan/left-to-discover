"""Operator-reviewed links between published reports and external papers."""

import json
import re
from urllib.parse import quote

import requests

from . import science, store as db

KINDS = {
    "related_publication": "Related publication",
    "published_match": "Matches a published signal",
    "external_confirmation": "Externally confirmed planet",
    "withdrawal": "Review withdrawn",
}
CROSSREF = "https://api.crossref.org/works/"
MATCHED = {"published_match", "external_confirmation"}
EPHEMERIS_LIMITS = {
    "period_days": (0.01, 10_000),
    "period_uncertainty_days": (0, 1_000),
    "epoch_bjd_tdb": (2_400_000, 2_600_000),
    "epoch_uncertainty_days": (0, 100),
}


def canonical_doi(value):
    if not isinstance(value, str):
        raise ValueError("Supply a DOI identifier")
    doi = value.strip().lower().removeprefix("https://doi.org/")
    if len(doi) > 200 or not re.fullmatch(r"10\.[0-9]{4,9}/[a-z0-9._():+/\-\x3b]+", doi):
        raise ValueError("Supply a supported DOI identifier")
    if any(part in ("", ".", "..") for part in doi.split("/")):
        raise ValueError("Invalid DOI path")
    return doi


def doi_path(doi):
    return quote(doi, safe="/")


def citation_leads(values):
    if not isinstance(values, list) or len(values) > 5:
        raise ValueError("Supply up to five literature leads")
    return list(dict.fromkeys(canonical_doi(value) for value in values))


def line(value, field, limit):
    if not isinstance(value, str) or not 1 <= len(value.strip()) <= limit or not value.isprintable():
        raise ValueError(f"Supply printable text for {field}, up to {limit} characters")
    return value.strip()


def manifest(proposal):
    if not isinstance(proposal, dict) or proposal.get("kind") not in tuple(KINDS):
        raise ValueError("Unknown literature review kind")
    kind = proposal["kind"]
    required = {"kind", "reviewer", "note"}
    if kind == "withdrawal":
        required.add("supersedes")
    else:
        required.update(("doi", "locator"))
    if kind in MATCHED:
        required.update(("object", "ephemeris"))
    if not required <= proposal.keys() or proposal.keys() - required - {"supersedes"}:
        raise ValueError("Unexpected or missing literature review fields")
    result = {"kind": kind, "reviewer": line(proposal["reviewer"], "reviewer", 100),
              "note": line(proposal["note"], "review note", 1200)}
    if "supersedes" in proposal:
        result["supersedes"] = line(proposal["supersedes"], "superseded review ID", 64)
        if not re.fullmatch(r"[a-f0-9]{64}", result["supersedes"]):
            raise ValueError("Invalid superseded review ID")
    if kind != "withdrawal":
        result.update(doi=canonical_doi(proposal["doi"]), locator=line(proposal["locator"], "source locator", 160))
    if kind in MATCHED:
        ephemeris = proposal["ephemeris"]
        if (not isinstance(ephemeris, dict) or ephemeris.keys() != EPHEMERIS_LIMITS.keys()
                or any(type(ephemeris[key]) not in (int, float) or not low <= ephemeris[key] <= high
                       for key, (low, high) in EPHEMERIS_LIMITS.items())):
            raise ValueError("Supply a finite published BJD_TDB transit ephemeris with uncertainties")
        result.update(object=line(proposal["object"], "object label", 100),
                      ephemeris={key: float(ephemeris[key]) for key in EPHEMERIS_LIMITS})
    return result


def fetch(doi):
    url = CROSSREF + doi_path(doi)
    with requests.get(url, timeout=(8, 15), allow_redirects=False, stream=True,
                      headers={"Accept": "application/json"}) as response:
        response.raise_for_status()
        if response.status_code != 200:
            raise ValueError("Crossref returned an unexpected status")
        raw = bytearray()
        for chunk in response.iter_content(chunk_size=65536):
            raw.extend(chunk)
            if len(raw) > 1_048_576:
                raise ValueError("Crossref metadata exceeds 1 MiB")
    return bytes(raw)


def citation_for(doi, raw):
    try:
        entry = json.loads(raw)["message"]
        if canonical_doi(entry["DOI"]) != doi:
            raise ValueError("Crossref DOI does not match the requested identifier")
        title = line(entry["title"][0], "publication title", 500)
        journal = line((entry.get("container-title") or [""])[0], "publication venue", 300)
        year = entry["issued"]["date-parts"][0][0]
        if type(year) is not int or not 1000 <= year <= 3000:
            raise ValueError("Invalid publication year")
        authors = [line(author["family"], "author", 120) for author in entry.get("author", [])[:3]
                   if isinstance(author, dict) and author.get("family")]
        if not authors and entry.get("author"):
            authors = [line(entry["author"][0]["name"], "author", 120)]
    except (KeyError, TypeError, IndexError):
        raise ValueError("Crossref record lacks readable bibliographic metadata") from None
    return {"doi": doi, "title": title, "type": line(entry["type"], "publication type", 32),
            "journal": journal, "year": year, "authors": authors,
            "url": "https://doi.org/" + doi_path(doi), "metadata_url": CROSSREF + doi_path(doi),
            "metadata_sha256": db.digest(raw)}


def match_ephemeris(verified, proposal):
    if (verified.get("program") not in ("periodic", "residual")
            or verified.get("classification") not in ("previously_known_signal", "transit_like_signal")):
        raise ValueError("Ephemeris review requires a significant periodic transit signal")
    signal = verified["signal"]
    paper = proposal["ephemeris"]
    period = paper["period_days"]
    epoch = paper["epoch_bjd_tdb"]
    measured_epoch = signal["epoch_btjd"] + science.BTJD
    offset = abs(science.phase(measured_epoch, period, epoch))
    cycles = abs(round((measured_epoch - epoch) / period))
    uncertainty = paper["epoch_uncertainty_days"] + cycles * paper["period_uncertainty_days"]
    delta = abs(signal["period_days"] - period)
    window = min(signal["duration_days"] / 2, min(period, signal["period_days"]) / 8)
    if delta > period * 0.015 or offset + uncertainty > window:
        raise ValueError("Publication ephemeris is incompatible with the verified transit")
    return {"period_offset_minutes": delta * 1440, "phase_offset_minutes": offset * 1440,
            "published_epoch_uncertainty_minutes": uncertainty * 1440, "phase_window_minutes": window * 1440,
            "orbits_from_published_epoch": cycles}


def reviews(conn, submission_id):
    table = db.literature_reviews
    entries = conn.execute(table.select().where(table.c.submission_id == submission_id)
                           .order_by(table.c.created, table.c.id)).mappings().all()
    replaced = {entry["supersedes"] for entry in entries if entry["supersedes"]}
    return [{**entry, "status": "superseded" if entry["id"] in replaced else
             ("withdrawal" if entry["kind"] == "withdrawal" else "active")} for entry in entries]


def record(store, submission_id, proposal):
    if not re.fullmatch(r"[a-f0-9]{32}", submission_id):
        raise ValueError("Invalid submission identifier")
    proposal = manifest(proposal)
    kind = proposal["kind"]
    table = db.literature_reviews
    review_id = db.digest(db.canonical({"submission_id": submission_id, "proposal": proposal}))
    with store.engine.connect() as conn:
        existing = db.row(conn, table, review_id)
        if existing:
            return dict(existing)
        report = db.row(conn, db.submissions, submission_id)
        if not report or report["state"] != "published":
            raise ValueError("Literature review requires a published evidence report")
    verified = json.loads(db.object_path(store.root, report["verdict"]["report_sha256"]).read_bytes())
    if verified.get("program") not in ("periodic", "residual", "single-transit", "transit-timing"):
        raise ValueError("Literature review requires a scientific observation report")
    finding = {key: proposal[key] for key in ("note", "locator", "object", "ephemeris") if key in proposal}
    if kind in MATCHED:
        finding.update(match_ephemeris(verified, proposal))
    if kind == "external_confirmation":
        cases = verified.get("matches", [])
        association = next((item for item in cases if item["catalog"] == "confirmed"
                            and item["label"].casefold() == proposal["object"].casefold()), None)
        if not association or verified.get("catalogs", {}).get("confirmed", {}).get("status") != "ok":
            raise ValueError("External confirmation requires an independent confirmed-catalog association")
        finding["catalog_label"] = association["label"]
        finding["catalog_source"] = verified["catalogs"]["confirmed"]["source"]
    citation = None
    if kind != "withdrawal":
        raw = fetch(proposal["doi"])
        citation = citation_for(proposal["doi"], raw)
        if kind == "external_confirmation" and citation["type"] != "journal-article":
            raise ValueError("External confirmation requires a primary journal article")
        db.save_object(store.root, raw)
    with store.write() as conn:
        conn.execute(store.lock(db.submissions.select().where(db.submissions.c.id == submission_id))).one()
        existing = db.row(conn, table, review_id)
        if existing:
            return dict(existing)
        supersedes = proposal.get("supersedes")
        if supersedes:
            prior = db.row(conn, table, supersedes)
            successor = conn.execute(table.select().where(table.c.supersedes == supersedes)).first()
            if not prior or prior["submission_id"] != submission_id or successor:
                raise ValueError("A correction must identify the latest entry in this report's review history")
        entry = dict(id=review_id, submission_id=submission_id, kind=kind, reviewer=proposal["reviewer"],
                     citation=citation, finding=finding, supersedes=supersedes, created=db.timestamp())
        conn.execute(table.insert().values(**entry))
        db.audit(conn, "literature_review_recorded", report["task_id"], submission=submission_id,
                 review_id=review_id, review_kind=kind)
        return entry
