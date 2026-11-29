# Sponsorship

Left to Discover is free to use and free to contribute to. Sponsorship exists
only to pay for the infrastructure that keeps verification running. This
document describes what sponsorship buys, what it cannot buy, how payments are
verified, and how placements are administered.

## Separation from science

Sponsorship has no role in research. Specifically, a sponsor cannot:

- receive authorship, discovery credit, or a place on the researcher leaderboard;
- influence target selection, task priority, verification thresholds, or the
  outcome of any review;
- obtain preferential access to targets, unpublished candidates, or results
  before they are published;
- obtain any financial return. There is no token, no revenue share, and no
  equity.

The verification worker reads pinned observations and applies a published
method. Its result depends on the data and the method, not on funding. Task
allocation is computed from observation coverage and photometric quality and
never reads sponsorship tables.

Contribution points, the researcher leaderboard, and scientific credit are
awarded only for reviewed research work.

## What sponsorship pays for

- Scientific verification infrastructure: the independent recomputation worker
  and its pinned numerical stack.
- Hosting and database expenses for the coordinator.
- Storage of astronomical evidence: content-addressed light curves, reports and
  FITS references.
- Research infrastructure: target selection, control studies and benchmark
  datasets.
- Open-source development of the analysis and verification code.
- Long-term project maintenance and archival availability.

The exact wording is configuration, not code: it lives in the `funding` array of
the sponsorship configuration file.

## Tiers

Tiers are defined in configuration, so amounts, durations, benefits and
placement rules change without touching code.

| Tier | Amount | Cadence | Placement |
| --- | --- | --- | --- |
| Donor | any | any | Directory listing |
| Backer | USD 50 | one-time | Home band and directory |
| Supporter | USD 200 | one-time | Home band, larger logo |
| Sponsor | USD 1,000 | annual | Home band, ahead of one-time tiers |
| Lead Sponsor | USD 5,000 | annual | Home band, largest logo, first |

Every tier carries a `duration_days` value that sets the placement term, and a
`placement` object with `slot`, `logo_px` and `priority`. Lower `priority`
values appear earlier. `rules.band_limit` caps how many placements the home band
shows.

## Payment methods

The example configuration has 21 asset and network pairs. Each pair is disabled
and has an empty receiving address.

| Network | Assets |
| --- | --- |
| Bitcoin | BTC |
| Ethereum | ETH, USDT, USDC |
| Base | ETH, USDC |
| Arbitrum One | ETH, USDC |
| Optimism | ETH, USDC |
| Polygon PoS | POL, USDC |
| Avalanche C-Chain | AVAX, USDT, USDC |
| BNB Smart Chain | BNB |
| Solana | SOL, USDT, USDC |
| Tron | TRX, USDT |

The support page displays a pair after the operator confirms control of its
receiving address, enables that pair, publishes a reference rate, and configures
the terms, privacy, and contact links. Each payment panel identifies the network
and any token contract or mint. Stablecoins from other contracts or mints do not
qualify.

Payments are non-custodial: funds move directly from the sponsor's wallet to the
project's wallet. This software never holds keys, never generates an address on
the owner's behalf, and never asks for a seed phrase or private key.

Expected amounts are quoted from an operator-set reference rate
(`rate_usd`) with a timestamp (`rate_updated`), not from a live price feed. The
quoted figure is the minimum accepted for the tier, with `rules.amount_tolerance`
allowing for rounding and transfer fees.

## Verification

Submitting a transaction hash is a claim, not proof. The flow is:

1. A sponsor submits a transaction hash through `/support`.
2. The coordinator records it with state `submitted`. Nothing is published.
3. An operator runs verification, either from `/admin` or with
   `ltd verify-sponsorship PAYMENT_ID`.
