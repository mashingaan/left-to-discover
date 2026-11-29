"""Sponsorship configuration, content rules, payment verification and admin flows."""

import asyncio
import json
import os
import uuid
from dataclasses import replace
from decimal import Decimal
from io import BytesIO

import httpx
import pytest
from PIL import Image

from ltd import admin, sponsor_chains, sponsorship, sponsors, store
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
    raw.update(terms_url="https://example.org/terms", privacy_url="https://example.org/privacy",
               contact_url="https://example.org/contact")
    method = next(item for item in raw["payment_methods"] if item["id"] == "usdt-erc20")
    method.update(address="0x" + "ab" * 20, verified=True, enabled=True, rate_usd=1)
    method["explorer"]["endpoint"] = "https://example.invalid/rpc"
    for key, value in changes.items():
        method[key] = value
    return sponsorship.parse(raw)


def png_logo():
    data = BytesIO()
    Image.new("RGB", (24, 12), "black").save(data, format="PNG")
    return data.getvalue()


def test_shipped_configuration_takes_no_payments():
    config = sponsorship.load(sponsorship.DEFAULT_CONFIG)
    assert config is not None
    assert config.github.startswith("https://github.com/")
    assert config.payable() == ()
    assert len(config.methods) == 21
    assert len({method.network for method in config.methods}) == 10
    assert all(not method.address and not method.verified and not method.enabled for method in config.methods)
    assert config.method("usdt-trc20").contract == "TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t"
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

    png = png_logo()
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

    pending = sponsorship.compare(method, observed(confirmations=1, finalized=False), expected, 0.02)
    assert pending["finality"] == "pending"
    assert pending["status"] == "unverified"

    wrong_token = sponsorship.compare(method, observed(contract="0x" + "ee" * 20), expected, 0.02)
    assert wrong_token["contract"] == "mismatch"
    assert wrong_token["status"] == "unverified"

    donor = sponsorship.compare(method, observed(units=Decimal(1)), None, 0.02)
    assert donor["amount"] == "unspecified"
    assert donor["status"] == "verified"


def test_provider_errors_do_not_verify(monkeypatch):
    config = payable_config()
    with pytest.raises(sponsorship.VerificationError):
        sponsorship.observe(config.method("usdt-erc20"), "not-a-hash")
    def unavailable(*args, **kwargs):
        raise sponsorship.VerificationError("The blockchain provider is unavailable")

    monkeypatch.setattr(sponsor_chains.ChainClient, "request", unavailable)
    with pytest.raises(sponsorship.VerificationError, match="unavailable"):
        sponsorship.observe(config.method("usdt-erc20"), "a" * 64)


@pytest.fixture
def evm_provider(monkeypatch):
    state = {"chain": "0x1", "final": "0x20", "quantity": 50_000_000,
             "asset": None, "recipient": None, "block": "canonical", "status": "0x1"}

    def rpc(client, method, *params):
        config = payable_config().method("usdt-erc20")
        if method == "eth_chainId":
            return state["chain"]
        if method == "eth_getTransactionReceipt":
            recipient = state["recipient"] if state["recipient"] is not None else config.address[2:]
            return {"status": state["status"], "transactionHash": params[0], "blockNumber": "0x10",
                    "blockHash": "canonical", "logs": [
                        {"address": state["asset"] or config.contract,
                         "topics": [sponsor_chains.TRANSFER_TOPIC, "0x" + "e" * 64, "0x" + recipient.zfill(64)],
                         "data": "0x" + format(state["quantity"], "064x")}]}
        if method == "eth_getBlockByNumber":
            return {"hash": state["block"], "number": state["final"] if params[0] == "finalized" else "0x10"}
        if method == "eth_getTransactionByHash":
            return {"hash": params[0], "blockHash": "canonical", "to": config.address,
                    "from": "0x" + "ee" * 20, "value": hex(state["quantity"])}
        raise AssertionError(method)

    monkeypatch.setattr(sponsor_chains.ChainClient, "rpc", rpc)
    return state


@pytest.mark.parametrize(("field", "value", "message"), [
    ("chain", "0x2105", "wrong network"),
    ("final", "0xf", "not finalized"),
    ("asset", "0x" + "b" * 40, "No funds"),
    ("recipient", "d" * 40, "No funds"),
    ("block", "replaced", "canonical"),
    ("status", "0x0", "No successful"),
])
def test_evm_refuses_invalid_records(evm_provider, field, value, message):
    evm_provider[field] = value
    with pytest.raises(sponsorship.VerificationError, match=message):
        sponsorship.observe(payable_config().method("usdt-erc20"), "e" * 64)


