"""Sponsorship configuration, content rules, payment verification and admin flows."""

import asyncio
import json
import os
import uuid
from decimal import Decimal

import httpx
import pytest

from ltd import admin, sponsorship, sponsors, store
from ltd.api import create_app


@pytest.fixture
def network(tmp_path):
    pg = os.environ.get("LTD_TEST_DATABASE")
    if not pg:
        handle = store.Store("sqlite:///" + (tmp_path / "db.sqlite").as_posix(), tmp_path)
        handle.initialize()
        yield handle
        return
    schema = "t_" + uuid.uuid4().hex
    engine = store.engine_for(pg)
    with engine.begin() as conn:
        conn.exec_driver_sql(f"CREATE SCHEMA {schema}")
    separator = "&" if "?" in pg else "?"
    try:
        handle = store.Store(f"{pg}{separator}options=-csearch_path%3D{schema}", tmp_path)
        handle.initialize()
        yield handle
    finally:
        with engine.begin() as conn:
            conn.exec_driver_sql(f"DROP SCHEMA {schema} CASCADE")
        engine.dispose()


def payable_config(**changes):
    """The shipped configuration with one method made payable for the test."""
    raw = json.loads(sponsorship.DEFAULT_CONFIG.read_text(encoding="utf-8"))
    method = next(item for item in raw["payment_methods"] if item["id"] == "usdt-erc20")
    method.update(address="0x" + "ab" * 20, verified=True, enabled=True, rate_usd=1)
    method["explorer"]["endpoint"] = "https://example.invalid/rpc"
    for key, value in changes.items():
        method[key] = value
    return sponsorship.parse(raw)


def test_shipped_configuration_takes_no_payments():
    config = sponsorship.load(sponsorship.DEFAULT_CONFIG)
    assert config is not None
    assert config.github.startswith("https://github.com/")
    assert config.payable() == ()
    assert {tier.id for tier in config.tiers} == {"donor", "backer", "supporter", "sponsor", "lead-sponsor"}
    assert config.tier("backer").amount == Decimal(50)
    assert config.tier("lead-sponsor").amount == Decimal(5000)
    assert config.tier("donor").amount is None
    assert any("verified receiving address" in note for note in sponsorship.configuration_problems(config))


def test_configuration_is_validated():
    raw = json.loads(sponsorship.DEFAULT_CONFIG.read_text(encoding="utf-8"))
    for broken in ({**raw, "schema": 2}, {**raw, "tiers": []},
                   {**raw, "tiers": [{"id": "Bad Id"}]},
                   {**raw, "github": "http://example.org"}):
        with pytest.raises(sponsorship.ConfigError):
            sponsorship.parse(broken)
    insecure = json.loads(sponsorship.DEFAULT_CONFIG.read_text(encoding="utf-8"))
    insecure["payment_methods"][0]["explorer"]["endpoint"] = "http://example.org"
    with pytest.raises(sponsorship.ConfigError):
        sponsorship.parse(insecure)


def test_addresses_are_checked_per_chain():
    assert sponsorship.address_valid("evm", "0x" + "aB" * 20)
    assert not sponsorship.address_valid("evm", "0x1234")
    assert sponsorship.address_valid("tron", "TXLAQ63Xg1NAzckPwKHvzw7CSEmLMEqcdj")
    assert sponsorship.address_valid("bitcoin", "bc1qar0srrr7xfkvy5l643lydnw9re59gtzzwf5mdq")
    assert sponsorship.address_valid("bitcoin", "1BoatSLRHtKNngkdXEeobR76b53LETtpyT")
    assert sponsorship.address_valid("solana", "11111111111111111111111111111111")
    assert not sponsorship.address_valid("solana", "not-a-key")
    assert not sponsorship.address_valid("dogecoin", "D7Y55r5")


def test_quotes_follow_the_reference_rate():
    config = payable_config()
    method = config.method("usdt-erc20")
    assert method.payable
    assert method.quote(config.tier("backer")) == Decimal("50.000000")
    assert method.quote(config.tier("donor")) is None
    unrated = payable_config(rate_usd=None).method("usdt-erc20")
    assert unrated.quote(payable_config().tier("backer")) is None


