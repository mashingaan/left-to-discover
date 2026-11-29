"""Sponsor records, placement rules and public sponsorship directory.

Sponsorship never touches tasks, submissions, verification or attribution. This
module only reads and writes the two sponsorship tables.
"""

from __future__ import annotations

from sqlalchemy import select

from . import sponsorship, store as db


def public_record(config, row):
    tier = config.tier(row["tier"]) if config else None
    return {
        "id": row["id"],
        "name": row["name"],
        "url": row["url"],
        "statement": row["statement"] or "",
        "tier": row["tier"],
        "tier_name": tier.name if tier else row["tier"],
        "logo_px": tier.logo_px if tier else 0,
        "priority": row["priority"],
        "has_logo": bool(row["logo_sha256"]),
        "expires": row["expires"],
    }


def published(conn, config, now=None):
    """Published sponsors whose placement has not expired, in placement order."""
    if config is None:
        return []
    now = db.timestamp() if now is None else now
    rows = conn.execute(
        select(db.sponsors).where(db.sponsors.c.status == "published")
        .order_by(db.sponsors.c.priority, db.sponsors.c.name)).mappings()
    tiers = {tier.id: tier for tier in config.tiers}
    live = []
    for row in rows:
        tier = tiers.get(row["tier"])
        if tier is None:
            continue
        if row["expires"] is not None and row["expires"] <= now:
            continue
        live.append((tier, public_record(config, row)))
    live.sort(key=lambda item: (item[0].priority, item[1]["priority"], item[1]["name"].lower()))
    return [record for _, record in live]


def band(conn, config, now=None):
    """The restrained home-page strip: band-tier placements only."""
    items = [record for record in published(conn, config, now)
             if config.tier(record["tier"]) and config.tier(record["tier"]).slot == "band"]
    return items[:config.rules.band_limit]


def expire(store, config, now=None):
    """Retire placements whose term has ended. Returns the identifiers changed."""
    if config is None:
        return []
    now = db.timestamp() if now is None else now
    cutoff = now - config.rules.expire_grace_hours * 3600
    with store.write() as conn:
        rows = conn.execute(select(db.sponsors.c.id, db.sponsors.c.tier)
                            .where(db.sponsors.c.status == "published",
                                   db.sponsors.c.expires.is_not(None),
                                   db.sponsors.c.expires <= cutoff)).mappings().all()
        for row in rows:
            conn.execute(db.sponsors.update().where(db.sponsors.c.id == row["id"]).values(
                status="expired", updated=now))
            db.audit(conn, "sponsor_placement_expired", sponsor_id=row["id"], tier=row["tier"])
        return [row["id"] for row in rows]


def _tier(config, tier_id):
    tier = config.tier(tier_id)
    if tier is None:
        raise ValueError("Unknown sponsorship tier")
    return tier


def create(store, config, *, name, url, tier, statement="", priority=None, logo=None):
    rules = config.rules
    tier_record = _tier(config, tier)
    cleaned_name = sponsorship.clean_text(name, rules.max_name_length)
    if not cleaned_name:
        raise ValueError("A sponsor name is required")
    cleaned_url = sponsorship.clean_url(url, rules)
    cleaned_statement = sponsorship.clean_text(statement, rules.max_statement_length)
    media, checksum = (None, None)
    if logo is not None:
        media = sponsorship.sniff_logo(logo, rules)
        checksum = db.save_object(store.root, logo)
    now = db.timestamp()
    sponsor_id = db.identifier()
    with store.write() as conn:
        conn.execute(db.sponsors.insert().values(
            id=sponsor_id, name=cleaned_name, url=cleaned_url, statement=cleaned_statement,
            tier=tier_record.id, status="pending", priority=int(priority if priority is not None else tier_record.priority),
            logo_sha256=checksum, logo_media_type=media, created=now, updated=now))
        db.audit(conn, "sponsor_created", sponsor_id=sponsor_id, tier=tier_record.id)
    return sponsor_id


