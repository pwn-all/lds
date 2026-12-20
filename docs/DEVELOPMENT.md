# Development

## Setup

```sh
python3 -m venv .venv && .venv/bin/pip install -e '.[dev,tls,keyring]'
cd frontend && npm ci && npm run build      # the UI into backend/lds/web/dist; `npm run dev` for a dev server
```

Run the server and the browser tests as a **regular user**: the browser sandbox refuses root.

## Checks before a commit

```sh
.venv/bin/ruff check backend tests scripts && .venv/bin/ruff format --check backend && .venv/bin/mypy
.venv/bin/python -m pytest -q tests/unit                    # fast, no browser
.venv/bin/python -m pytest -q tests -m chromium              # needs a built LDS Chromium (LDS_CHROMIUM=<build>/chrome)
(cd frontend && npm run typecheck && npm test)
(cd capture && npm ci && npm run typecheck && npm test)  # the capture page's collectors, the lds-capture app
```

| Test group | Needs |
|---|---|
| `tests/unit` | nothing beyond the dev install |
| marker `chromium` | an LDS Chromium build, a regular user |
| `tests/integration/test_webkit_*` | an LDS WebKit build (`LDS_WEBKIT_PREFIX`) |
| `tests/network` (root) | Linux, `ip`, `nft`, `wg`, `openvpn`; run as root |
| marker `requires_kvm` | KVM and the Android SDK |
| `tests/integration/test_reference_devices.py` | captures of real devices in `LDS_REFERENCE_CAPTURES` (never committed), the LDS engines, a regular user; every signal of a session must be the device's or say why not (`LDS_REFERENCE_REPORT=<file>` writes requested and observed values per device; `LDS_REFERENCE_FONTS=<dir>` starts each session's font library from the open fonts a deployment fetches); the registration probe is on, as in a deployment |

## Database and schemas

```sh
.venv/bin/python scripts/new_migration.py "add something" 0002     # a migration; the server applies them at start
.venv/bin/python -m lds.schemas.export config/schemas              # JSON Schemas (a test compares them with the models)
```

## Code rules

- Errors are `LdsError(code, message, hint=…)`; no silent `except: pass`.
- Secrets only through the secret manager; configurations hold references, never values.
- External commands as argument lists, never through a shell; everything from outside is validated at the boundary.
- A feature counts as done with a working backend and a test; otherwise it is reported as unavailable.
- Every new mechanism works on Linux, Windows 11+ and macOS on Apple Silicon, or says where it does not.