def test_content_rules_strip_active_input():
    rules = sponsorship.load(sponsorship.DEFAULT_CONFIG).rules
    assert sponsorship.clean_text("  A\u202eb  ", 10) == "Ab"
    assert sponsorship.clean_text("x" * 500, 20) == "x" * 20
    for bad in ("javascript:alert(1)", "https://user:pw@example.org", "http://localhost/x", "/relative"):
        with pytest.raises(ValueError):
            sponsorship.clean_url(bad, rules)
    assert sponsorship.clean_url("https://example.org/logo", rules) == "https://example.org/logo"

    png = b"\x89PNG\r\n\x1a\n" + b"0" * 32
    assert sponsorship.sniff_logo(png, rules) == "image/png"
    with pytest.raises(ValueError):
        sponsorship.sniff_logo(b"<svg xmlns='http://www.w3.org/2000/svg'><script>alert(1)</script></svg>", rules)
    with pytest.raises(ValueError):
        sponsorship.sniff_logo(b"MZ\x90\x00", rules)
    with pytest.raises(ValueError):
        sponsorship.sniff_logo(png + b"0" * rules.max_logo_bytes, rules)
    assert sponsorship.sniff_logo(b"<svg xmlns='http://www.w3.org/2000/svg'></svg>", rules) == "image/svg+xml"


def test_comparison_requires_destination_amount_and_finality():
    config = payable_config()
    method = config.method("usdt-erc20")
    expected = method.quote(config.tier("backer"))

    def observed(**changes):
        base = dict(recipient=method.address, contract=method.contract, units=Decimal(50_000_000),
                    decimals=6, confirmations=20, finalized=True, block=1)
        base.update(changes)
        return sponsorship.Observed(**base)

    assert sponsorship.compare(method, observed(), expected, 0.02)["status"] == "verified"

    wrong_destination = sponsorship.compare(method, observed(recipient="0x" + "cd" * 20), expected, 0.02)
    assert wrong_destination["destination"] == "mismatch"
    assert wrong_destination["status"] == "unverified"

    short = sponsorship.compare(method, observed(units=Decimal(10_000_000)), expected, 0.02)
    assert short["amount"] == "below"
    assert short["status"] == "unverified"

    pending = sponsorship.compare(method, observed(confirmations=1), expected, 0.02)
    assert pending["finality"] == "pending"
    assert pending["status"] == "unverified"

    wrong_token = sponsorship.compare(method, observed(contract="0x" + "ee" * 20), expected, 0.02)
    assert wrong_token["contract"] == "mismatch"
    assert wrong_token["status"] == "unverified"

    donor = sponsorship.compare(method, observed(units=Decimal(1)), None, 0.02)
    assert donor["amount"] == "unspecified"
    assert donor["status"] == "verified"


def test_provider_errors_do_not_verify():
    config = payable_config()
    with pytest.raises(sponsorship.VerificationError):
        sponsorship.observe(config.method("usdt-erc20"), "not-a-hash")
    with pytest.raises(sponsorship.VerificationError):
        sponsorship.observe(config.method("usdt-erc20"), "a" * 64)  # no network in tests


def test_placement_requires_verified_payment_and_approval(network):
    config = payable_config()
    sponsor_id = sponsors.create(network, config, name="Example Labs", url="https://example.org",
                                 tier="backer", logo=b"\x89PNG\r\n\x1a\n" + b"0" * 40)
    with network.engine.connect() as conn:
        assert sponsors.published(conn, config) == []
        assert sponsors.band(conn, config) == []
    with pytest.raises(ValueError):
        sponsors.approve(network, config, sponsor_id)

    with pytest.raises(ValueError):
        sponsors.submit_payment(network, config, tier="backer", method_id="usdt-erc20",
                                txid="short", sponsor_name="Example Labs")
    with pytest.raises(ValueError):
        sponsors.submit_payment(network, config, tier="backer", method_id="btc",
                                txid="b" * 64, sponsor_name="Example Labs")

    txid = "c" * 64
    payment_id = sponsors.submit_payment(network, config, tier="backer", method_id="usdt-erc20",
                                         txid=txid, sponsor_name="Example Labs", url="https://example.org")
    with pytest.raises(ValueError):
        sponsors.submit_payment(network, config, tier="backer", method_id="usdt-erc20",
                                txid=txid, sponsor_name="Duplicate")

    method = config.method("usdt-erc20")

    def observer(selected, claimed):
        assert selected.id == method.id and claimed == txid
        return sponsorship.Observed(recipient=method.address, contract=method.contract,
                                    units=Decimal(50_000_000), decimals=6, confirmations=20,
                                    finalized=True, block=1)

    result = sponsors.verify(network, config, payment_id, observer=observer)
    assert result["state"] == "verified"

    sponsors.approve(network, config, sponsor_id, payment_id=payment_id)
    with network.engine.connect() as conn:
        band = sponsors.band(conn, config)
        assert [item["name"] for item in band] == ["Example Labs"]
        assert band[0]["has_logo"] is True

    other = sponsors.create(network, config, name="Second", url="https://second.example", tier="backer")
    with pytest.raises(ValueError):
        sponsors.approve(network, config, other, payment_id=payment_id)

    with pytest.raises(ValueError):
        sponsors.verify(network, config, payment_id, observer=observer)


