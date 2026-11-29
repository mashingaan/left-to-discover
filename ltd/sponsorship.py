"""Sponsorship configuration, sponsor content rules and payment verification.

Sponsorship is deliberately separate from the research protocol: nothing in this
module can influence task allocation, verification or discovery attribution.
Payment details are only ever published when the operator has supplied an
address and marked it verified in configuration.
"""

from __future__ import annotations

import json
import os
import re
import time
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
from urllib.parse import urlsplit

BASE = Path(__file__).parent
DEFAULT_CONFIG = BASE / "data" / "sponsorship.json"
MAX_RESPONSE_BYTES = 2 * 1024 * 1024

EVM_ADDRESS = re.compile(r"^0x[0-9a-fA-F]{40}$")
TRON_ADDRESS = re.compile(r"^T[1-9A-HJ-NP-Za-km-z]{33}$")
SOLANA_ADDRESS = re.compile(r"^[1-9A-HJ-NP-Za-km-z]{32,44}$")
BITCOIN_ADDRESS = re.compile(r"^(?:bc1[02-9ac-hj-np-z]{11,71}|[13][a-km-zA-HJ-NP-Z1-9]{25,34})$")
TXID = re.compile(r"^[A-Za-z0-9]{16,128}$")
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

    @property
    def payable(self) -> bool:
        return self.enabled and self.verified and bool(self.address) and address_valid(self.chain, self.address)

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
    preview: bool = False

    def tier(self, tier_id):
        return next((item for item in self.tiers if item.id == tier_id), None)

    def method(self, method_id):
        return next((item for item in self.methods if item.id == method_id), None)

    def payable(self):
        return tuple(item for item in self.methods if item.payable)

    def ordered_tiers(self):
        return sorted(self.tiers, key=lambda item: item.priority)