4. The coordinator reads the transaction from the configured chain provider.
   It checks the network, canonical inclusion or finality, successful settlement,
   exact receiving address and asset, and the received amount against the tier
   quote saved when the claim was submitted. The adapter for each chain checks
   finality using the relevant evidence.

   - EVM networks require a matching chain ID, a successful canonical receipt,
     and a block at or below the provider's finalized height. The verifier reads
     native value transfers or net credit from the selected token's transfer logs.
   - Bitcoin requires canonical mainnet inclusion and at least six confirmations.
     The verifier sums transaction outputs to the receiving address.
   - Solana requires a successful finalized mainnet transaction. The verifier
     reads direct SOL transfers or net token credit to the owner from the selected mint.
   - Tron requires a successful solidified mainnet transaction. The verifier
     reads a direct TRX transfer or net credit from the selected TRC-20 contract.
5. The same transaction ID on the same network can be claimed only once and used
   for a single placement.
6. Before approving the placement, confirm the sponsor's identity and authority
   to use the name and logo. Approve only after matching the claim to the payer.
   The system requires a verified payment and a matching sponsorship tier.

Verification records are available in the private admin dashboard. Provider
errors leave payments unverified.

## Administration

`/admin` is closed unless `LTD_ADMIN_TOKEN` is set to at least 32 characters.
Sign-in compares the submitted token in constant time, rate-limits attempts, and
sets an `HttpOnly`, `SameSite=Strict` session cookie whose value is an HMAC of
the token and a fixed expiry. Rotating the token ends every session.
Cross-origin form posts are refused.

The administration surface manages the sponsor name, website, logo, tier,
verified payment, start and expiry dates, placement priority and publication
status. It also exposes the payment queue with its recorded checks.

Uploaded logos are identified from their bytes, never from a client-supplied
content type. PNG, JPEG, WebP and SVG are accepted up to
`rules.max_logo_bytes`; SVG documents containing scripts, event handlers,
entities or embedded objects are rejected. Logos are served with
`X-Content-Type-Options: nosniff` and a `sandbox` content security policy.

## Expiry

`expires` is computed from the tier duration at approval time and can be
overridden. Placements past their expiry are filtered out of every public page
immediately, regardless of stored status, and are marked `expired` by the
sweep in `/admin` or `ltd expire-sponsors`. The sweep is bookkeeping; the filter
is the guarantee.

## Public directory

`/sponsors` lists published, unexpired placements grouped by tier. It shows the
sponsor name, website, logo, optional one-line statement, and the placement end
date. It never shows wallet addresses, transaction hashes, amounts paid, or any
personal contact details. This software collects no sponsor contact information;
the sponsor website is the contact channel.

## Legal and compliance

Sponsorship is a voluntary contribution to infrastructure, not a purchase of
services, securities, or influence. Operators are responsible for the tax,
accounting and disclosure obligations that apply where they are established, and
for the accuracy of the tier benefits they publish. Nothing in this repository is
legal or financial advice.

If a jurisdiction requires it, publish a sponsor disclosure and keep the
sponsorship terms current. The `funding`, `tiers` and `rules` sections of the
configuration are the single place where the published terms are defined.

## Enabling payments

1. Copy the example configuration to an operator-controlled path outside the repository.
2. Set `LTD_SPONSORSHIP_CONFIG` to that path for a native installation, or set
   `LTD_SPONSORSHIP_CONFIG_PATH` to the host file path for Docker Compose.
3. Publish the operator's sponsorship and payment terms, privacy notice, and
   contact information. Set their HTTPS URLs in `terms_url`, `privacy_url`, and
   `contact_url`. Confirm the relevant tax, accounting, sanctions, and disclosure
   obligations for the operator and its jurisdiction.
4. For each approved asset and network, confirm the receiving address against the
   owner's wallet. Set `address`, `verified: true`, `enabled: true`, `rate_usd`, and
   `rate_updated`. Check the issuer's contract or mint for token transfers. Use
   RPC providers that expose the required finality method.
5. Restart the coordinator and check `/support` and the setup status in `/admin`.
6. Verify a small controlled mainnet transfer before announcing public acceptance.
   Confirm that it appears in the private queue and only appears in the public
   directory after approval. Keep a record of the operator's authorization.

Install `.[sponsorship]` on native deployments for payment QR codes. The Docker
image includes the QR dependency. A sponsor can also copy the receiving address.