def test_expiry_removes_placements(network):
    config = payable_config()
    sponsor_id = sponsors.create(network, config, name="Short Term", url="https://example.org", tier="supporter")
    # Waive the payment requirement only for this expiry check.
    waived = sponsorship.parse({**json.loads(sponsorship.DEFAULT_CONFIG.read_text(encoding="utf-8")),
                                "rules": {"require_verified_payment": False}})
    sponsors.approve(network, waived, sponsor_id)
    with network.engine.connect() as conn:
        assert len(sponsors.published(conn, waived)) == 1
        assert sponsors.published(conn, waived, now=store.timestamp() + 400 * 86400) == []
    assert sponsors.expire(network, waived, now=store.timestamp() + 400 * 86400) == [sponsor_id]
    with network.engine.connect() as conn:
        assert sponsors.published(conn, waived) == []


def test_public_pages_and_github_presence(network):
    asyncio.run(render_pages(network))


async def render_pages(network):
    application = create_app(network)
    async with application.router.lifespan_context(application):
        transport = httpx.ASGITransport(app=application)
        async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
            home = await client.get("/")
            assert home.status_code == 200
            assert "Made possible by" in home.text
            assert "Become a sponsor" in home.text
            assert 'href="/support"' in home.text
            assert "https://github.com/" in home.text
            assert "sponsor-band" in home.text

            support = await client.get("/support")
            assert support.status_code == 200
            for phrase in ("What sponsorship pays for", "Tiers", "Backer", "Lead Sponsor",
                           "Payments are not open", "not authorship"):
                assert phrase in support.text
            assert "bc1" not in support.text and "0x" not in support.text

            directory = await client.get("/sponsors")
            assert directory.status_code == 200
            assert "No sponsor placements are published yet" in directory.text

            assert (await client.get("/sponsors/missing/logo")).status_code == 404
            # Payments are closed, so a submission must not be recorded.
            blocked = await client.post("/support/payment", data={
                "tier": "backer", "method": "usdt-erc20", "txid": "d" * 64, "name": "Nobody"})
            assert blocked.status_code == 303
            assert blocked.headers["location"].endswith("error=payments_disabled")


def test_admin_surface_is_closed_without_token(network, monkeypatch):
    monkeypatch.delenv("LTD_ADMIN_TOKEN", raising=False)
    asyncio.run(admin_without_token(network))


async def admin_without_token(network):
    application = create_app(network)
    async with application.router.lifespan_context(application):
        transport = httpx.ASGITransport(app=application)
        async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
            response = await client.get("/admin")
            assert response.status_code == 503
            assert "LTD_ADMIN_TOKEN" in response.text
            assert (await client.post("/admin/sponsors", data={"name": "x"})).status_code == 303
            with network.engine.connect() as conn:
                assert conn.execute(store.sponsors.select()).first() is None


def test_admin_publishes_a_verified_sponsor(network, monkeypatch, tmp_path):
    token = "t" * 40
    monkeypatch.setenv("LTD_ADMIN_TOKEN", token)
    asyncio.run(admin_flow(network, token))


