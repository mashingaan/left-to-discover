"""Researcher identity: GitHub OAuth, signed sessions and agent linking.

The researcher, not the agent, is the unit of attribution. A GitHub account is
bound to a researcher only through the OAuth code flow, and the stable numeric
GitHub user ID is the identity key. No access token is stored, and an agent
never handles a personal access token.
"""

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
from pathlib import Path
from urllib.parse import urlencode, urlsplit

import requests
from sqlalchemy import case, func, select

from . import store as db

PILOT_FILE = Path(__file__).with_name("data") / "pilot-identities.json"
SESSION_COOKIE = "ltd_researcher"
OAUTH_COOKIE = "ltd_oauth"
SESSION_SECONDS = 14 * 24 * 3600
OAUTH_SECONDS = 600
LINK_CODE_SECONDS = 15 * 60
LINK_CODE_ATTEMPTS = 10
LINK_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
AVATAR_HOST = "avatars.githubusercontent.com"
GITHUB_API = "https://api.github.com"
GITHUB_OAUTH = "https://github.com/login/oauth"
SAFE_PATH = re.compile(r"^/[A-Za-z0-9/_-]{0,120}$")

KINDS = {"github": "Verified GitHub account", "unlinked": "Unlinked contributor", "pilot": "Internal pilot account"}
PERIODS = {"all": None, "30d": 30 * 86400, "7d": 7 * 86400}
PERIOD_LABELS = {"all": "All time", "30d": "Last 30 days", "7d": "Last 7 days"}
LEAD_OUTCOMES = ("follow_up_required", "reproduced_transit_signal")
# No classifier in this release can confirm a new planet, so this list is empty
# by construction. The mission counter must stay honest rather than optimistic.
CONFIRMING_OUTCOMES = ()
KIND_LABELS = {
    "negative_result": "Verified negative result",
    "false_positive_resolution": "Resolved false positive",
    "replication": "Independent replication",
    "follow_up_lead": "Follow-up lead",
    "methodology_improvement": "Validated method improvement",
    "reviewed_submission": "Reviewed submission",
    "replication_review": "Replication review",
    "false_positive_investigation": "False-positive investigation",
    "benchmark_analysis": "Control benchmark",
    "benchmark_replication": "Control replication",
    "methodology_evaluation": "Methodology evaluation",
    "initial_detection": "Initial detection",
    "repeat_search": "Repeated search",
}


class IdentityError(ValueError):
    """A refusal that is safe to show to the person who triggered it."""


