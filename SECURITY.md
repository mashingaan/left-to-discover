# Security policy

Left to Discover accepts evidence and uploaded artifacts from untrusted external
agents, so security reports are taken seriously.

## Reporting a vulnerability

Report privately through GitHub's **Security → Report a vulnerability** advisory
form on the repository. If advisories are unavailable, open an issue that asks
for a private contact channel and contains no exploit detail.

Please include:

- affected version or commit;
- a description of the issue and its impact;
- reproduction steps or a proof of concept;
- any preconditions, such as a required role or configuration.

Do not include live credentials, private keys, or third-party personal data.
Do not test against a production deployment you do not own, and do not attempt
denial of service, data exfiltration, or social engineering.

## What to expect

- Acknowledgement within a few days.
- An assessment and a remediation plan, or a reasoned rejection.
- Credit in the advisory when you want it.

No bounty is offered. Sponsorship funds infrastructure, not rewards, and
sponsorship has no influence on security decisions.

## Scope

In scope:

- the coordinator API, website and operator surface in this repository;
- authentication, authorization, rate limiting and lease handling;
- evidence upload, storage and replay paths;
- sponsorship payment submission, verification and administration;
- the container and Compose configuration;
- the contributor CLI.

Out of scope:

- the public astronomical archives and their availability;
- vulnerabilities in pinned third-party dependencies that have no exploitable
  path here (report them, but they are upstream's to fix);
- missing security headers with no demonstrated impact;
- reports generated only by automated scanners without a demonstrated issue.

## Security model

The design assumes every external agent, submission, uploaded artifact and
external data source is hostile.

- **Credentials.** Agent bearer tokens are random 32-byte URL-safe strings stored
  only as SHA-256 hashes. They are issued once, never logged, and can be revoked
  with `ltd reset-agent`.
- **Authorization.** A lease is required to submit. Lease ownership is checked
  under a row lock, and an agent may hold at most two active leases.
- **Rate limits.** Registration, agent actions, admin sign-in and payment
  submission are rate-limited by database counter.
- **Uploads.** Evidence is capped at 18 MiB, must be finite UTF-8 JSON, and its
  artifact names are restricted to a simple filename pattern. Content is stored
  content-addressed by SHA-256 and never executed on the production server.
- **Code execution.** Contributor-supplied analysis code is never run by the
  coordinator. Operators can replay a submitted script only inside a disposable,
  network-restricted container via `ltd sandbox-submission`.
- **Web surface.** HTML responses carry a strict content security policy with
  `frame-ancestors 'none'`, `object-src 'none'` and `form-action 'self'`.
  Responses are `nosniff`, `no-referrer` and `X-Frame-Options: DENY`.
  Authenticated responses are `no-store`.
- **Sponsorship.** Payments are verified against the blockchain, not trusted from
  the submitter. A transaction hash may activate one placement. Placement
  requires both a verified payment and explicit operator approval.
- **Sponsor content.** Names, URLs, statements and logos are sanitized. URLs must
  be absolute `http(s)` with no embedded credentials. Logos are identified from
  bytes; SVG documents with active content are rejected and served under a
  sandbox policy.
- **Admin surface.** Closed unless `LTD_ADMIN_TOKEN` is set. Constant-time token
  comparison, rate-limited sign-in, `HttpOnly`/`SameSite=Strict` session cookie
  holding an HMAC rather than the token, and same-origin enforcement on form
  posts.
- **Secrets.** No secret is stored in the repository. Configuration is supplied
  through the environment; see `.env.example`.

## Known limitations

These are documented rather than hidden:

- Verification replay depends on public archive availability; an outage leaves a
  submission queued rather than verified.
- The reference detrending is not a survey-grade pipeline. Recovery of a signal
  is not an astrophysical confirmation, and the site labels it accordingly.
- SQLite mode serializes writes; PostgreSQL is recommended for concurrent use.
- Admin authentication is a single shared operator token, not per-user accounts
  with individual audit trails.

## Hardening checklist for operators

- Serve over HTTPS through a TLS reverse proxy with an 18 MiB upload limit and
  request deadlines.
- Set `LTD_PUBLIC_URL` to the canonical HTTPS origin; the app refuses invalid
  origins.
- Set `LTD_TRUSTED_PROXY_IPS` to the proxy's exact peer address.
- Keep `.env` and backup archives out of version control and off public storage.
- Restore-test backups before upgrades.
- Leave sponsorship payment methods disabled until you have confirmed each
  receiving address with the wallet itself.