def test_base_native_payment_uses_base_chain_id(evm_provider):
    config = sponsorship.load(sponsorship.DEFAULT_CONFIG)
    method = config.method("eth-base")
    address = payable_config().method("usdt-erc20").address
    evm_provider["chain"] = hex(method.chain_id)
    observed = sponsorship.observe(replace(method, address=address), "e" * 64)
    assert observed.recipient == address and observed.units == 50_000_000 and observed.finalized


def test_bitcoin_requires_canonical_output_and_confirmations(monkeypatch):
    method = sponsorship.load(sponsorship.DEFAULT_CONFIG).method("btc")
    address = "1BoatSLRHtKNngkdXEeobR76b53LETtpyT"
    method = replace(method, address=address)
    txid = "b" * 64
    responses = {
        "/block-height/0": sponsor_chains.BTC_GENESIS,
        "/block-height/150": "block",
        "/blocks/tip/height": "155",
        "/tx/" + txid: {"txid": txid, "status": {"confirmed": True, "block_height": 150, "block_hash": "block"},
                       "vin": [{"prevout": {"scriptpubkey_address": "other"}}],
                       "vout": [{"scriptpubkey_address": address, "value": 120_000},
                                {"scriptpubkey_address": "other", "value": 20_000}]},
    }
    monkeypatch.setattr(sponsor_chains.ChainClient, "request", lambda self, path, **kw: responses[path])
    assert sponsorship.observe(method, txid).units == 120_000
    responses["/block-height/150"] = "reorganized"
    with pytest.raises(sponsorship.VerificationError, match="canonical"):
        sponsorship.observe(method, txid)


def test_solana_usdc_requires_finalized_token_credit(monkeypatch):
    method = sponsorship.load(sponsorship.DEFAULT_CONFIG).method("usdc-solana")
    address = "11111111111111111111111111111111"
    method = replace(method, address=address)
    signature = "1" * 64
    credit = {"owner": address, "mint": method.contract, "programId": sponsor_chains.SPL_TOKEN,
              "uiTokenAmount": {"amount": "50000000", "decimals": 6}}

    def rpc(self, name, *params):
        if name == "getGenesisHash":
            return sponsor_chains.SOL_GENESIS
        assert params[0] == signature and params[1]["commitment"] == "finalized"
        return {"slot": 123, "transaction": {"signatures": [signature]},
                "meta": {"err": None, "preTokenBalances": [], "postTokenBalances": [credit]}}

    monkeypatch.setattr(sponsor_chains.ChainClient, "rpc", rpc)
    assert sponsorship.observe(method, signature).units == 50_000_000
    credit["mint"] = "unrelated"
    with pytest.raises(sponsorship.VerificationError, match="No funds"):
        sponsorship.observe(method, signature)


def test_tron_usdt_uses_solidified_receipt_and_issuer_contract(monkeypatch):
    method = sponsorship.load(sponsorship.DEFAULT_CONFIG).method("usdt-trc20")
    address = "TXLAQ63Xg1NAzckPwKHvzw7CSEmLMEqcdj"
    method = replace(method, address=address)
    txid = "c" * 64
    entry = {"address": sponsor_chains.tron_hex(method.contract)[2:],
             "topics": [sponsor_chains.TRANSFER_TOPIC[2:], "b" * 64,
                        sponsor_chains.tron_hex(address)[2:].zfill(64)],
             "data": format(50_000_000, "064x")}
    response = {"id": txid, "blockNumber": 2, "receipt": {"result": "SUCCESS"}, "log": [entry]}

    def request(self, path, payload):
        if path == "/walletsolidity/getblockbynum":
            return {"blockID": sponsor_chains.TRON_GENESIS}
        assert path == "/walletsolidity/gettransactioninfobyid" and payload == {"value": txid}
        return response

    monkeypatch.setattr(sponsor_chains.ChainClient, "request", request)
    assert sponsorship.observe(method, txid).units == 50_000_000
    response["receipt"]["result"] = "REVERT"
    with pytest.raises(sponsorship.VerificationError, match="failed"):
        sponsorship.observe(method, txid)


def test_placement_requires_verified_payment_and_approval(network):
    config = payable_config()
    sponsor_id = sponsors.create(network, config, name="Example Labs", url="https://example.org",
                                 tier="backer", logo=png_logo())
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
        assert selected.id == method.id and claimed == "0x" + txid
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
    sponsors.remove(network, config, sponsor_id)
    with pytest.raises(ValueError, match="already activates"):
        sponsors.approve(network, config, other, payment_id=payment_id)


