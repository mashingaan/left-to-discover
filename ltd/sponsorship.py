"""Sponsorship configuration, sponsor content rules and payment verification.

Sponsorship is deliberately separate from the research protocol: nothing in this
module can influence task allocation, verification or discovery attribution.
Payment details are only ever published when the operator has supplied an
address and marked it verified in configuration.
"""

from __future__ import annotations

import ipaddress
import json
import os
import re
import time
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from io import BytesIO
from pathlib import Path
from urllib.parse import urlsplit
from xml.etree import ElementTree

from . import sponsor_chains

BASE = Path(__file__).parent
DEFAULT_CONFIG = BASE / "data" / "sponsorship.json"

EVM_ADDRESS = re.compile(r"^0x[0-9a-fA-F]{40}$")
SOLANA_ADDRESS = re.compile(r"^[1-9A-HJ-NP-Za-km-z]{32,44}$")
BITCOIN_ADDRESS = re.compile(r"^(?:bc1[02-9ac-hj-np-z]{11,71}|[13][a-km-zA-HJ-NP-Z1-9]{25,34})$")
SLUG = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}$")


class ConfigError(ValueError):
    """Sponsorship configuration is unusable; the site must not guess."""


@dataclass(frozen=True)
class Tier:
    id: str
    name: str
    amount: Decimal | None
    cadence: str
    duration_days: int
    summary: str
    benefits: tuple[str, ...]
    slot: str
    logo_px: int
    priority: int


@dataclass(frozen=True)
class Method:
    id: str
    asset: str
    network: str
    chain: str
    contract: str | None
    decimals: int
    address: str
    verified: bool
    enabled: bool
    rate_usd: Decimal | None
    rate_updated: str | None
    min_confirmations: int
    provider: str
    endpoint: str
    chain_id: int | None

    @property
    def payable(self) -> bool:
        return (self.enabled and self.verified and address_valid(self.chain, self.address)
                and self.rate_usd is not None and self.rate_usd > 0 and bool(self.endpoint))

    def quote(self, tier):
        """Return the expected amount in this asset for a tier, or None if unquotable."""
        if tier.amount is None:
            return None
        if self.rate_usd is None or self.rate_usd <= 0:
            return None
        return (tier.amount / self.rate_usd).quantize(Decimal(1).scaleb(-self.decimals))


@dataclass(frozen=True)
class Rules:
    require_verified_payment: bool
    require_admin_approval: bool
    amount_tolerance: float
    band_limit: int
    band_min_logo_px: int
    max_logo_bytes: int
    max_logo_dimension: int
    logo_media_types: tuple[str, ...]
    max_name_length: int
    max_url_length: int
    max_statement_length: int
    expire_grace_hours: int
    monochrome_logos: bool


@dataclass(frozen=True)
class Config:
    schema: int
    github: str
    currency: str
    tiers: tuple[Tier, ...]
    methods: tuple[Method, ...]
    rules: Rules
    funding: tuple[str, ...]
    terms_url: str
    privacy_url: str
    contact_url: str

    def tier(self, tier_id):
        return next((item for item in self.tiers if item.id == tier_id), None)

    def method(self, method_id):
        return next((item for item in self.methods if item.id == method_id), None)

    def payable(self):
        return tuple(item for item in self.methods if item.payable) if self.payment_policy_ready else ()

    @property
    def payment_policy_ready(self):
        return bool(self.terms_url and self.privacy_url and self.contact_url)

    def ordered_tiers(self):
        return sorted(self.tiers, key=lambda item: item.priority)


def address_valid(chain, address):
    if not address:
        return False
    if chain == "evm":
        return bool(EVM_ADDRESS.match(address))
    if chain == "tron":
        try:
            sponsor_chains.tron_hex(address)
        except VerificationError:
            return False
        return True
    if chain == "solana":
        return bool(SOLANA_ADDRESS.fullmatch(address)) and len(sponsor_chains.decode_base58(address)) == 32
    if chain == "bitcoin":
        return bool(BITCOIN_ADDRESS.match(address))
    return False


def _https(value, field):
    parts = urlsplit(str(value))
    if parts.scheme != "https" or not parts.hostname or parts.username or parts.password:
        raise ConfigError(f"{field} must be an absolute https URL")
    return str(value).rstrip("/")