def update(store, config, sponsor_id, *, name=None, url=None, tier=None, statement=None,
           priority=None, logo=None, clear_logo=False):
    rules = config.rules
    current = None
    with store.write() as conn:
        current = conn.execute(store.lock(db.sponsors.select().where(db.sponsors.c.id == sponsor_id))).mappings().one_or_none()
        if not current:
            raise ValueError("Unknown sponsor")
        values = {"updated": db.timestamp()}
        if name is not None:
            cleaned = sponsorship.clean_text(name, rules.max_name_length)
            if not cleaned:
                raise ValueError("A sponsor name is required")
            values["name"] = cleaned
        if url is not None:
            values["url"] = sponsorship.clean_url(url, rules)
        if statement is not None:
            values["statement"] = sponsorship.clean_text(statement, rules.max_statement_length)
        if tier is not None:
            record = _tier(config, tier)
            values["tier"] = record.id
            if priority is None:
                values["priority"] = record.priority
        if priority is not None:
            values["priority"] = int(priority)
        if clear_logo:
            values["logo_sha256"] = None
            values["logo_media_type"] = None
        if logo is not None:
            values["logo_media_type"] = sponsorship.sniff_logo(logo, rules)
            values["logo_sha256"] = db.save_object(store.root, logo)
        conn.execute(db.sponsors.update().where(db.sponsors.c.id == sponsor_id).values(**values))
        db.audit(conn, "sponsor_updated", sponsor_id=sponsor_id, fields=sorted(values))
    return sponsor_id


def approve(store, config, sponsor_id, *, payment_id=None, starts=None, expires=None):
    """Publish a placement. Requires a verified payment unless configuration waives it."""
    now = db.timestamp()
    with store.write() as conn:
        sponsor = conn.execute(store.lock(db.sponsors.select().where(db.sponsors.c.id == sponsor_id))).mappings().one_or_none()
        if not sponsor:
            raise ValueError("Unknown sponsor")
        tier = _tier(config, sponsor["tier"])
        if payment_id is None:
            payment_id = sponsor["payment_id"]
        if config.rules.require_verified_payment:
            if not payment_id:
                raise ValueError("A verified payment is required before publication")
            payment = conn.execute(db.sponsor_payments.select().where(
                db.sponsor_payments.c.id == payment_id)).mappings().one_or_none()
            if not payment or payment["state"] != "verified":
                raise ValueError("The linked payment is not verified")
            linked = conn.execute(select(db.sponsors.c.id).where(
                db.sponsors.c.payment_id == payment_id, db.sponsors.c.id != sponsor_id)).first()
            if linked:
                raise ValueError("That payment already activates another placement")
            if payment["tier"] != sponsor["tier"]:
                raise ValueError("Payment tier does not match the sponsor tier")
        start = float(starts) if starts is not None else (sponsor["starts"] or now)
        if expires is not None:
            end = float(expires)
        elif sponsor["expires"] is not None and sponsor["status"] == "published":
            end = sponsor["expires"]
        else:
            end = start + tier.duration_days * 86400 if tier.duration_days else None
        if end is not None and end <= start:
            raise ValueError("Placement expiry must follow its start")
        conn.execute(db.sponsors.update().where(db.sponsors.c.id == sponsor_id).values(
            status="published", starts=start, expires=end, payment_id=payment_id, updated=now))
        db.audit(conn, "sponsor_published", sponsor_id=sponsor_id, tier=tier.id,
                 payment_id=payment_id, expires=end)
    return sponsor_id


def set_status(store, config, sponsor_id, status):
    if status not in ("pending", "withdrawn", "expired"):
        raise ValueError("Unsupported sponsor status")
    with store.write() as conn:
        changed = conn.execute(db.sponsors.update().where(db.sponsors.c.id == sponsor_id).values(
            status=status, updated=db.timestamp())).rowcount
        if not changed:
            raise ValueError("Unknown sponsor")
        db.audit(conn, "sponsor_status_changed", sponsor_id=sponsor_id, status=status)


