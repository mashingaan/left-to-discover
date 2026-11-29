# Sponsorship

Left to Discover is free to use and free to contribute to. Sponsorship exists
only to pay for the infrastructure that keeps verification running. This
document describes what sponsorship buys, what it cannot buy, how payments are
verified, and how placements are administered.

## Separation from science

Sponsorship has no role in research. Specifically, a sponsor cannot:

- receive authorship, discovery credit, or a place in the contributor ledger;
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

Contribution points, the contributor ledger, and scientific credit are awarded
only for reviewed research work.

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

The shipped configuration lists USDT (Tron, Ethereum), USDC (Ethereum, Base),
ETH, BTC and SOL. **None of them is enabled.** A method is only published when
the operator supplies a receiving address, marks it `verified`, enables it, and
publishes a reference rate. Until then `/support` states that payments are
closed and shows no wallet details at all.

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
4. The coordinator re-reads the transaction from a public explorer or RPC
   endpoint configured for that method, and compares:
   - the destination address against the configured receiving address;
   - the asset contract, for token transfers;
   - the received amount against the tier quote, within tolerance;
   - the number of confirmations against `min_confirmations`.
5. A transaction hash may activate at most one placement. Duplicate hashes are
   rejected when submitted and again when a placement is published.
6. An operator must then explicitly approve the placement. Approval fails unless
   the linked payment is verified and its tier matches.

Verification is recorded as structured checks (`destination`, `contract`,
`amount`, `finality`) and written to the append-only research log. If a provider
is unreachable, the payment stays unverified; it is never assumed correct.

## Administration

`/admin` is closed unless `LTD_ADMIN_TOKEN` is set to at least 32 characters.
Sign-in compares the submitted token in constant time, rate-limits attempts, and
sets an `HttpOnly`, `SameSite=Strict` session cookie whose value is an HMAC of
the token rather than the token itself. Rotating the token ends every session.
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

1. Copy `ltd/data/sponsorship.json` to a path outside the repository.
2. Set `LTD_SPONSORSHIP_CONFIG` to that path.
3. For each method you accept, set `address`, `verified: true`, `enabled: true`,
   `rate_usd` and `rate_updated`. Confirm the address with the wallet itself
   before enabling it.
4. Set `min_confirmations` to a value you are willing to defend.
5. Restart the coordinator and check `/support` and `/admin` configuration
   warnings.
6. Verify a small test transaction end to end before announcing that payments
   are open.

Install `.[sponsorship]` to render payment QR codes. Without it, addresses are
still shown with a copy control and the page says no QR image is available.