async def admin_flow(network, token):
    application = create_app(network)
    async with application.router.lifespan_context(application):
        config = payable_config()
        application.state.sponsorship = config
        transport = httpx.ASGITransport(app=application)
        async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
            assert (await client.get("/admin")).status_code == 401
            bad = await client.post("/admin/session", data={"token": "x" * 40})
            assert bad.status_code == 303 and "error=credential" in bad.headers["location"]
            good = await client.post("/admin/session", data={"token": token})
            assert good.status_code == 303
            assert "ltd_admin" in client.cookies

            listing = await client.get("/admin")
            assert listing.status_code == 200
            assert "Payment submissions" in listing.text

            created = await client.post("/admin/sponsors", data={
                "name": "Example Labs", "url": "https://example.org", "tier": "backer", "statement": "Hello"})
            assert created.status_code == 303 and "notice=created" in created.headers["location"]
            with network.engine.connect() as conn:
                sponsor_id = conn.execute(store.sponsors.select()).mappings().one()["id"]

            # A javascript: URL must be refused by the same-origin sanitizer.
            rejected = await client.post(f"/admin/sponsors/{sponsor_id}", data={
                "name": "Example Labs", "url": "javascript:alert(1)", "tier": "backer"})
            assert "error=" in rejected.headers["location"]

            logo = await client.post(f"/admin/sponsors/{sponsor_id}/logo",
                                     content=b"\x89PNG\r\n\x1a\n" + b"0" * 40,
                                     headers={"Content-Type": "image/png"})
            assert logo.status_code == 200
            served = await client.get(f"/sponsors/{sponsor_id}/logo")
            assert served.status_code == 200
            assert served.headers["content-type"] == "image/png"
            assert "sandbox" in served.headers["content-security-policy"]

            refused = await client.post(f"/admin/sponsors/{sponsor_id}/approve", data={})
            assert "error=" in refused.headers["location"]

            txid = "e" * 64
            payment_id = sponsors.submit_payment(network, config, tier="backer", method_id="usdt-erc20",
                                                 txid=txid, sponsor_name="Example Labs")
            method = config.method("usdt-erc20")
            sponsors.verify(network, config, payment_id, observer=lambda m, t: sponsorship.Observed(
                recipient=method.address, contract=method.contract, units=Decimal(50_000_000),
                decimals=6, confirmations=20, finalized=True, block=1))

            published = await client.post(f"/admin/sponsors/{sponsor_id}/approve",
                                          data={"payment_id": payment_id})
            assert "notice=published" in published.headers["location"]

            home = await client.get("/")
            assert "Example Labs" in home.text
            directory = await client.get("/sponsors")
            assert "Example Labs" in directory.text

            # Cross-origin form posts are refused.
            cross = await client.post("/admin/expire", headers={"Origin": "https://evil.example"})
            assert "error=origin" in cross.headers["location"]

            out = await client.post("/admin/session/delete")
            assert out.status_code == 303
            assert (await client.get("/admin")).status_code == 401


def test_admin_cookie_is_not_the_token(network, monkeypatch):
    token = "k" * 40
    monkeypatch.setenv("LTD_ADMIN_TOKEN", token)
    assert admin.session_value(token) != token
    assert len(admin.session_value(token)) == 64


def test_preview_marks_are_opt_in_and_labelled(network):
    asyncio.run(preview_pages(network))


async def preview_pages(network):
    marks, notice = sponsorship.preview_marks()
    assert len(marks) == 5
    assert "do not exist" in notice
    for mark in marks:
        assert mark["logo"].endswith(".svg")
        assert (sponsorship.BASE / "static" / "preview-sponsors" / mark["logo"]).is_file()

    raw = json.loads(sponsorship.DEFAULT_CONFIG.read_text(encoding="utf-8"))
    application = create_app(network)
    async with application.router.lifespan_context(application):
        transport = httpx.ASGITransport(app=application)
        async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
            # Off by default: no placeholder may appear as a sponsor.
            home = await client.get("/")
            assert "Meridian Optics" not in home.text
            assert "preview-chip" not in home.text

            application.state.sponsorship = sponsorship.parse({**raw, "preview": True})
            enabled = await client.get("/")
            assert "Meridian Optics" in enabled.text
            assert "preview-chip" in enabled.text
            assert "do not exist" in enabled.text
            assert "not a sponsor" in enabled.text
            # Placeholder marks are inert: no external link is invented for them.
            assert 'href="https://meridian' not in enabled.text.lower()

            logo = await client.get("/static/preview-sponsors/meridian-optics.svg")
            assert logo.status_code == 200
            assert logo.headers["content-type"].startswith("image/svg")


def test_a_real_placement_suppresses_the_preview(network):
    raw = json.loads(sponsorship.DEFAULT_CONFIG.read_text(encoding="utf-8"))
    waived = sponsorship.parse({**raw, "preview": True, "rules": {"require_verified_payment": False}})
    sponsor_id = sponsors.create(network, waived, name="Real Sponsor", url="https://real.example", tier="backer")
    sponsors.approve(network, waived, sponsor_id)
    asyncio.run(real_replaces_preview(network, waived))


async def real_replaces_preview(network, waived):
    application = create_app(network)
    async with application.router.lifespan_context(application):
        application.state.sponsorship = waived
        transport = httpx.ASGITransport(app=application)
        async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
            home = await client.get("/")
            assert "Real Sponsor" in home.text
            assert "Meridian Optics" not in home.text
            assert "preview-chip" not in home.text


def test_expired_placement_never_renders(network):
    waived = sponsorship.parse({**json.loads(sponsorship.DEFAULT_CONFIG.read_text(encoding="utf-8")),
                                "rules": {"require_verified_payment": False}})
    sponsor_id = sponsors.create(network, waived, name="Gone", url="https://example.org", tier="backer")
    sponsors.approve(network, waived, sponsor_id, starts=store.timestamp() - 10, expires=store.timestamp() - 5)
    with network.engine.connect() as conn:
        assert sponsors.published(conn, waived) == []
        assert sponsors.band(conn, waived) == []
