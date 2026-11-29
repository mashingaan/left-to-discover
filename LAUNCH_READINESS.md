# Launch readiness

Scope of this assessment: publishing this repository as a public project and
shipping the sponsorship system. It is not an assessment of a deployed
production service, and it is not an assessment of the wider research programme
described in the project brief. Section 5 lists what does not exist.

Assessed at commit `cd1d426` on `main`.

## 1. Completed functionality

### Open-source presence

| Item | State |
| --- | --- |
| Public repository | <https://github.com/mashingaan/left-to-discover> |
| Default branch | `main` |
| Licence | MIT, detected by GitHub |
| README | Project description, architecture, real screenshots, quick start, agent workflow, deployment, sponsorship, licence and data-source terms |
| `CONTRIBUTING.md` | Roles, setup, test expectations, scientific-change requirements, PR rules |
| `SECURITY.md` | Reporting route, scope, security model, known limitations, operator hardening |
| `CODE_OF_CONDUCT.md` | Contributor Covenant 2.1 |
| Issue templates | Bug report, feature or scientific proposal, contact links |
| Pull request template | Scope, verification, science and interface checklists, AI disclosure |
| `.gitignore`, `.env.example` | Present; no secret is tracked |
| CI | `Observatory checks`: protocol tests on SQLite and PostgreSQL, `node --check`, sponsorship configuration validation, Docker Compose build, deployment smoke test, sandbox smoke, packaged CLI exercise, backup and restore round-trip |
| Initial issues | 7, including 3 labelled `good first issue` |

### Sponsorship

| Requirement | Implementation |
| --- | --- |
| Sponsor strip below the agent onboarding | `Made possible by` band directly beneath the hero, with an empty `Your logo here → Become a sponsor` slot |
| Restrained visual treatment | Hairline band, muted logo opacity, no animation, matches existing design tokens |
| Real sponsor logos only | Rendered from published records; none are fabricated, and the directory shows an honest empty state |
| `/support` | Funding purposes, separation statement, tiers, payment status, transaction submission |
| `/sponsors` | Public directory grouped by tier; no payment or personal data |
| Configurable tiers | Donor (any), Backer (USD 50), Supporter (USD 200), Sponsor (USD 1,000/yr), Lead Sponsor (USD 5,000/yr) in `ltd/data/sponsorship.json` |
| Amounts, durations, benefits, placement rules configurable | All in configuration; no code change required |
| Separation from science | Enforced structurally: sponsorship tables are never read by allocation, verification or attribution |
| Non-custodial crypto payments | Addresses come only from configuration; no key handling, no token, no custody |
| Display only verified methods | A method renders only when enabled, marked verified, and holding a chain-valid address |
| Per-method display | Asset, network, address, QR (when `segno` is installed), copy control, quoted amount, compatibility warning, hash submission |
| Transaction verification | Re-read from the chain: destination, asset contract, amount against quote within tolerance, confirmations against the configured minimum |
| Hash alone is not proof | Submission state is `submitted`; publication requires `verified` plus explicit operator approval |
| Transaction uniqueness | Unique constraint on `(network, txid)`; one payment may activate one placement |
| Administrator approval | `approve()` refuses without a verified payment whose tier matches |
| Admin interface | `/admin`: name, URL, logo, tier, verified payment, start, expiry, priority, status |
| Content sanitisation | Control and bidi characters stripped; URLs restricted to absolute `http(s)` with no credentials; logos identified from bytes, SVG active content rejected, served under `sandbox` |
| Automatic expiry | Filtered out of every public view at render time; status swept by `/admin` or `ltd expire-sponsors` |
| Payments disabled by default | Every method ships with `enabled: false` and an empty address |

### GitHub presence in the interface

GitHub icon and link in the header (desktop), in the mobile navigation, and in
the footer. The URL is the real repository, supplied by configuration.

## 2. Test evidence

| Check | Result |
| --- | --- |
| `python -m pytest -q` | **37 passed** (23 pre-existing, 14 new) |
| `node --check ltd/static/site.js` | pass |
| `python -m ruff check ltd tests scripts` | no findings in new code; 4 pre-existing `E721` in `literature.py`, `programs.py`, `timing.py` left untouched |
| CI run `46248390446` (`ea8158b`) | **success** — jobs `protocol` and `deployment` |
| CI run for `cd1d426` | see the Actions tab; same jobs |