def _decimal(value, field):
    if value is None:
        return None
    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError):
        raise ConfigError(f"{field} is not a decimal amount") from None
    if result < 0 or not result.is_finite():
        raise ConfigError(f"{field} must be a non-negative amount")
    return result


def parse(raw):
    if not isinstance(raw, dict) or raw.get("schema") != 1:
        raise ConfigError("Unsupported sponsorship configuration schema")
    rules_raw = raw.get("rules") or {}
    if not isinstance(rules_raw, dict):
        raise ConfigError("rules must be an object")
    media = rules_raw.get("logo_media_types") or ["image/png"]
    rules = Rules(
        require_verified_payment=bool(rules_raw.get("require_verified_payment", True)),
        require_admin_approval=bool(rules_raw.get("require_admin_approval", True)),
        amount_tolerance=float(rules_raw.get("amount_tolerance", 0.02)),
        band_limit=int(rules_raw.get("band_limit", 6)),
        band_min_logo_px=int(rules_raw.get("band_min_logo_px", 72)),
        max_logo_bytes=int(rules_raw.get("max_logo_bytes", 262144)),
        max_logo_dimension=int(rules_raw.get("max_logo_dimension", 1024)),
        logo_media_types=tuple(media),
        max_name_length=int(rules_raw.get("max_name_length", 80)),
        max_url_length=int(rules_raw.get("max_url_length", 300)),
        max_statement_length=int(rules_raw.get("max_statement_length", 200)),
        expire_grace_hours=int(rules_raw.get("expire_grace_hours", 0)),
        monochrome_logos=bool(rules_raw.get("monochrome_logos", True)),
    )
    if not 0 <= rules.amount_tolerance < 1:
        raise ConfigError("amount_tolerance must be between 0 and 1")
    if not rules.require_verified_payment or not rules.require_admin_approval:
        raise ConfigError("Public placements require payment verification and administrator approval")

    tiers = []
    for index, item in enumerate(raw.get("tiers") or ()):
        if not isinstance(item, dict) or not SLUG.match(str(item.get("id", ""))):
            raise ConfigError(f"tiers[{index}] requires a lowercase id")
        placement = item.get("placement") or {}
        tiers.append(Tier(
            id=item["id"],
            name=str(item.get("name") or item["id"]).strip()[:60],
            amount=_decimal(item.get("amount"), f"tiers[{index}].amount"),
            cadence=str(item.get("cadence") or "one-time"),
            duration_days=max(0, int(item.get("duration_days", 365))),
            summary=str(item.get("summary") or "").strip(),
            benefits=tuple(str(note) for note in item.get("benefits") or ()),
            slot=str(placement.get("slot") or "directory"),
            logo_px=max(0, int(placement.get("logo_px", 0))),
            priority=int(placement.get("priority", 50)),
        ))
    if not tiers:
        raise ConfigError("At least one sponsorship tier is required")
    if len({item.id for item in tiers}) != len(tiers):
        raise ConfigError("Tier ids must be unique")

    methods = []
    providers = {"evm": "evm-rpc", "tron": "tron-solidity", "solana": "solana-rpc", "bitcoin": "blockstream"}
    for index, item in enumerate(raw.get("payment_methods") or ()):
        if not isinstance(item, dict) or not SLUG.match(str(item.get("id", ""))):
            raise ConfigError(f"payment_methods[{index}] requires a lowercase id")
        chain = str(item.get("chain") or "")
        if chain not in ("evm", "tron", "solana", "bitcoin"):
            raise ConfigError(f"payment_methods[{index}] has an unsupported chain")
        explorer = item.get("explorer") or {}
        chain_id = item.get("chain_id")
        if chain == "evm" and (not isinstance(chain_id, int) or isinstance(chain_id, bool) or chain_id < 1):
            raise ConfigError(f"payment_methods[{index}] requires a positive EVM chain_id")
        if explorer.get("provider") != providers[chain]:
            raise ConfigError(f"payment_methods[{index}] must use the provider for its chain")
        if item.get("contract") and not address_valid(chain, str(item["contract"])):
            raise ConfigError(f"payment_methods[{index}] has an invalid token contract")
        methods.append(Method(
            id=item["id"],
            asset=str(item.get("asset") or "").strip().upper()[:12],
            network=str(item.get("network") or "").strip()[:40],
            chain=chain,
            contract=(str(item["contract"]).strip() if item.get("contract") else None),
            decimals=max(0, min(18, int(item.get("decimals", 8)))),
            address=str(item.get("address") or "").strip(),
            verified=item.get("verified") is True,
            enabled=item.get("enabled") is True,
            rate_usd=_decimal(item.get("rate_usd"), f"payment_methods[{index}].rate_usd"),
            rate_updated=(str(item["rate_updated"])[:32] if item.get("rate_updated") else None),
            min_confirmations=max(0, int(item.get("min_confirmations", 1))),
            provider=str(explorer.get("provider") or ""),
            endpoint=_https(explorer.get("endpoint") or "", f"payment_methods[{index}].explorer.endpoint")
            if explorer.get("endpoint") else "",
            chain_id=chain_id,
        ))
    if len({item.id for item in methods}) != len(methods):
        raise ConfigError("Payment method ids must be unique")
    network_ids = {}
    for method in methods:
        chain_key = (method.chain, method.chain_id)
        if network_ids.setdefault(chain_key, method.network) != method.network:
            raise ConfigError("Use one network name per blockchain to enforce transaction uniqueness")

    return Config(
        schema=1,
        github=_https(raw.get("github") or "", "github") if raw.get("github") else "",
        currency=str(raw.get("currency") or "USD")[:8],
        tiers=tuple(tiers),
        methods=tuple(methods),
        rules=rules,
        funding=tuple(str(note) for note in raw.get("funding") or ()),
        terms_url=_https(raw["terms_url"], "terms_url") if raw.get("terms_url") else "",
        privacy_url=_https(raw["privacy_url"], "privacy_url") if raw.get("privacy_url") else "",
        contact_url=_https(raw["contact_url"], "contact_url") if raw.get("contact_url") else "",
    )


