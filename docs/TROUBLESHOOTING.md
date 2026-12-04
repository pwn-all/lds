# Troubleshooting

Start with `lds doctor` (works without the server) and **Diagnostics → Run doctor** in the UI: each failed line says
what is missing and how to fix it. Logs: `<data>/logs/server.log`, a profile's `<data>/profiles/<id>/logs/`, a
camera's `<data>/cameras/<id>/ffmpeg.log`, the helper's `journalctl -u lds-helper` (Linux).

| Symptom | What to do |
|---|---|
| `lds doctor`: no verified Chromium build; a profile does not start with `no_browser` | build LDS Chromium ([native/chromium](../native/chromium/README.md)) and press Settings → Browser builds → Refresh; a stock Chrome or Chromium is never used |
| `build_unverified` | the build's files no longer match its manifest: install it again with the build recipe instead of copying files by hand |
| A Safari or iPhone session does not start: `webkit_unavailable` | build LDS WebKit ([native/webkit](../native/webkit/README.md)); on Windows set `LDS_WEBKIT_PREFIX` to the build |
| `No usable sandbox!` in the profile's log (Ubuntu) | install the AppArmor profile for your build ([INSTALL.md](INSTALL.md#chromium-sandbox-ubuntu-2310)) |
| `refusing to run the LDS server as root` | run `lds serve` as a regular user; `--allow-root` only in containers |
| 421 `bad_host`, 403 `bad_origin` or `csrf` behind a reverse proxy | add the public name to `allowed_hosts` ([CONFIGURATION.md](CONFIGURATION.md)) |
| `helper_unavailable` (OS isolation, WireGuard, OpenVPN, system-wide cameras) | install and start `lds-helper` ([INSTALL.md](INSTALL.md#privileged-helper-linux)); these are Linux-only |
| OpenVPN import refused (`ovpn_forbidden`, `ovpn_file_reference`) | the file runs scripts or refers to other files: keep only the connection settings and put keys and certificates inline |
| SSH: `ssh_host_key_unknown` | confirm the server's key in the network's settings |
| SOCKS5 UDP: `udp_associate_unsupported` or "connection not allowed by ruleset" | the proxy carries no UDP: WebRTC and HTTP/3 then go over TCP or are left out; use a proxy with UDP if you need them |
| A network test shows no exit IP or place | set an IP-echo URL and, for the place, a GeoIP database in Settings → Diagnostics |
| Profile shows `HeadlessChrome` or an 800×600 screen | install `xvfb` (Linux servers without a display), or run the server in your desktop session |
| `window_exceeds_screen` on Windows or macOS | the profile's window is larger than your screen: pick a smaller viewport or run headless |
| An identity of another OS shows missing fonts (`fonts.missing_files`) | import that OS's fonts: `lds fonts import PATH --platform mac\|windows` ([GUIDE.md](GUIDE.md#7-fonts)) |
| An Android profile does not start: `android_fonts_missing` | `lds fonts fetch` (Windows and macOS hosts) |
| Android device does not boot | Linux needs `/dev/kvm` and access to it (`kvm` group); check `<data>/android/logs/` |
| 422 `password_required`, 403 `bad_password` at start | the profile has a password: enter it at start |
| Profile in `ERROR`: "the profile's data stays unencrypted until…" | encrypting again failed (disk full, browser still running): free space, stop it; the next run or restart encrypts it |
| `profile data is in use by another process` | another LDS or browser has the profile open: stop it first |
| A Device Lab row is `UNSUPPORTED` | the reason column says what this host or build lacks; **Capabilities** lists it per parameter |
| A Device Lab row is `MISMATCH` | the engine shows something else than the device: the report's reason says what; run the session again on a host that matches the device's class if the reason names the host |
| Camera shows nothing | check the source in Camera Studio (preview) and `<data>/cameras/<id>/ffmpeg.log`; `ffmpeg` must be installed or the `media` extra |