def address_valid(chain, address):
    if not address:
        return False
    if chain == "evm":
        return bool(EVM_ADDRESS.match(address))
    if chain == "tron":
        return bool(TRON_ADDRESS.match(address))
    if chain == "solana":
        return bool(SOLANA_ADDRESS.match(address))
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
    for index, item in enumerate(raw.get("payment_methods") or ()):
        if not isinstance(item, dict) or not SLUG.match(str(item.get("id", ""))):
            raise ConfigError(f"payment_methods[{index}] requires a lowercase id")
        chain = str(item.get("chain") or "")
        if chain not in ("evm", "tron", "solana", "bitcoin"):
            raise ConfigError(f"payment_methods[{index}] has an unsupported chain")
        explorer = item.get("explorer") or {}
        methods.append(Method(
            id=item["id"],
            asset=str(item.get("asset") or "").strip().upper()[:12],
            network=str(item.get("network") or "").strip()[:40],
            chain=chain,
            contract=(str(item["contract"]).strip() if item.get("contract") else None),
            decimals=max(0, min(18, int(item.get("decimals", 8)))),
            address=str(item.get("address") or "").strip(),
            verified=bool(item.get("verified")),
            enabled=bool(item.get("enabled")),
            rate_usd=_decimal(item.get("rate_usd"), f"payment_methods[{index}].rate_usd"),
            rate_updated=(str(item["rate_updated"])[:32] if item.get("rate_updated") else None),
            min_confirmations=max(0, int(item.get("min_confirmations", 1))),
            provider=str(explorer.get("provider") or ""),
            endpoint=_https(explorer.get("endpoint") or "", f"payment_methods[{index}].explorer.endpoint")
            if explorer.get("endpoint") else "",
        ))
    if len({item.id for item in methods}) != len(methods):
        raise ConfigError("Payment method ids must be unique")

    return Config(
        schema=1,
        github=_https(raw.get("github") or "", "github") if raw.get("github") else "",
        currency=str(raw.get("currency") or "USD")[:8],
        tiers=tuple(tiers),
        methods=tuple(methods),
        rules=rules,
        funding=tuple(str(note) for note in raw.get("funding") or ()),
        preview=bool(raw.get("preview")),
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


PREVIEW_FILE = BASE / "data" / "preview-sponsors.json"


def preview_marks():
    """Hand-designed placeholder marks for design review.

    These organisations do not exist. The renderer labels them as a preview and
    never presents them as sponsors, and they are only used when the operator
    turns the preview flag on in configuration.
    """
    try:
        raw = json.loads(PREVIEW_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return (), ""
    marks = []
    for item in raw.get("marks") or ():
        name = str(item.get("name") or "").strip()
        logo = str(item.get("logo") or "")
        if not name or not SLUG.match(str(item.get("id") or "")) or not re.fullmatch(r"[a-z0-9-]+\.svg", logo):
            continue
        marks.append({"id": item["id"], "name": name[:60], "tagline": str(item.get("tagline") or "")[:80],
                      "logo": logo, "logo_px": max(48, min(200, int(item.get("logo_px", 120))))})
    return tuple(marks), str(raw.get("notice") or "")


def configuration_problems(config):
    """Operator-facing warnings about a configuration that renders but cannot take payments."""
    if config is None:
        return ["No sponsorship configuration file was found."]
    problems = []
    if not config.github:
        problems.append("No GitHub repository URL is configured.")
    if not config.payable():
        problems.append("No payment method has an operator-verified receiving address.")
    for method in config.methods:
        if method.enabled and not method.payable:
            problems.append(f"{method.asset} on {method.network} is enabled but has no valid verified address.")
        if method.payable and method.rate_usd is None:
            problems.append(f"{method.asset} on {method.network} has no reference rate, so priced tiers cannot be quoted.")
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
    if parts.hostname.endswith(".local") or parts.hostname in ("localhost", "127.0.0.1", "::1"):
        raise ValueError("Website URL must be a public address")
    if len(text) > rules.max_url_length:
        raise ValueError("Website URL is too long")
    return text


LOGO_SIGNATURES = (
    (b"\x89PNG\r\n\x1a\n", "image/png"),
    (b"\xff\xd8\xff", "image/jpeg"),
    (b"RIFF", "image/webp"),
)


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
            return media
    head = data[:2048].lstrip()
    if head.startswith(b"<") or head.lower().startswith(b"<?xml"):
        text = data.decode("utf-8", "replace")
        if "<svg" not in text.lower():
            raise ValueError("Vector logos must be SVG documents")
        for forbidden in ("<script", "<foreignobject", "onload=", "onerror=", "javascript:", "<!entity"):
            if forbidden in text.lower():
                raise ValueError("SVG logo contains active content")
        if "image/svg+xml" not in rules.logo_media_types:
            raise ValueError("SVG logos are not accepted")
        return "image/svg+xml"
    raise ValueError("Logo must be PNG, JPEG, WebP or SVG")


# ---------------------------------------------------------------- verification

class VerificationError(ValueError):
    """A payment could not be checked against the blockchain."""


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


def _request(url, *, params=None, payload=None):
    import requests

    if not url.startswith("https://"):
        raise VerificationError("Payment providers must be reached over https")
    try:
        if payload is not None:
            response = requests.post(url, json=payload, timeout=20, allow_redirects=False)
        else:
            response = requests.get(url, params=params, timeout=20, allow_redirects=False)
    except requests.RequestException as error:
        raise VerificationError(f"Provider unreachable ({type(error).__name__})") from None
    if response.status_code != 200:
        raise VerificationError(f"Provider returned HTTP {response.status_code}")
    if len(response.content) > MAX_RESPONSE_BYTES:
        raise VerificationError("Provider response was too large")
    try:
        return response.json()
    except ValueError:
        raise VerificationError("Provider returned a non-JSON response") from None


def _rpc(endpoint, method, params):
    body = _request(endpoint, payload={"jsonrpc": "2.0", "id": 1, "method": method, "params": params})
    if not isinstance(body, dict):
        raise VerificationError("Malformed JSON-RPC response")
    if body.get("error"):
        raise VerificationError(f"Node reported an error for {method}")
    return body.get("result")


def _evm_observed(endpoint, txid, contract, decimals):
    transaction = _rpc(endpoint, "eth_getTransactionByHash", [txid])
    if not transaction:
        raise VerificationError("Transaction not found on this network")
    receipt = _rpc(endpoint, "eth_getTransactionReceipt", [txid])
    if not receipt:
        raise VerificationError("Transaction is not yet mined")
    if receipt.get("status") not in (None, "0x1"):
        raise VerificationError("Transaction reverted")
    head = int(_rpc(endpoint, "eth_blockNumber", []), 16)
    block = int(receipt.get("blockNumber") or "0x0", 16)
    confirmations = max(0, head - block + 1) if block else 0
    to = (transaction.get("to") or "").lower()
    if contract:
        data = transaction.get("input") or ""
        selector, args = data[:10], data[10:]
        if selector.lower() != "0xa9059cbb" or len(args) < 128:
            raise VerificationError("Transaction is not an ERC-20 transfer")
        recipient = "0x" + args[24:64]
        units = Decimal(int(args[64:128], 16))
        return Observed(recipient=recipient, contract=to, units=units, decimals=decimals,
                        confirmations=confirmations, finalized=confirmations > 0, block=block,
                        sender=(transaction.get("from") or "").lower() or None)
    units = Decimal(int(transaction.get("value") or "0x0", 16))
    return Observed(recipient=to or None, contract=None, units=units, decimals=decimals,
                    confirmations=confirmations, finalized=confirmations > 0, block=block,
                    sender=(transaction.get("from") or "").lower() or None)


def _bitcoin_observed(endpoint, txid, address):
    transaction = _request(f"{endpoint}/tx/{txid}")
    if not isinstance(transaction, dict) or "vout" not in transaction:
        raise VerificationError("Transaction not found on this network")
    status = transaction.get("status") or {}
    tip = _request(f"{endpoint}/blocks/tip/height")
    try:
        tip_height = int(tip)
    except (TypeError, ValueError):
        raise VerificationError("Could not read the chain tip") from None
    height = status.get("block_height")
    confirmations = max(0, tip_height - height + 1) if height else 0
    paying = [output for output in transaction["vout"] if _same(output.get("scriptpubkey_address"), address)]
    units = Decimal(sum(int(output.get("value") or 0) for output in paying))
    return Observed(recipient=address if paying else None, contract=None, units=units, decimals=8,
                    confirmations=confirmations, finalized=bool(status.get("confirmed")),
                    block=height)


def _solana_observed(endpoint, txid, address):
    transaction = _rpc(endpoint, "getTransaction", [txid, {"encoding": "jsonParsed",
                                                          "maxSupportedTransactionVersion": 0}])
    if not transaction:
        raise VerificationError("Transaction not found on this network")
    status = _rpc(endpoint, "getSignatureStatuses", [[txid], {"searchTransactionHistory": True}])
    value = ((status or {}).get("value") or [None])[0]
    if not value:
        raise VerificationError("Signature status is unavailable")
    if value.get("err"):
        raise VerificationError("Transaction failed on chain")
    meta = transaction.get("meta") or {}
    keys = [entry.get("pubkey") if isinstance(entry, dict) else entry
            for entry in (transaction.get("transaction") or {}).get("message", {}).get("accountKeys", [])]
    before, after = meta.get("preBalances") or [], meta.get("postBalances") or []
    units, recipient = Decimal(0), None
    for index, key in enumerate(keys):
        if _same(key, address) and index < len(before) and index < len(after):
            delta = int(after[index]) - int(before[index])
            if delta > 0:
                units, recipient = Decimal(delta), address
    return Observed(recipient=recipient, contract=None, units=units, decimals=9,
                    confirmations=None, finalized=value.get("confirmationStatus") == "finalized",
                    block=value.get("slot"))


def _tron_observed(endpoint, txid):
    body = _request(f"{endpoint}/transaction-info", params={"hash": txid})
    if not isinstance(body, dict) or not body.get("hash"):
        raise VerificationError("Transaction not found on this network")
    transfers = body.get("trc20TransferInfo") or []
    if transfers:
        transfer = transfers[0]
        if transfer.get("amount_str"):
            # TronScan reports amount_str already scaled to token units.
            units, scale = Decimal(str(transfer["amount_str"])), 0
        else:
            units, scale = Decimal(str(transfer.get("amount") or "0")), int(transfer.get("decimals") or 6)
        return Observed(recipient=transfer.get("to_address"), contract=transfer.get("contract_address"),
                        units=units, decimals=scale,
                        confirmations=None, finalized=bool(body.get("confirmed")),
                        block=body.get("block"), sender=transfer.get("from_address"))
    data = body.get("contractData") or {}
    amount = data.get("amount")
    if amount is None:
        raise VerificationError("Transaction carries no transferable value")
    return Observed(recipient=data.get("to_address"), contract=None, units=Decimal(str(amount)),
                    decimals=6, confirmations=None, finalized=bool(body.get("confirmed")),
                    block=body.get("block"), sender=data.get("owner_address"))


def observe(method, txid):
    """Read one transaction from the configured provider. Never trusts the submitter."""
    if not TXID.match(txid or ""):
        raise VerificationError("Transaction hash is not a valid identifier")
    if not method.endpoint:
        raise VerificationError("No explorer endpoint is configured for this method")
    provider = method.provider
    if provider == "evm-rpc":
        return _evm_observed(method.endpoint, txid, method.contract, method.decimals)
    if provider == "blockstream":
        return _bitcoin_observed(method.endpoint, txid, method.address)
    if provider == "solana-rpc":
        return _solana_observed(method.endpoint, txid, method.address)
    if provider == "tronscan":
        return _tron_observed(method.endpoint, txid)
    raise VerificationError("Unknown payment provider")


def _same(left, right):
    return bool(left) and bool(right) and left.strip().lower() == right.strip().lower()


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
        checks["contract"] = "match" if _same(observed.contract, method.contract) else "mismatch"
    checks["destination"] = "match" if _same(observed.recipient, method.address) else (
        "unverified" if observed.recipient is None else "mismatch")
    if observed.confirmations is not None:
        checks["finality"] = "final" if observed.confirmations >= method.min_confirmations else "pending"
    elif observed.finalized:
        checks["finality"] = "final"
    if expected is None:
        checks["amount"] = "unspecified"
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
        return "Send SOL on the Solana mainnet only. Do not send SPL tokens to this address."
    if method.chain == "tron":
        return ("Send USDT as a TRC-20 transfer on Tron only. USDT sent on another network "
                "cannot be recovered.")
    if method.contract:
        return (f"Send {method.asset} as an ERC-20 transfer on {method.network} only. "
                f"Another token, or the same token on another network, will not be credited.")
    return (f"Send {method.asset} on {method.network} only. Do not send ERC-20 tokens to this address.")


def parse_form(body, limit=65536):
    """Parse an application/x-www-form-urlencoded body without extra dependencies."""
    from urllib.parse import parse_qs

    if len(body) > limit:
        raise ValueError("Form submission is too large")
    try:
        text = body.decode("utf-8")
    except UnicodeDecodeError:
        raise ValueError("Form submission must be UTF-8") from None
    return {key: values[0] for key, values in parse_qs(text, keep_blank_values=True).items()}
