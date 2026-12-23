<h1 align="center">lds-capture</h1>

<p align="center"><b>Your browser's fingerprint, explained.</b><br>
What every site can read, whether it fits together, and whether anything is faked.</p>

<p align="center">
  <a href="https://pwn-all.github.io/lds-capture/"><img alt="Live demo: GitHub Pages" src="https://img.shields.io/badge/live%20demo-GitHub%20Pages-0969da"></a>
  <a href="LICENSE"><img alt="Licence: MIT" src="https://img.shields.io/badge/licence-MIT-2ea44f"></a>
  <a href="#2-your-own-server-one-command"><img alt="Server: Python 3.10+, standard library" src="https://img.shields.io/badge/server-Python%203.10%2B%20%C2%B7%20stdlib-3776ab"></a>
  <a href="#3-docker"><img alt="Docker Compose" src="https://img.shields.io/badge/docker-compose-1d63ed"></a>
</p>

<p align="center"><a href="https://pwn-all.github.io/lds-capture/"><b>Open the live demo</b></a> ·
<a href="#quick-start">Quick start</a> · <a href="docs/DESIGN.md">Design</a> · <a href="docs/SIGNALS.md">Signal catalogue</a></p>

![lds-capture after a capture in Google Chrome on Linux: a consistent verdict with every signal listed](docs/screenshot.png)

lds-capture reads what any web page can read about a browser and its device, runs the whole collection three times,
and shows a verdict built from named signals, each with a short explanation behind its **(?)**. It is the capture
page of LDS (Local Device Studio) and exports snapshots its Device Lab imports.

<table>
<tr>
<td width="33%" valign="top"><b>Consistency</b><br>User agent, Client Hints, platform, JS engine, GPU, fonts, voices, codecs, time zone, languages, screen and input, held against each other in eleven realms.</td>
<td width="33%" valign="top"><b>Tampering</b><br>~110 fingerprinting APIs checked for hooks: <code>toString</code>, descriptors, receivers, stacks, a pristine frame's functions, the cost of a hooked getter.</td>
<td width="33%" valign="top"><b>Noise</b><br>Values that change between three runs, and known-answer images and audio read back through canvas, WebGL and offline audio.</td>
</tr>
<tr>
<td valign="top"><b>Automation</b><br><code>webdriver</code>, headless traces, driver globals, stealth-plugin leftovers, DevTools-protocol reads.</td>
<td valign="top"><b>Device hardware</b><br>Cameras, microphones, sensors, real cores against <code>hardwareConcurrency</code>, speed against real devices of the class.</td>
<td valign="top"><b>Network</b> (own server)<br>TLS ClientHello (JA3, JA4), HTTP/2 (Akamai), header order, TCP SYN (p0f), WebRTC's public address through its own STUN.</td>
</tr>
</table>

- **No analytics or tracking.** A capture in progress is kept in the browser's own storage until it ends, so that a page the browser closes can go on. The hardware detail sets two cookies and removes them: in server mode `lds=1` (it ends by itself after a minute), to see the headers of requests that carry one, and in every mode `lds_p`, to see how the browser stores a partitioned one. Server mode can save captures automatically when the operator enables `--autosave`.
  In static mode, the optional public STUN check shares your IP address with a third party.
- **Standard web APIs only**, the same in every browser: no plug-ins, no tracking libraries. The only WebAssembly is
  a few small modules written out byte by byte in the source: which proposals the engine knows, and what the processor
  answers.
- **Every verdict is explainable**: the value that was read, the rule it was held to, and why the rule exists.

## Quick start

### 1. GitHub Pages: nothing to install

