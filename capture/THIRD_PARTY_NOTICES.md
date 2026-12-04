# Third-party notices

lds-capture is under the MIT License ([LICENSE](LICENSE)). Its code is written for it or comes from LDS (Local Device
Studio, MIT, the same authors). Nothing is vendored from other projects; the runtime dependency is Vue.

## Dependencies (npm)

| Package | Use | License |
|---|---|---|
| vue | the page | MIT, Copyright (c) 2018-present Yuxi (Evan) You and Vue contributors |
| vite, @vitejs/plugin-vue, typescript, vue-tsc | build and type check only (not in the built page) | MIT; TypeScript: Apache-2.0 |

The built `dist/` contains Vue's runtime (MIT, Copyright (c) 2018-present Yuxi (Evan) You and Vue contributors); the
published page carries this file and LICENSE next to it.

## Data and methods from elsewhere

| Where | What | Source | Terms |
|---|---|---|---|
| `src/core/collect/mixvisit.ts` | The list of 58 media types and the recipe of MixVisit's "Mime Types" entry (canPlayType, MediaSource and MediaRecorder answers, SHA-256 of the JSON), as checker pages that use MixVisit show it, re-implemented; no code copied | MixVisit (github.com/mixvisit-service/mixvisit, MIT) | a list of standard media type strings and a measuring method |
| `server/tls_echo.py` (the same file as LDS's `backend/lds/diagnostics/tls_echo.py`) | JA3 (Salesforce, BSD-3-Clause method), JA4 (FoxIO, BSD 3-Clause), the Akamai HTTP/2 fingerprint format (Black Hat EU 2017 paper), p0f v3's SYN signature format | own implementations of published formats | The file also computes a JA4T string (FoxIO License 1.1: non-commercial, no hosted service); `server/server.py` removes it from every answer |
| p0f (not included) | the server talks to an installed p0f over its API socket | p0f 3.09b, Michal Zalewski | LGPL; run as a separate program from the distribution |
| `public/realm-probe.js`, `src/app/checks.ts` | Ideas for tampering, headless and consistency checks | CreepJS (MIT, by abrahamjuliot; the name "CreepJS" is not used for this project), FingerprintJS (MIT from v5), BotD (MIT), sannysoft, Incolumitas, BrowserLeaks, Pixelscan, iphey, BrowserScan (behaviour only) | ideas, no code; see docs/DESIGN.md |
| `src/app/speed-ranges.json` | Per-class ranges (fastest and slowest median per benchmark, rounded outwards, with the number of devices and runs) aggregated by `scripts/speed_ranges.py` from LDS's own capture runs of real devices; no run itself is included | LDS | data |
| `tests/fixtures/*.hex` | A TLS ClientHello and HTTP/2 preface of Chromium 158 and of curl_cffi's safari270 profile, recorded by LDS | — | test data |