def remove(store, config, sponsor_id):
    with store.write() as conn:
        changed = conn.execute(db.sponsors.delete().where(db.sponsors.c.id == sponsor_id)).rowcount
        if not changed:
            raise ValueError("Unknown sponsor")
        db.audit(conn, "sponsor_removed", sponsor_id=sponsor_id)


def submit_payment(store, config, *, tier, method_id, txid, sponsor_name, url="", note=""):
    """Record a claimed payment. Recording is not proof; only verification is."""
    tier_record = _tier(config, tier)
    method = config.method(method_id)
    if method is None:
        raise ValueError("Unknown payment method")
    if not method.payable:
        raise ValueError("This payment method is not enabled")
    cleaned_txid = sponsorship.clean_text(txid, 128)
    if not sponsorship.TXID.match(cleaned_txid):
        raise ValueError("Transaction hash is not a valid identifier")
    name = sponsorship.clean_text(sponsor_name, config.rules.max_name_length)
    if not name:
        raise ValueError("A sponsor name is required")
    link = sponsorship.clean_url(url, config.rules) if url.strip() else ""
    quote = method.quote(tier_record)
    payment_id = db.identifier()
    now = db.timestamp()
    with store.write() as conn:
        existing = conn.execute(select(db.sponsor_payments.c.id).where(
            db.sponsor_payments.c.network == method.network,
            db.sponsor_payments.c.txid == cleaned_txid)).first()
        if existing:
            raise ValueError("This transaction has already been submitted")
        conn.execute(db.sponsor_payments.insert().values(
            id=payment_id, tier=tier_record.id, method=method.id, asset=method.asset,
            network=method.network, address=method.address,
            amount_expected=str(quote) if quote is not None else None,
            txid=cleaned_txid, sponsor_name=name, url=link,
            note=sponsorship.clean_text(note, 600), state="submitted", created=now))
        db.audit(conn, "sponsor_payment_submitted", payment_id=payment_id, tier=tier_record.id,
                 network=method.network)
    return payment_id


def verify(store, config, payment_id, observer=None):
    """Re-read a payment from the chain and record what was actually observed."""
    observer = observer or sponsorship.observe
    with store.write() as conn:
        payment = conn.execute(db.sponsor_payments.select().where(
            db.sponsor_payments.c.id == payment_id)).mappings().one_or_none()
    if not payment:
        raise ValueError("Unknown payment")
    if payment["state"] == "verified":
        raise ValueError("This payment is already verified")
    method = config.method(payment["method"])
    if method is None:
        raise ValueError("The configured payment method has been removed")
    if not method.payable:
        raise ValueError("This payment method is no longer enabled")
    expected = method.quote(_tier(config, payment["tier"]))
    try:
        observed = observer(method, payment["txid"])
        checks = sponsorship.compare(method, observed, expected, config.rules.amount_tolerance)
    except sponsorship.VerificationError as error:
        checks = {"status": "unverified", "error": str(error)}
    now = db.timestamp()
    state = "verified" if checks.get("status") == "verified" else "unverified"
    with store.write() as conn:
        conn.execute(db.sponsor_payments.update().where(db.sponsor_payments.c.id == payment_id).values(
            state=state, checks=checks, verified_at=now if state == "verified" else None))
        db.audit(conn, "sponsor_payment_checked", payment_id=payment_id, state=state)
    return {"payment_id": payment_id, "state": state, "checks": checks}


def reject_payment(store, config, payment_id):
    with store.write() as conn:
        changed = conn.execute(db.sponsor_payments.update().where(
            db.sponsor_payments.c.id == payment_id, db.sponsor_payments.c.state != "verified").values(
            state="rejected")).rowcount
        if not changed:
            raise ValueError("Unknown or already verified payment")
        db.audit(conn, "sponsor_payment_rejected", payment_id=payment_id)