def load(path=None):
    """Load and validate sponsorship configuration. Absent configuration is not an error."""
    candidate = Path(path or os.environ.get("LTD_SPONSORSHIP_CONFIG") or DEFAULT_CONFIG)
    if not candidate.is_file():
        return None
    try:
        raw = json.loads(candidate.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise ConfigError(f"Sponsorship configuration is unreadable ({type(error).__name__})") from None
    return parse(raw)


def configuration_problems(config):
    """Operator-facing warnings about a configuration that renders but cannot take payments."""
    if config is None:
        return ["No sponsorship configuration file was found."]
    problems = []
    if not config.github:
        problems.append("No GitHub repository URL is configured.")
    if not any(method.payable for method in config.methods):
        problems.append("No payment method has an operator-verified receiving address.")
    elif not config.payment_policy_ready:
        problems.append("Set the operator’s payment terms, privacy notice and contact URLs before opening payments.")
    for method in config.methods:
        if method.enabled and not method.payable:
            problems.append(f"{method.asset} on {method.network} needs a verified address, provider and positive reference rate.")
    return problems


# ---------------------------------------------------------------- sponsor content

TEXT_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\u200b-\u200f\u202a-\u202e\u2066-\u2069]")


def clean_text(value, limit):
    """Strip control and bidirectional-override characters, then bound the length."""
    if value is None:
        return ""
    text = TEXT_CONTROL.sub("", str(value)).strip()
    return text[:limit]


def clean_url(value, rules):
    """Accept only absolute http(s) URLs with a host and no embedded credentials."""
    text = clean_text(value, rules.max_url_length)
    if not text:
        raise ValueError("A website URL is required")
    parts = urlsplit(text)
    if parts.scheme not in ("http", "https") or not parts.hostname or parts.username or parts.password:
        raise ValueError("Website URL must be an absolute http or https address")
    if "\\" in text or any(char.isspace() for char in text):
        raise ValueError("Website URL contains invalid characters")
    host = parts.hostname.rstrip(".")
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        if "." not in host or host.endswith(".local") or host.replace(".", "").isdigit():
            raise ValueError("Website URL must be a public address") from None
    else:
        if not address.is_global:
            raise ValueError("Website URL must be a public address")
    return text