Open **<https://pwn-all.github.io/lds-capture/>** and press *Capture*. The static page runs every browser-side check in
full (consistency, hardware, tampering, automation, noise, WebRTC's local candidates) and keeps the capture in your browser.

Your own copy: fork the repository and choose **Settings → Pages → Deploy from a branch → `gh-pages`, `/ (root)`**.
The `gh-pages` branch is the built page; to build it yourself, `npm ci && npm run build` (Node.js 20+) writes
`dist/`, which works on any static host and under any sub-path.

### 2. Your own server: one command

On a fresh **Ubuntu 22.04+, Debian 12+ or Fedora 41+** server with systemd, a domain whose A/AAAA record points at it,
and TCP port 80 reachable from the internet:

```sh
curl -fsSL https://raw.githubusercontent.com/pwn-all/lds-capture/main/install.sh \
  | sudo bash -s -- capture.example.org --email you@example.org
```

The script asks for the domain and the e-mail when they are missing, then:

1. installs `python3`, `openssl`, `certbot`, `p0f` and `python3-hpack` from the distribution;
2. takes the built page from the `gh-pages` branch (no Node.js; `--build` builds it from source);
3. checks that `http://DOMAIN/` reaches this machine, and stops with the reason if it does not;
4. gets a **Let's Encrypt certificate** (certbot, HTTP-01) that renews itself and restarts the server;
5. opens the ports in **ufw** or **firewalld** when one is active;
6. starts `lds-capture-app.service` and `lds-capture-app-p0f.service`;
7. tests the result through the domain (page, `/api/net`, p0f, the echo, STUN) and prints the URL and the token.

```text
==> self-test through https://capture.example.org
  ok   page: server mode
  ok   /api/net: this machine seen as 203.0.113.10
  ok   p0f: Linux 2.2.x-3.x
  ok   echo: JA4 t13d311100_e8f1e7e78f70_d41ae481755e, TCP SYN read
  ok   STUN: udp 3478: saw 203.0.113.10:50171

lds-capture runs at https://capture.example.org/
  token for Send to server: <token>
```

Run it again to update: the token, the captures and the certificate stay. To remove the units,
`/opt/lds-capture-app`, the certificate and the firewall rules it added (the captures stay):

```sh
curl -fsSL https://raw.githubusercontent.com/pwn-all/lds-capture/main/install.sh | sudo bash -s -- --uninstall
```

| Port | Use | Option |
|---|---|---|
| TCP 443 | the page, `/api/net`, `/api/submit` | `--port` |
| TCP 8443 | the network echo (its own TLS: it must see the raw ClientHello) | `--echo-port` |
| UDP 3478 | STUN (WebRTC's public address) | `--stun-port` |
| TCP 80 | Let's Encrypt's HTTP-01 check, at issuance and renewal | `--acme-port` (a web server on 80 forwards `/.well-known/acme-challenge/` to it) |

Other options: `--no-email` (register without one), `--no-p0f`, `--cert C --key K` (your own certificate),
`--staging` (Let's Encrypt's staging CA, for a dry run) and `--self-signed` (testing only, not for real use: browsers
warn). `LDS_CAPTURE_REPO=https://github.com/<you>/lds-capture` installs from a fork. On Fedora Silverblue, layer the
packages first: `rpm-ostree install python3 openssl certbot p0f`.

### 3. Docker

```sh
git clone https://github.com/pwn-all/lds-capture && cd lds-capture
DOMAIN=capture.example.org EMAIL=you@example.org docker compose up -d
docker compose exec capture cat /data/token        # the token for Send to server
```

The `certbot` service checks that `http://DOMAIN/` reaches the host, gets the Let's Encrypt certificate and renews it;
`capture` starts once the certificate is there, runs p0f and the server, and restarts itself after a renewal. Put the
variables in a `.env` file beside `docker-compose.yml` to keep them.

| Variable | Default | Meaning |
|---|---|---|
| `DOMAIN` | required | the name visitors open; its A/AAAA record points at this host |
| `EMAIL` | required, or `NO_EMAIL=1` | the Let's Encrypt account's address |
| `PORT`, `ECHO_PORT`, `STUN_PORT` | `443`, `8443`, `3478` | the page, the echo (TCP), STUN (UDP) |
| `ACME_PORT` | `80` | where certbot answers HTTP-01 |
| `P0F` | `1` | `0`: without p0f |
| `AUTOSAVE` | `0` | `1`: store every capture without a token (the page says so in a banner) |
| `STAGING`, `SELF_SIGNED` | `0` | testing only: Let's Encrypt's staging CA, or a self-signed certificate |

**Why host networking and `CAP_NET_RAW`.** p0f reads each visitor's own TCP SYN (TTL, window, options), and the
server, the echo and STUN must see the visitor's own address and port. Docker's published ports would put its NAT or
proxy in between, so both services use `network_mode: host` (Linux hosts). `CAP_NET_RAW` is for p0f's packet capture
and the echo's raw socket that reads the SYN; `CAP_NET_BIND_SERVICE` for ports below 1024; every other capability is
dropped. The Dockerfile has no architecture-specific step: it builds as it is on arm64 hosts too, or for both with
`docker buildx build --platform linux/amd64,linux/arm64 .`.

## Static page or own server

| | GitHub Pages / static host | Own server |
|---|---|---|
| Consistency, hardware, tampering, automation, noise | yes | yes |
| WebRTC's local candidates | yes | yes |
| WebRTC's public address | only through a public STUN server you tick (it sees your IP) | the server's own STUN |
| TLS ClientHello (JA3, JA4), HTTP/2 (Akamai), header order | no | yes |
| TCP SYN (p0f's signature and OS guess) | no | yes |
| *Send to server* (a token-protected inbox) | no | yes |

The static page works fully for every browser-side check. A browser cannot read its own TLS handshake, HTTP/2 frames
or TCP SYN; the *Connection* card says these need your own server, and their absence is not counted against the
browser.

## What it checks

lds-capture 1.1.0 uses collector 1.20.0. The new `render.form_controls` measurement records the box size and
computed style of 18 default controls in a blank frame, isolated from the page's styles. You can inspect it under
**Surfaces → render**. If it changes across runs, it drops out of the stable ID without a noise warning.

**Hardware detail** (an option, on by default) adds 51 observations after the three runs, in about half a minute: what a
page can *measure* beyond what it can ask. Cache sizes, fast and slow cores, the instruction set, the GPU's rounding and
raster order, hardware codecs, the display's real refresh rate, native controls and text pixels, the language data, the
headers of every kind of request. [docs/DEEP.md](docs/DEEP.md) lists each one, what it tells, and whether it is stable.

| Area | What is compared |
|---|---|
| Consistency | User agent ↔ Client Hints ↔ `navigator.platform` ↔ navigator strings ↔ the JavaScript engine and its API set ↔ features of the claimed version ↔ CPU architecture ↔ GPU (renderer, shader backend, limits) ↔ fonts (system font, family count, Windows 11 and Office families) ↔ system font keywords and colors ↔ speech voices ↔ codecs and content protection ↔ permissions ↔ time zone ↔ languages ↔ screen, window and input; CSS media queries against JavaScript; workers and frames against the page |
| Device hardware | Cameras (how many, which way they face, names, torch/zoom/focus), microphones and speakers, motion sensors, speed against real devices of the class, real cores against `hardwareConcurrency`, timer resolution |
| Tampering | ~110 fingerprinting APIs in eleven JavaScript realms (page, frames, a sandboxed frame, workers): `Function.prototype.toString`, names, own keys, descriptors, receiver checks, error stacks, a fresh frame's pristine functions; WebGL answers a native engine never gives; the cost of a hooked getter |
| Automation | `navigator.webdriver`, headless user agents, driver globals, stealth-plugin traces, the notification-permission quirk, missing `window.chrome`/plugins, SwiftShader in workers, DevTools-protocol console reads, like-headless hints |
| Noise | Values that change between the three runs; known images and samples read back through `getImageData()`, `toDataURL()`, OffscreenCanvas, WebGL's `readPixels`, audio buffers and an offline render; element rects across APIs |
| Network (server) | TLS ClientHello (JA3, JA4, GREASE, every field in order) and HTTP/2 (Akamai fingerprint) against the browser family, headers and Client Hints against JavaScript in every realm, TCP SYN (p0f signature and p0f's own OS guess), the WebRTC public address through the server's STUN and candidates without one |

[docs/DESIGN.md](docs/DESIGN.md) explains how the page collects and judges. [docs/SIGNALS.md](docs/SIGNALS.md) catalogues
every inconsistency signal, with the real devices that show it anyway and the check here that covers it.

## How the three runs work

The whole collection runs three times, each time in fresh workers and frames. Every value is split into its leaves
and compared across the runs.

For each number (timings, latencies, sizes, benchmark medians) with readings *x₁…xₙ*:

```
AVG        = mean(x)
Q1, Q3     = quantiles 0.25 and 0.75 (linear interpolation)
IQR        = Q3 − Q1
± threshold = max( (Q3 + 1.5·IQR) − AVG,  AVG − (Q1 − 1.5·IQR) )      (0 when all readings are equal)
cv         = stdev / mean
unstable   ⇔ cv > 0.15, or ≥ 25 % of readings outside the fences with cv > 0.05
```

These are the formulas LDS's Device Lab uses for its benchmarks, so a later reading outside *AVG ± threshold* is an
outlier by the same rule.

- **Measurements** (timings, latency, refresh rate, live readings such as battery or network estimates) are expected
  to vary; they get AVG ± threshold.
- **Noise / randomisation**: a value that should never change (a canvas or audio hash, a WebGL readback, a list)
  and does change between runs. That is a browser's anti-fingerprinting (Brave, Safari's protection) or an
  antidetect's per-read jitter.
- **Static noise** (the same seed on every read) cannot show between runs; the known-answer tests catch it: an image
  whose pixels all differ from their neighbours must come back unchanged through `getImageData()` and `toDataURL()`,
  and an offline-rendered constant 0.1 must stay `float32(0.1)`.

## Export for LDS

**Export for LDS** downloads the first run's snapshot as an `lds.device-snapshot` document (schema 1, collector
version in the file), exactly what LDS's Device Lab imports: **Device Lab → Import**, or
`POST /api/v1/device-lab/import`. LDS validates it again on import.

**Export JSON** downloads `lds-capture.report` v1: all three runs, the realms, the server's view, the analysis.
**Send to server** posts `{snapshot, report}`; the server stores it as a capture run that LDS imports as it is.

## Privacy

- The camera and microphone checks read device names, controls and formats. The page keeps no image or sound.
  Desktop browsers that support Local Font Access can include a full list of installed fonts with your permission.
- Static mode keeps captures in your browser. If you enable the public STUN check, that service sees your IP address.
- Server mode uses the page's own server for network checks. By default, the server stores a capture only when
  you press *Send to server* with a token. The report includes the stable ID computed in your browser.
- *Hardware detail* keeps the times, positions, sizes and pressure of the first taps and pointer moves on the page (up to
  400 of each kind) and 1.5 seconds of motion sensor readings where the device gives them: no keys, no text, no location, no compass heading.
  A desktop Chromium asks for the list of screens; iOS asks for motion. Refusing either leaves only that value out.
- In server mode the page asks its own server for the headers of its own requests (`/api/headers`). They stay in memory
  only: until the page has read them, or until 100 newer captures.
- With `--autosave`, a banner announces automatic storage. The page requests camera and microphone access on
  opening and starts a capture on the first tap or keypress, or after eight seconds. It sends the snapshot and
  report automatically after the three runs, and the complete capture again after the hardware detail: the two files
  share a `capture` id, and the second one names the first (`replaces`). If you grant font
  access later, the page can save an updated copy.

## Server reference

`server/server.py` is the whole server: Python 3.10+, standard library only (`python3-hpack` adds HTTP/2 header
names). `install.sh` and the Docker image run it with these flags; it runs by hand the same way, e.g.
`python3 server/server.py --home ./state --port 8443 --cert C --key K --origin https://host:8443 --echo-port 8444
--stun-port 3478`.

| Flag | Default | Meaning |
|---|---|---|
| `--home DIR` | — | state: `token`, `compare-tokens`, `inbox/`, `inbox-compare/` |
| `--dist DIR` | `../dist` | the built page |
| `--bind`, `--port` | `127.0.0.1`, `8443` | where the page listens |
| `--cert`, `--key` | — | the page's TLS; without them plain HTTP (behind a reverse proxy) |
| `--behind-proxy` | off | take the client address from `X-Forwarded-For` (loopback peers only) |
| `--public-bind ADDR` | `--bind` | where the echo and STUN listen (behind a proxy: `0.0.0.0`) |
| `--origin URL` | — | the page's public origin (`https://host[:port]`), needed for the echo and STUN |
| `--echo-port`, `--echo-cert`, `--echo-key` | off | the network echo's TLS port and certificate (default: `--cert`) |
| `--syn` | off | record each connection's TCP SYN (needs `CAP_NET_RAW`) |
| `--quic` | off | read QUIC Initials (needs the `cryptography` package) |
| `--loopback-origins` | off | the echo answers a page on the visitor's own `http://127.0.0.1` or `localhost` too: LDS's Device Lab verify page, when LDS names this echo (Settings → Diagnostics `tls_echo_url`); HTTP/2 needs `python3-hpack` to read that page's origin |
| `--stun-port` | off | the STUN responder's UDP port |
| `--p0f-socket PATH` | off | p0f's API socket (`p0f -s PATH`) |
| `--autosave` (or `LDS_CAPTURE_AUTOSAVE=1`) | **off** | a collection page: every capture is stored without a token, the page asks for the camera on open, starts a capture by itself and shows a bottom banner saying that everything is stored |
| `--rate N` | 30 | submissions one client address (IPv6: per /64) may store per hour; raise it when many devices share one network's address |

Server-side limits: 4 MiB per submission and 30 seconds plus one per 14 KiB of it, 30 submissions per client address (IPv6: per /64) per hour
(`--rate`), 8 submissions handled at a time (then 503), 256 connections, 5000 runs per inbox, and nothing is written when
the disk would keep less than 512 MiB free. Short-lived tokens are lines `<token> <expiry, unix seconds>` in `<home>/compare-tokens`, read on every
request (delete a line to revoke); their runs go to `inbox-compare/`.

## FAQ and limits

**Why no IP geolocation?** It needs a database (MaxMind, DB-IP, IPinfo) whose licence and update cadence the person
running the server has to choose; shipping one would also make the static page call a third party. Without it the
"time zone matches the IP's region" check is not made.

**Why does my real browser get warnings?** Some signals are probabilistic: a VPN changes the TCP/p0f and WebRTC rows,
privacy browsers add noise on purpose, and the speed ranges come from a small set of real devices. Each row says what
it compared; read it as evidence, not as a judgement of the person.

**Does it detect every antidetect browser?** No. Browsers whose engine itself reports another device leave no
JavaScript traces; what remains are the cross-surface contradictions this page lists.

**Which browsers are supported?** Current Chromium-based browsers and Safari (macOS and iOS), on phones and desktops.

**How do I run the tests?** `npm test` (the TypeScript logic), `python3 -m unittest discover -s tests` (the server,
with recorded Chrome and Safari handshakes), `npm run typecheck`.

## Disclaimer

lds-capture is for lawful research, testing, education and privacy awareness only. It is published as source code,
without warranty, and you alone are responsible for how you deploy and use it; third-party names are trademarks of
their owners, and test results describe specific tests on specific dates. If your server collects captures from other
people's devices (above all with `--autosave`), you are the controller of that data. Read the full
[DISCLAIMER.md](DISCLAIMER.md) before use.

## Licence and acknowledgements

MIT — see [LICENSE](LICENSE). Third-party terms: [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