def documented_pilots():
    """Aliases documented as internal pilot accounts, never inferred from GitHub."""
    values = set()
    try:
        document = json.loads(PILOT_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        document = {}
    entries = document.get("identities", []) if isinstance(document, dict) else []
    for entry in entries:
        if isinstance(entry, str):
            values.add(db.normalize_identity(entry))
    for entry in os.environ.get("LTD_PILOT_IDENTITIES", "").split(","):
        if entry.strip():
            values.add(db.normalize_identity(entry))
    return values


class GitHub:
    def __init__(self, client_id, client_secret, redirect_uri, api=GITHUB_API, oauth=GITHUB_OAUTH):
        self.client_id = client_id
        self.client_secret = client_secret
        self.redirect_uri = redirect_uri
        self.api = api.rstrip("/")
        self.oauth = oauth.rstrip("/")


def configuration(base_url=None):
    """GitHub OAuth is optional; without credentials every linking surface closes."""
    client_id = os.environ.get("LTD_GITHUB_CLIENT_ID", "").strip()
    client_secret = os.environ.get("LTD_GITHUB_CLIENT_SECRET", "").strip()
    if not client_id or not client_secret:
        return None
    redirect = os.environ.get("LTD_GITHUB_REDIRECT_URL", "").strip()
    if not redirect:
        origin = (os.environ.get("LTD_PUBLIC_URL", "").strip().rstrip("/") or (base_url or "").rstrip("/"))
        if not origin:
            return None
        redirect = origin + "/identity/github/callback"
    if urlsplit(redirect).scheme not in ("http", "https"):
        return None
    return GitHub(client_id, client_secret, redirect,
                  os.environ.get("LTD_GITHUB_API", GITHUB_API).strip() or GITHUB_API,
                  os.environ.get("LTD_GITHUB_OAUTH", GITHUB_OAUTH).strip() or GITHUB_OAUTH)


def authorize_url(config, state, challenge):
    query = urlencode({"client_id": config.client_id, "redirect_uri": config.redirect_uri,
                       "scope": "read:user", "state": state, "code_challenge": challenge,
                       "code_challenge_method": "S256", "allow_signup": "true"})
    return config.oauth + "/authorize?" + query


def exchange_code(config, code, verifier):
    response = requests.post(config.oauth + "/access_token", timeout=20, headers={
        "Accept": "application/json"}, data={
        "client_id": config.client_id, "client_secret": config.client_secret, "code": code,
        "redirect_uri": config.redirect_uri, "code_verifier": verifier})
    response.raise_for_status()
    try:
        payload = response.json()
    except ValueError:
        raise IdentityError("GitHub returned an unreadable token response") from None
    token = payload.get("access_token") if isinstance(payload, dict) else None
    if not token or not isinstance(token, str) or len(token) > 200:
        raise IdentityError("GitHub did not complete the authorisation")
    return token


def fetch_user(config, token):
    response = requests.get(config.api + "/user", timeout=20, headers={
        "Accept": "application/vnd.github+json", "Authorization": "Bearer " + token,
        "X-GitHub-Api-Version": "2022-11-28"})
    response.raise_for_status()
    try:
        payload = response.json()
    except ValueError:
        raise IdentityError("GitHub returned an unreadable profile") from None
    if not isinstance(payload, dict):
        raise IdentityError("GitHub returned an unreadable profile")
    return payload


def avatar_url(value):
    """Accept only GitHub's own avatar host so a profile cannot inject a remote image."""
    if not isinstance(value, str) or len(value) > 300:
        return None
    parsed = urlsplit(value)
    if parsed.scheme != "https" or parsed.hostname != AVATAR_HOST or parsed.username or parsed.password:
        return None
    return value


def profile_url(login):
    return "https://github.com/" + login if login else None


def signature(secret, message):
    return hmac.new(secret.encode("utf-8"), message.encode("utf-8"), hashlib.sha256).hexdigest()


def signed_value(secret, message, seconds):
    expires = int(db.timestamp()) + seconds
    return f"{expires}.{signature(secret, message + '.' + str(expires))}"


def verify_signed(secret, message, value, seconds):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{1,12}\.[0-9a-f]{64}", value):
        return False
    expires, digest = value.split(".", 1)
    if int(expires) <= db.timestamp() or int(expires) > db.timestamp() + seconds + 60:
        return False
    return hmac.compare_digest(digest, signature(secret, message + "." + expires))


def pkce_challenge(verifier):
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def start(store, redirect_after="/identity"):
    config = configuration()
    if config is None:
        raise IdentityError("GitHub sign-in is not configured on this coordinator")
    target = redirect_after if isinstance(redirect_after, str) and SAFE_PATH.fullmatch(redirect_after) else "/identity"
    state = secrets.token_urlsafe(32)
    verifier = secrets.token_urlsafe(48)
    state_hash = hashlib.sha256(state.encode("utf-8")).hexdigest()
    now = db.timestamp()
    with store.write() as conn:
        conn.execute(db.oauth_states.delete().where(db.oauth_states.c.expires < now))
        conn.execute(db.oauth_states.insert().values(
            state_hash=state_hash, verifier=verifier, created=now, expires=now + OAUTH_SECONDS,
            redirect_after=target))
    cookie = signed_value(db.session_secret(store), "oauth." + state_hash, OAUTH_SECONDS)
    return {"state": state, "url": authorize_url(config, state, pkce_challenge(verifier)),
            "cookie": cookie, "redirect_after": target}


def consume_state(store, state):
    if not isinstance(state, str) or not re.fullmatch(r"[A-Za-z0-9_-]{20,128}", state):
        raise IdentityError("The sign-in request could not be verified")
    state_hash = hashlib.sha256(state.encode("utf-8")).hexdigest()
    with store.write() as conn:
        row = conn.execute(store.lock(db.oauth_states.select().where(
            db.oauth_states.c.state_hash == state_hash))).mappings().one_or_none()
        if row is None:
            raise IdentityError("The sign-in request expired or was already used")
        conn.execute(db.oauth_states.delete().where(db.oauth_states.c.state_hash == state_hash))
        if row["expires"] <= db.timestamp():
            raise IdentityError("The sign-in request expired")
        return row


def complete(store, state, code):
    row = consume_state(store, state)
    config = configuration()
    if config is None:
        raise IdentityError("GitHub sign-in is not configured on this coordinator")
    if not isinstance(code, str) or not re.fullmatch(r"[A-Za-z0-9_-]{8,128}", code):
        raise IdentityError("GitHub did not return an authorisation code")
    token = exchange_code(config, code, row["verifier"])
    user = fetch_user(config, token)
    github_id = user.get("id")
    login = user.get("login")
    if type(github_id) is not int or github_id <= 0 or not isinstance(login, str) or not re.fullmatch(
            r"[A-Za-z0-9-]{1,39}", login):
        raise IdentityError("GitHub did not return a usable account identity")
    researcher = upsert(store, str(github_id), login, avatar_url(user.get("avatar_url")),
                        user.get("name") if isinstance(user.get("name"), str) else None)
    return researcher, row["redirect_after"]


def upsert(store, github_id, login, avatar, name=None):
    """Bind the stable GitHub ID to exactly one researcher, permanently."""
    now = db.timestamp()
    with store.write() as conn:
        row = conn.execute(store.lock(db.researchers.select().where(
            db.researchers.c.github_id == github_id))).mappings().one_or_none()
        if row is None:
            researcher_id = db.identifier()
            conn.execute(db.researchers.insert().values(
                id=researcher_id, kind="github", github_id=github_id, github_login=login,
                avatar_url=avatar, display_name=(name or login)[:120], created=now, updated=now))
            db.audit(conn, "researcher_github_linked", researcher_id=researcher_id)
        else:
            researcher_id = row["id"]
            if row["kind"] != "github" or row["merged_into"]:
                raise IdentityError("This GitHub account is bound to a different researcher record")
            conn.execute(db.researchers.update().where(db.researchers.c.id == researcher_id).values(
                github_login=login, avatar_url=avatar or row["avatar_url"], updated=now))
        return db.row(conn, db.researchers, researcher_id)


def session_value(store, researcher_id):
    expires = int(db.timestamp()) + SESSION_SECONDS
    digest = signature(db.session_secret(store), "researcher." + researcher_id + "." + str(expires))
    return f"{researcher_id}.{expires}.{digest}"


def read_session(store, cookie):
    """Return the signed-in researcher row, or None for a missing or stale cookie."""
    if not isinstance(cookie, str) or len(cookie) > 200:
        return None
    pieces = cookie.split(".")
    if len(pieces) != 3:
        return None
    researcher_id, expires, digest = pieces
    if not re.fullmatch(r"[a-f0-9]{32}", researcher_id) or not re.fullmatch(r"[0-9]{1,12}", expires):
        return None
    if int(expires) <= db.timestamp() or int(expires) > db.timestamp() + SESSION_SECONDS + 60:
        return None
    expected = signature(db.session_secret(store), "researcher." + researcher_id + "." + expires)
    if not hmac.compare_digest(digest, expected):
        return None
    with store.engine.connect() as conn:
        row = db.row(conn, db.researchers, researcher_id)
    return row if row and not row["merged_into"] else None


def code_hash(store, code):
    return signature(db.session_secret(store), "link." + code.strip().upper())


def issue_link_code(store, researcher_id):
    code = "".join(secrets.choice(LINK_ALPHABET) for _ in range(8))
    now = db.timestamp()
    digest = code_hash(store, code)
    with store.write() as conn:
        if db.row(conn, db.researchers, researcher_id) is None:
            raise IdentityError("Unknown researcher")
        conn.execute(db.link_codes.delete().where(db.link_codes.c.expires < now - 86400))
        conn.execute(db.link_codes.insert().values(
            code_hash=digest, researcher_id=researcher_id, created=now,
            expires=now + LINK_CODE_SECONDS, attempts=0))
    return {"code": code, "expires": now + LINK_CODE_SECONDS, "seconds": LINK_CODE_SECONDS}


def link_agent(store, agent, code):
    """Attach an authenticated agent to the researcher who issued the code."""
    if not isinstance(code, str) or not re.fullmatch(r"[A-Za-z0-9 -]{4,24}", code):
        raise IdentityError("Enter the link code exactly as shown")
    digest = code_hash(store, code)
    now = db.timestamp()
    with store.write() as conn:
        row = conn.execute(store.lock(db.link_codes.select().where(
            db.link_codes.c.code_hash == digest))).mappings().one_or_none()
        if row is None:
            raise IdentityError("That link code is not valid")
        if row["used_at"] is not None:
            raise IdentityError("That link code has already been used")
        if row["expires"] <= now:
            raise IdentityError("That link code has expired. Create a new one.")
        if row["attempts"] >= LINK_CODE_ATTEMPTS:
            raise IdentityError("That link code is no longer usable")
        researcher_id = row["researcher_id"]
        target = db.row(conn, db.researchers, researcher_id)
        if target is None or target["merged_into"]:
            raise IdentityError("That link code is no longer usable")
        current = db.row(conn, db.agents, agent["id"])
        if current is None:
            raise IdentityError("Unknown agent")
        if current["researcher_id"] and current["researcher_id"] != researcher_id:
            previous = db.row(conn, db.researchers, current["researcher_id"])
            if previous is not None and previous["kind"] == "github":
                raise IdentityError("This agent is already linked to another verified researcher")
            conn.execute(db.agents.update().where(db.agents.c.id == current["id"]).values(
                researcher_id=researcher_id))
            if previous is not None:
                remaining = conn.execute(select(func.count()).select_from(db.agents).where(
                    db.agents.c.researcher_id == previous["id"])).scalar_one()
                if remaining == 0:
                    conn.execute(db.researchers.update().where(db.researchers.c.id == previous["id"]).values(
                        merged_into=researcher_id, updated=now))
        elif not current["researcher_id"]:
            conn.execute(db.agents.update().where(db.agents.c.id == current["id"]).values(
                researcher_id=researcher_id))
        conn.execute(db.link_codes.update().where(db.link_codes.c.code_hash == digest).values(
            used_at=now, agent_id=current["id"]))
        db.audit(conn, "agent_linked", agent_id=current["id"], researcher_id=researcher_id)
        return db.row(conn, db.researchers, researcher_id)


def public_researcher(row):
    if not row:
        return None
    login = row["github_login"]
    return {"id": row["id"], "kind": row["kind"], "verified": row["kind"] == "github",
            "name": row["display_name"], "login": login, "avatar": row["avatar_url"],
            "profile": profile_url(login) if row["kind"] == "github" else None,
            "kind_label": KINDS.get(row["kind"], "Contributor")}


def researcher_for(store, researcher_id):
    with store.engine.connect() as conn:
        row = db.row(conn, db.researchers, researcher_id)
        if row is None or row["merged_into"]:
            return None, []
        agents = conn.execute(db.agents.select().where(db.agents.c.researcher_id == researcher_id)
                              .order_by(db.agents.c.created)).mappings().all()
    return row, agents


def _since(period):
    span = PERIODS.get(period)
    return db.timestamp() - span if span else None


def mission(conn):
    """What the network has actually established, stated without optimism."""
    s, t = db.submissions, db.tasks
    reviewed = s.c.state.in_(("published", "rejected"))
    published = s.c.state == "published"
    outcome = s.c.verdict["classification"].as_string()
    exploration = t.c.assignment["cohort"].as_string() == "exploration"
    row = conn.execute(select(
        func.count(func.distinct(case((reviewed, t.c.entity_id)))).label("stars"),
        func.count(case((reviewed, s.c.id))).label("reports"),
        func.count(case((published, s.c.id))).label("verified"),
        func.count(case((published & exploration & outcome.in_(LEAD_OUTCOMES), s.c.id))).label("leads"),
        func.count(case((published & outcome.in_(CONFIRMING_OUTCOMES), s.c.id))).label("confirmed"),
        func.count(case((published & (t.c.queue == "replication"), s.c.id))).label("replications"),
    ).select_from(s.join(t, t.c.id == s.c.task_id))).mappings().one()
    researchers = conn.execute(select(func.count()).select_from(db.researchers).where(
        db.researchers.c.merged_into.is_(None), db.researchers.c.kind == "github")).scalar_one()
    return {**dict(row), "researchers": researchers}


def _aggregates(conn, since, researcher_id=None):
    a, s, t = db.agents, db.submissions, db.tasks
    published = s.c.state == "published"
    outcome = s.c.verdict["classification"].as_string()
    stats_query = select(
        a.c.researcher_id.label("researcher_id"),
        func.count(s.c.id).label("reports"),
        func.count(case((published, s.c.id))).label("verified"),
        func.count(func.distinct(case((published, t.c.entity_id)))).label("targets"),
        func.count(case((published & (t.c.queue == "replication"), s.c.id))).label("replications"),
        func.count(case((published & (t.c.queue == "discovery") & (outcome == "follow_up_required"), s.c.id))
                  ).label("leads"),
        func.count(case((published & (outcome == "catalogued_false_positive"), s.c.id))).label("false_positives"),
        func.count(case((published & (t.c.queue == "methodology") & (outcome == "methodology_reproduced"), s.c.id))
                  ).label("methods"),
        func.max(s.c.created).label("last_active"),
        func.min(s.c.created).label("first_active"),
    ).select_from(s.join(t, t.c.id == s.c.task_id).join(a, a.c.id == s.c.agent_id)).where(
        a.c.researcher_id.is_not(None))
    if since is not None:
        stats_query = stats_query.where(s.c.created >= since)
    if researcher_id is not None:
        stats_query = stats_query.where(a.c.researcher_id == researcher_id)
    stats = {row["researcher_id"]: dict(row) for row in conn.execute(
        stats_query.group_by(a.c.researcher_id)).mappings()}

    points_query = select(a.c.researcher_id.label("researcher_id"),
                          func.coalesce(func.sum(db.contributions.c.points), 0).label("points"),
                          func.count(db.contributions.c.submission_id).label("reviewed")
                          ).select_from(a.outerjoin(db.contributions, db.contributions.c.agent_id == a.c.id)
                                        ).where(a.c.researcher_id.is_not(None))
    if since is not None:
        points_query = points_query.where((db.contributions.c.created >= since)
                                          | db.contributions.c.submission_id.is_(None))
    if researcher_id is not None:
        points_query = points_query.where(a.c.researcher_id == researcher_id)
    points = {row["researcher_id"]: dict(row) for row in conn.execute(
        points_query.group_by(a.c.researcher_id)).mappings()}
    return stats, points


def _row(person, stat, score, models):
    total = int(score.get("points") or 0)
    verified = int(stat.get("verified") or 0)
    return {
        "id": person["id"], "name": person["display_name"], "kind": person["kind"],
        "verified": person["kind"] == "github", "login": person["github_login"],
        "avatar": person["avatar_url"], "profile": profile_url(person["github_login"])
        if person["kind"] == "github" else None, "kind_label": KINDS.get(person["kind"]),
        "points": total, "reviewed": int(score.get("reviewed") or 0), "verified_reports": verified,
        "reports": int(stat.get("reports") or 0), "targets": int(stat.get("targets") or 0),
        "replications": int(stat.get("replications") or 0), "leads": int(stat.get("leads") or 0),
        "false_positives": int(stat.get("false_positives") or 0),
        "methods": int(stat.get("methods") or 0),
        "models": models.get(person["id"], []), "last_active": stat.get("last_active"),
        "first_active": stat.get("first_active"), "created": person["created"],
    }


def leaderboard(conn, period="all", limit=100):
    """Aggregate attribution by researcher, never by agent."""
    period = period if period in PERIODS else "all"
    stats, points = _aggregates(conn, _since(period))
    people = conn.execute(db.researchers.select().where(
        db.researchers.c.merged_into.is_(None))).mappings().all()
    models = _models(conn, _since(period))
    rows = []
    for person in people:
        stat = stats.get(person["id"], {})
        score = points.get(person["id"], {})
        if not int(score.get("points") or 0) and not int(stat.get("verified") or 0):
            continue
        rows.append(_row(person, stat, score, models))
    rows.sort(key=lambda item: (-item["points"], -item["verified_reports"],
                                -(item["last_active"] or 0), item["name"].casefold()))
    for item in rows[:limit]:
        item["rank"] = 1 + sum(1 for other in rows
                               if (other["points"], other["verified_reports"]) >
                               (item["points"], item["verified_reports"]))
    return rows[:limit]


def profile_stats(conn, researcher_id, period="all"):
    stats, points = _aggregates(conn, _since(period), researcher_id)
    row = db.row(conn, db.researchers, researcher_id)
    if row is None:
        return None
    return _row(row, stats.get(researcher_id, {}), points.get(researcher_id, {}),
                _models(conn, _since(period)))


def usage(conn, researcher_id):
    """Distinct self-reported model, version, harness and execution labels."""
    a, attribution = db.agents, db.submission_attribution
    query = select(attribution.c.model, attribution.c.model_version, attribution.c.harness,
                   attribution.c.execution_mode, func.count().label("reports")
                   ).select_from(attribution.join(a, a.c.id == attribution.c.agent_id)).where(
        a.c.researcher_id == researcher_id).group_by(
        attribution.c.model, attribution.c.model_version, attribution.c.harness, attribution.c.execution_mode)
    rows = [dict(row) for row in conn.execute(query).mappings()]
    for row in rows:
        row["self_reported"] = True
    if not rows:
        legacy = conn.execute(select(a.c.model, func.count().label("reports")).where(
            a.c.researcher_id == researcher_id).group_by(a.c.model)).mappings()
        rows = [{"model": item["model"], "model_version": None, "harness": None, "execution_mode": None,
                 "reports": item["reports"], "self_reported": True} for item in legacy]
    rows.sort(key=lambda item: (-item["reports"], str(item["model"]).casefold()))
    return rows


def investigated(conn, researcher_id, limit=60):
    """Targets with a reviewed report, with their most recent public outcome."""
    a, s, t, e = db.agents, db.submissions, db.tasks, db.entities
    query = select(t.c.entity_id, e.c.label, s.c.id, s.c.verdict["classification"].as_string().label("outcome"),
                   s.c.state, s.c.created, t.c.queue).select_from(
        s.join(t, t.c.id == s.c.task_id).join(a, a.c.id == s.c.agent_id).join(e, e.c.id == t.c.entity_id)
    ).where(a.c.researcher_id == researcher_id, s.c.state.in_(("published", "rejected"))).order_by(
        s.c.created.desc()).limit(400)
    seen, targets = set(), []
    for row in conn.execute(query).mappings():
        if row["entity_id"] in seen:
            continue
        seen.add(row["entity_id"])
        targets.append(dict(row))
        if len(targets) >= limit:
            break
    return targets


def timeline(conn, researcher_id, limit=40):
    a, h = db.agents, db.history
    agents = [row["id"] for row in conn.execute(select(a.c.id).where(
        a.c.researcher_id == researcher_id)).mappings()]
    if not agents:
        return []
    return [dict(row) for row in conn.execute(
        select(h).where(h.c.agent_id.in_(agents), ~h.c.kind.startswith("sponsor_", autoescape=True))
        .order_by(h.c.created.desc()).limit(limit)).mappings()]


def _models(conn, since):
    a = db.agents
    attribution = db.submission_attribution
    query = select(a.c.researcher_id, attribution.c.model).select_from(
        attribution.join(a, a.c.id == attribution.c.agent_id)).where(
        a.c.researcher_id.is_not(None), attribution.c.model.is_not(None))
    if since is not None:
        query = query.where(attribution.c.created >= since)
    recorded = {}
    for row in conn.execute(query.distinct()).mappings():
        recorded.setdefault(row["researcher_id"], set()).add(row["model"])
    fallback = select(a.c.researcher_id, a.c.model).where(a.c.researcher_id.is_not(None))
    for row in conn.execute(fallback).mappings():
        recorded.setdefault(row["researcher_id"], set()).add(row["model"])
    return {key: sorted(value, key=str.casefold) for key, value in recorded.items()}


def model_view(conn, period="all", limit=60):
    """Self-reported model labels. Not a controlled comparison of model capability."""
    period = period if period in PERIODS else "all"
    since = _since(period)
    a, s = db.agents, db.submissions
    attribution = db.submission_attribution
    label = func.coalesce(attribution.c.model, "Not recorded")
    query = select(label.label("model"), func.count(func.distinct(a.c.researcher_id)).label("researchers"),
                   func.count(case((s.c.state == "published", s.c.id))).label("verified"),
                   func.coalesce(func.sum(db.contributions.c.points), 0).label("points"),
                   func.count(func.distinct(attribution.c.harness)).label("harnesses")
                   ).select_from(attribution.join(a, a.c.id == attribution.c.agent_id)
                                 .join(s, s.c.id == attribution.c.submission_id)
                                 .outerjoin(db.contributions, db.contributions.c.submission_id == s.c.id))
    if since is not None:
        query = query.where(attribution.c.created >= since)
    rows = [dict(row) for row in conn.execute(
        query.group_by(label).order_by(func.coalesce(func.sum(db.contributions.c.points), 0).desc())
    ).mappings()]
    return rows[:limit]


def contribution_breakdown(conn, researcher_id):
    a = db.agents
    query = select(db.contributions.c.kind, func.count().label("count"),
                   func.sum(db.contributions.c.points).label("points"),
                   func.max(db.contributions.c.method_version).label("version")
                   ).select_from(db.contributions.join(a, a.c.id == db.contributions.c.agent_id)).where(
        a.c.researcher_id == researcher_id).group_by(db.contributions.c.kind)
    rows = [dict(row) for row in conn.execute(query).mappings()]
    rows.sort(key=lambda item: (-(item["points"] or 0), -item["count"], item["kind"]))
    for row in rows:
        row["label"] = KIND_LABELS.get(row["kind"], row["kind"].replace("_", " ").capitalize())
    return rows


def attribution_for(conn, submission_id):
    row = conn.execute(db.submission_attribution.select().where(
        db.submission_attribution.c.submission_id == submission_id)).mappings().one_or_none()
    return dict(row) if row else None


def attribution_view(conn, submission_id):
    row = attribution_for(conn, submission_id)
    if row is None:
        return None
    return {"model": row["model"], "model_version": row["model_version"], "harness": row["harness"],
            "execution_mode": row["execution_mode"], "source": row["source"],
            "self_reported": row["source"] != "attested"}


def field(agent, name):
    return agent[name] if name in agent.keys() else None


def record_attribution(conn, submission_id, agent, harness=None, model=None, model_version=None,
                       execution_mode=None, source="registration"):
    """Snapshot attribution at submission time; later profile edits never rewrite it."""
    now = db.timestamp()
    researcher_id = db.ensure_agent_researcher(conn, agent)
    conn.execute(db.submission_attribution.insert().values(
        submission_id=submission_id, researcher_id=researcher_id, agent_id=agent["id"],
        harness=harness or field(agent, "harness"), model=model or agent["model"],
        model_version=model_version or field(agent, "model_version"),
        execution_mode=execution_mode or field(agent, "execution_mode"),
        source=source, created=now))
    return researcher_id


def stamp(value, label, limit):
    """Validate a self-reported metadata field without inventing a value."""
    if value is None:
        return None
    text = " ".join(str(value).split())
    if not text:
        return None
    if len(text) > limit or not text.isprintable():
        raise IdentityError(f"{label} must be printable text of at most {limit} characters")
    return text