LOGO_SIGNATURES = (
    (b"\x89PNG\r\n\x1a\n", "image/png"),
    (b"\xff\xd8\xff", "image/jpeg"),
    (b"RIFF", "image/webp"),
)
SVG_NS = "{http://www.w3.org/2000/svg}"
SVG_ELEMENTS = {"svg", "g", "path", "circle", "ellipse", "rect", "line", "polyline", "polygon", "title", "desc"}
SVG_ATTRIBUTES = {"d", "width", "height", "viewBox", "preserveAspectRatio", "transform", "points", "x", "y", "x1",
                  "y1", "x2", "y2", "cx", "cy", "r", "rx", "ry", "fill", "fill-rule", "fill-opacity", "opacity",
                  "stroke", "stroke-width", "stroke-opacity", "stroke-linecap", "stroke-linejoin", "stroke-miterlimit"}


def sniff_logo(data, rules):
    """Identify a raster or SVG logo from its bytes, never from a client-supplied type."""
    if not data:
        raise ValueError("Logo file is empty")
    if len(data) > rules.max_logo_bytes:
        raise ValueError(f"Logo exceeds {rules.max_logo_bytes // 1024} KiB")
    for signature, media in LOGO_SIGNATURES:
        if data.startswith(signature):
            if media == "image/webp" and data[8:12] != b"WEBP":
                continue
            if media not in rules.logo_media_types:
                raise ValueError(f"{media} logos are not accepted")
            from PIL import Image
            try:
                with Image.open(BytesIO(data), formats=(media.split("/")[1].upper(),)) as image:
                    if max(image.size) > rules.max_logo_dimension or getattr(image, "n_frames", 1) != 1:
                        raise ValueError("Logo dimensions or animation exceed the configured limits")
                    image.verify()
            except (OSError, SyntaxError, Image.DecompressionBombError) as error:
                raise ValueError("The raster logo is invalid") from error
            return media
    head = data[:2048].lstrip()
    if head.startswith(b"<") or head.lower().startswith(b"<?xml"):
        if "image/svg+xml" not in rules.logo_media_types:
            raise ValueError("SVG logos are not accepted")
        if b"<!" in data or b"<?" in data.lstrip().removeprefix(b"<?xml"):
            raise ValueError("SVG declarations and processing instructions are not supported")
        try:
            root = ElementTree.fromstring(data.decode("utf-8"))
        except (UnicodeError, ElementTree.ParseError) as error:
            raise ValueError("The SVG logo is invalid") from error
        if root.tag != SVG_NS + "svg":
            raise ValueError("Vector logos must be SVG documents")
        for element in root.iter():
            if (not element.tag.startswith(SVG_NS) or element.tag.removeprefix(SVG_NS) not in SVG_ELEMENTS or
                    not SVG_ATTRIBUTES.issuperset(element.attrib) or
                    any(re.search(r"url\s*\(", value, re.I) for value in element.attrib.values())):
                raise ValueError("SVG logo contains unsupported elements or attributes")
        return "image/svg+xml"
    raise ValueError("Logo must be PNG, JPEG, WebP or SVG")


# ---------------------------------------------------------------- verification

VerificationError = sponsor_chains.VerificationError


@dataclass(frozen=True)
class Observed:
    """A normalized on-chain payment as reported by a provider."""
    recipient: str | None
    contract: str | None
    units: Decimal
    decimals: int
    confirmations: int | None
    finalized: bool
    block: int | None
    sender: str | None = None


def observe(method, txid):
    """Resolve an actual, finalized transfer on the configured chain."""
    txid = sponsor_chains.transaction_id(method.chain, txid or "")
    if not method.endpoint:
        raise VerificationError("No explorer endpoint is configured for this method")
    client = sponsor_chains.ChainClient(method.endpoint)
    try:
        if method.chain == "evm":
            units, block, confirmations = sponsor_chains.evm(
                client, method.chain_id, txid, method.address, method.contract)
        elif method.chain == "bitcoin":
            units, block, confirmations = sponsor_chains.bitcoin(
                client, txid, method.address, method.min_confirmations)
        elif method.chain == "solana":
            units, block, confirmations = sponsor_chains.solana(
                client, txid, method.address, method.contract, method.decimals)
        elif method.chain == "tron":
            units, block, confirmations = sponsor_chains.tron(
                client, txid, method.address, method.contract)
        else:
            raise VerificationError("Unsupported payment network")
    except VerificationError:
        raise
    except (ValueError, TypeError, KeyError, IndexError, AttributeError) as error:
        raise VerificationError("The blockchain provider returned an incomplete record") from error
    if not isinstance(units, int) or isinstance(units, bool) or units <= 0:
        raise VerificationError("No funds from the selected asset reached the receiving address")
    return Observed(method.address, method.contract, Decimal(units), method.decimals,
                    confirmations, True, block)