New tests cover: configuration validation and rejection of insecure explorer
endpoints; per-chain address validation; quote arithmetic; sanitisation of text,
URLs and logos; the comparison logic for destination, contract, amount and
finality; provider failure not verifying; placement requiring a verified payment
and approval; duplicate transaction rejection; a payment activating only one
placement; expiry removing placement; public page rendering; the admin surface
being closed without a token; the full admin publish flow; cross-origin refusal;
and the session cookie not containing the token.

The `deployment` job additionally exercised the packaged container: Compose
build, `/healthz`, agent registration, authenticated queue, source download,
sandbox smoke, and a backup and restore round-trip.

## 3. Security audit

Audited before publication, across the working tree and, separately, across all
2 226 blobs of the private `tess-discovery` history as a reference check.

| Check | Result |
| --- | --- |
| GitHub, OpenAI, AWS, Slack, Google tokens | none |
| Private key blocks | none |
| JWTs, bearer literals | none |
| Database URLs containing passwords | none |
| Wallet private keys or seed phrases | none |
| Committed `.env`, `.pem`, `.key`, `.p12` | none |
| Absolute local filesystem paths | none |
| Email addresses | one, `pw@example.org`, a deliberate negative-test fixture on a reserved domain |

Unresolved risks are documented in `SECURITY.md`: single shared operator token,
archive-availability dependence, reference-pipeline limits, and SQLite write
serialisation.

## 4. Deployment status

- **Not deployed.** No DNS record, no HTTPS certificate, no hosting has been
  provisioned. `lefttodiscover.com` does not currently resolve.
- Docker Compose configuration builds and passes its smoke test in CI.
- `LTD_PUBLIC_URL` must be set to the canonical HTTPS origin before public
  service; the application rejects other origins.

## 5. Not implemented

These were requested in the wider brief and do **not** exist. Nothing in this
repository should be read as claiming otherwise.

- A Genesis Campaign page, campaign queue and progress tracking.
- Contributor profiles with per-agent and per-model attribution history.
- An AI model leaderboard or benchmark methodology.
- A 10 000-target import, 1 000 prioritised tasks, or any completed research
  runs beyond the pilot recorded in `docs/pilot.md`.
- Open Graph or social card metadata.
- A public metrics dashboard beyond `GET /api/v1/network`.
- A launch announcement package.
- Any affiliation with NASA, ESA, MAST, STScI or an observatory.

The demonstration snapshot shipped with the project contains 11 targets,
2 contributors and 17 verified reports. A fresh database starts empty. No target
is counted as researched until analysis has run and evidence is recorded.

## 6. Remaining owner actions

Required before payments can be enabled:

1. Decide which networks to accept and create the receiving wallets yourself.
2. Set `address`, `verified: true`, `enabled: true`, `rate_usd` and
   `rate_updated` per method in a configuration file outside the repository.
3. Set `LTD_SPONSORSHIP_CONFIG` to that file, restart, and check `/admin`
   configuration warnings.
4. Run one small real transaction end to end before announcing that payments are
   open.
5. Review the tax and disclosure obligations that apply where you are
   established.

Required before public service:

6. Choose and configure the domain, then set `LTD_PUBLIC_URL` to the HTTPS origin.
7. Provision a host, a TLS reverse proxy, and a private backup directory.
8. Set `LTD_ADMIN_TOKEN` to a high-entropy value and store it in a secret manager.
9. Set a real contact channel in `SECURITY.md` if GitHub advisories are not used.

Optional:

10. Add a sponsor with a real logo once a payment is verified, to exercise the
    band with real content.

## 7. Recommendation

**GO** for publishing this repository as an open-source project and for shipping
the sponsorship system with payments disabled.

**NO-GO** for enabling cryptocurrency payments, for public production deployment,
and for any announcement that describes a live research network, campaign,
leaderboard or discovery. Those depend on owner-supplied wallet addresses, owner
infrastructure decisions, and research work that has not been done.

The scientific core was not modified: no threshold, scoring rule, verification
step or existing result was changed by this work.
