# Security

## Reporting

Found an issue? Use GitHub's private vulnerability reporting on this repo if
enabled, otherwise open a GitHub issue describing the impact — **never paste
secrets, connection strings, or API keys into a report**. Rotate any secret
that was ever committed or shared in chat; removing it from git is not enough.

## Auth model (honest)

- There are no user accounts or passwords. The only credential is an optional
  station API key (`HIL_API_KEY`, sent as `X-API-Key`, constant-time compared)
  gating every mutating endpoint. Reads stay open: this is a station console,
  and the public deployment is an intentionally open **simulator demo** so
  anyone can run the regression gate. Demo data is sample/seeded and
  resettable by design — do not store anything real in it.
- **Fail-closed on hardware:** if the backend is not the simulator, or an
  external flasher is configured, mutations are refused (503) until
  `HIL_API_KEY` is set. Use a long random key (32+ chars) and put real
  stations behind network controls (VPN/LAN/reverse proxy) as well — an API
  key over plain HTTP on a shared network is not enough.
- The dashboard keeps the API key in `sessionStorage` (this tab only), never
  `localStorage`. It is still readable by any script running on the page,
  which is why the CSP below and output escaping matter.
- `/api/docs` and `/api/openapi.json` are public on purpose (recruiter/API
  demo). They reveal the API shape, not data or secrets.

## Firmware bundle signing

- Bundles are SHA-256 checksummed. With `HIL_SIGNING_KEY` set, only bundles
  **pre-signed by the release process** (HMAC-SHA256 over the checksum) can
  be registered or flashed; unsigned/forged bundles are rejected and audited.
  The server never signs user-supplied bundles, and registry records are not
  re-sealed on deploy, so tampering with stored params breaks verification.
- Server-side presets/demo bundles are trusted files and are signed by the
  server; that path still requires the API key on hardware stations.
- HMAC is symmetric: anyone with the key can sign. Keep it in a secrets
  manager / host env vars, never in git. Asymmetric signatures are future work.

## Platform protections

- Security headers on every response: CSP (strict for the console, scoped
  jsDelivr allowance only for Swagger UI), `X-Frame-Options: DENY` +
  `frame-ancestors 'none'`, `X-Content-Type-Options: nosniff`,
  `Referrer-Policy: no-referrer`, `Permissions-Policy`, and HSTS when served
  over HTTPS (Render/Vercel terminate TLS).
- CORS is same-origin by default. Cross-origin consumers must be allowlisted
  via `HIL_CORS_ORIGINS` (specific origins, no credentials, no wildcard).
- Rate limits (per IP, in-memory per instance): 30 mutating requests/min,
  10/min for expensive gate actions (deploy/demo/reset/rollback/Cpk/re-run),
  10 failed API-key attempts/min, plus a 64 KiB request-body cap.
- Input validation: strict request schemas (unknown fields rejected), safe
  version alphabet (versions reach flasher argv, temp filenames and SCPI
  commands), bounded string/param counts, finite parameter values, bounded
  list limits. SQL is parameterized; Mongo queries use fixed fields; the
  frontend escapes all interpolated values.
- Errors return generic messages — no stack traces, file paths, webhook URLs,
  flasher commands, or instrument host/port in API/audit output.
- Secrets (`MONGODB_URI`, `HIL_API_KEY`, `HIL_SIGNING_KEY`, webhook URL)
  belong in environment variables / a secrets manager, never in git or chat.
  `.env*` and `station.json` are gitignored; `.env.example` holds placeholders
  only. Scope the Atlas database user to this app's database only.

## Honest limits

- Rate limiting is in-memory and per-instance: it resets on restart and does
  not coordinate across replicas. It blunts abuse of the free-tier demo; it
  is not a WAF. `X-Forwarded-For` is trusted for the client IP, which is
  spoofable on a direct (non-proxied) deployment — that weakens rate limits,
  never auth.
- The public demo can be mutated/reset by anyone (rate-limited). That is the
  point of the demo; never point a public, keyless deployment at real
  hardware, a real database you care about, or a webhook you care about.
- Webhook URLs and flasher commands are operator-configured (env/station
  config), not user input. Webhooks are restricted to http(s); the flasher
  runs without a shell and version substitution cannot inject extra argv.
- No audit-log tamper protection, no per-user attribution beyond the
  free-text `triggered_by`, and no TLS termination in the app itself.