def _same(method, left, right):
    if not left or not right:
        return False
    return left.lower() == right.lower() if method.chain == "evm" else left == right


def compare(method, observed, expected, tolerance):
    """Compare an observed payment with the configured method and expected amount.

    Bitcoin and Solana receipts report balances rather than a single recipient, so
    their destination is resolved by the provider's per-output detail; when a
    provider cannot name the recipient the check is recorded as unverified rather
    than passed.
    """
    checks = {"asset": "unverified", "destination": "unverified", "contract": "not_applicable",
              "finality": "unverified", "amount": "unverified"}
    if method.contract:
        checks["contract"] = "match" if _same(method, observed.contract, method.contract) else "mismatch"
    checks["destination"] = "match" if _same(method, observed.recipient, method.address) else (
        "unverified" if observed.recipient is None else "mismatch")
    if not observed.finalized:
        checks["finality"] = "pending"
    elif observed.confirmations is not None:
        checks["finality"] = "final" if observed.confirmations >= method.min_confirmations else "pending"
    elif observed.finalized:
        checks["finality"] = "final"
    if expected is None:
        checks["amount"] = "unspecified" if observed.units > 0 else "below"
    elif observed.units and observed.decimals >= 0:
        received = observed.units.scaleb(-observed.decimals)
        floor = expected * (Decimal(1) - Decimal(str(tolerance)))
        checks["amount"] = "meets" if received >= floor else "below"
    required = [checks["destination"], checks["finality"], checks["amount"]]
    if method.contract:
        required.append(checks["contract"])
    checks["status"] = "verified" if all(
        value in ("match", "final", "meets", "unspecified", "not_applicable") for value in required) else "unverified"
    if observed.units:
        checks["observed_amount"] = str(observed.units.scaleb(-observed.decimals).normalize())
    checks["confirmations"] = observed.confirmations
    checks["required_confirmations"] = method.min_confirmations
    checks["block"] = observed.block
    return checks


def utc_now():
    return time.time()


def compatibility_note(method):
    """A plain warning about sending the wrong asset or network."""
    if method.chain == "bitcoin":
        return "Send BTC on the Bitcoin mainnet only. SegWit and legacy addresses are both accepted."
    if method.chain == "solana":
        if method.contract:
            return f"Send {method.asset} on Solana mainnet only. Verify the displayed SPL mint in your wallet."
        return "Send SOL on Solana mainnet only. Do not send SPL tokens for this option."
    if method.chain == "tron":
        if method.contract:
            return f"Send {method.asset} on Tron mainnet only. Verify the displayed TRC-20 contract."
        return "Send TRX on Tron mainnet only. Do not send TRC-20 tokens for this option."
    if method.contract:
        return (f"Send {method.asset} as an ERC-20 transfer on {method.network} only. "
                f"Another token, or the same token on another network, will not be credited.")
    return (f"Send {method.asset} on {method.network} only. Do not send ERC-20 tokens to this address.")


async def form_body(request, maximum):
    data = bytearray()
    async for chunk in request.stream():
        if len(data) + len(chunk) > maximum:
            raise ValueError("Form is too large")
        data.extend(chunk)
    return bytes(data)


def same_origin(request):
    origin = request.headers.get("origin")
    expected = request.app.state.public_url or f"{request.url.scheme}://{request.url.netloc}"
    if origin in (None, "null"):
        return request.headers.get("sec-fetch-site") == "same-origin"
    return origin == expected


def parse_form(body, limit=65536):
    """Parse an application/x-www-form-urlencoded body without extra dependencies."""
    from urllib.parse import parse_qs

    if len(body) > limit:
        raise ValueError("Form submission is too large")
    try:
        text = body.decode("utf-8")
    except UnicodeDecodeError:
        raise ValueError("Form submission must be UTF-8") from None
    parsed = parse_qs(text, keep_blank_values=True, max_num_fields=16)
    if any(len(values) != 1 for values in parsed.values()):
        raise ValueError("Duplicate form field")
    return {key: values[0] for key, values in parsed.items()}
