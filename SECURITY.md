# Security

## Reporting a vulnerability

Please report security problems privately through GitHub's **Security → Report a vulnerability** on this repository,
not in a public issue, and do not publish a working exploit before a fix. Include the version (commit), the OS and
what an attacker gains. LDS has no bug bounty.

## In short

- The server listens on `127.0.0.1` by default; the API checks `Host`, `Origin` and a CSRF token, cookies are
  `HttpOnly; SameSite=Strict`, there is no CORS. First setup needs a one-time token from a 0600 file.
- Secrets (proxy passwords, SSH and VPN keys) are kept apart from configuration, in the OS keyring or an AES-256-GCM
  store with an optional passphrase; the API never returns their values.
- Browser profiles can be sealed with a per-profile password (X25519 + AES-256-GCM) while closed.
- `lds serve` and the browsers run as a regular user with the browser sandbox on; only the optional privileged
  helper (Linux) runs as root, with a fixed set of operations and an allow-list of users.
- Browser automation connects only through an authenticated API connection: no debugging port is opened.
- Imports (profiles, networks, Device Lab bundles, fonts, media) are parsed without executing code, with size, path and
  schema checks.
- No telemetry and no update checks; an offline test counts the control plane's packets (zero).
