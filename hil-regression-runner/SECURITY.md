# Security

- Firmware bundles are SHA-256 checksummed; with `HIL_SIGNING_KEY` set, only
  HMAC-signed bundles can flash — unsigned or forged bundles are rejected and audited.
- Secrets (`MONGODB_URI`, `HIL_SIGNING_KEY`) belong in environment variables /
  a secrets manager, never in git or chat. `.env` is gitignored.
- API responses carry security headers and request IDs for tracing.
- The public demo intentionally has no auth so recruiters can try it; do not
  point it at real hardware without adding authentication and network controls.
- Found an issue? Open a GitHub issue (no secrets in the report, please).