def test_expiry_removes_placements(network):
    config = payable_config()
    sponsor_id = sponsors.create(network, config, name="Short Term", url="https://example.org", tier="supporter")
    method = config.method("usdt-erc20")
    payment_id = sponsors.submit_payment(network, config, tier="supporter", method_id=method.id,
                                         txid="f" * 64, sponsor_name="Short Term")
    sponsors.verify(network, config, payment_id, observer=lambda *_: sponsorship.Observed(
        method.address, method.contract, Decimal(200_000_000), 6, 20, True, 1))
    now = store.timestamp()
    sponsors.approve(network, config, sponsor_id, payment_id=payment_id, starts=now + 60, expires=now + 120)
    with network.engine.connect() as conn:
        assert sponsors.published(conn, config, now=now) == []
        assert len(sponsors.published(conn, config, now=now + 90)) == 1
        assert sponsors.published(conn, config, now=now + 121) == []
    assert sponsors.expire(network, config, now=now + 121) == [sponsor_id]
    with network.engine.connect() as conn:
        assert sponsors.published(conn, config) == []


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


def test_admin_publishes_a_verified_sponsor(network, monkeypatch, evm_provider):
    token = "t" * 40
    monkeypatch.setenv("LTD_ADMIN_TOKEN", token)
    asyncio.run(admin_flow(network, token))


async def admin_flow(network, token):
    application = create_app(network)
    async with application.router.lifespan_context(application):
        config = payable_config()
        application.state.sponsorship = config
        transport = httpx.ASGITransport(app=application)
        async with httpx.AsyncClient(transport=transport, base_url="http://localhost",
                                     headers={"Origin": "http://localhost"}) as client:
            assert (await client.get("/admin")).status_code == 401
            assert "error=origin" in (await client.post("/admin/session", data={"token": token},
                                                        headers={"Origin": "null"})).headers["location"]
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
                                     content=png_logo(),
                                     headers={"Content-Type": "image/png"})
            assert logo.status_code == 200
            assert (await client.get(f"/sponsors/{sponsor_id}/logo")).status_code == 404

            refused = await client.post(f"/admin/sponsors/{sponsor_id}/approve", data={})
            assert "error=" in refused.headers["location"]

            txid = "e" * 64
            submission = await client.post("/support/payment", data={
                "tier": "backer", "method": "usdt-erc20", "txid": txid, "name": "Example Labs"})
            assert submission.status_code == 303 and "submitted=" in submission.headers["location"]
            payment_id = submission.headers["location"].split("submitted=")[1]
            assert "error=" in (await client.post(f"/admin/sponsors/{sponsor_id}/approve",
                                                 data={"payment_id": payment_id})).headers["location"]
            checked = await client.post(f"/admin/payments/{payment_id}/verify")
            assert "notice=checked" in checked.headers["location"]
            with network.engine.connect() as conn:
                assert store.row(conn, store.sponsor_payments, payment_id)["state"] == "verified"

            published = await client.post(f"/admin/sponsors/{sponsor_id}/approve",
                                          data={"payment_id": payment_id})
            assert "notice=published" in published.headers["location"]
            assert (await client.get(published.headers["location"])).status_code == 200
            served = await client.get(f"/sponsors/{sponsor_id}/logo")
            assert served.status_code == 200
            assert served.headers["content-type"] == "image/png"
            assert "sandbox" in served.headers["content-security-policy"]
            assert served.headers["cache-control"] == "no-store"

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
    expires, signature = admin.session_value(token).split(".")
    assert int(expires) > store.timestamp()
    assert len(signature) == 64
    assert admin.session_value(token, 1) != admin.session_value(token, 2)


def test_payment_and_admin_approval_cannot_be_waived():
    raw = json.loads(sponsorship.DEFAULT_CONFIG.read_text(encoding="utf-8"))
    for field in ("require_verified_payment", "require_admin_approval"):
        raw["rules"] = {field: False}
        with pytest.raises(sponsorship.ConfigError):
            sponsorship.parse(raw)


def test_payment_qr_is_inline_svg(network):
    pytest.importorskip("segno")

    async def render():
        application = create_app(network)
        async with application.router.lifespan_context(application):
            application.state.sponsorship = payable_config()
            transport = httpx.ASGITransport(app=application)
            async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
                page = await client.get("/support")
                assert 'class="payment-qr"' in page.text
                assert "<svg " in page.text and "&lt;svg " not in page.text

    asyncio.run(render())
