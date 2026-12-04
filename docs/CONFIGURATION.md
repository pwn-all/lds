# Configuration

## Server

Settings come from the defaults, then `<data>/config.toml`, then `LDS_*` environment variables (the last wins).

| Key | Default | Variable | Meaning |
|---|---|---|---|
| `data_dir` | `$XDG_DATA_HOME/lds`, else `~/.local/share/lds` | `LDS_DATA_DIR` | where profiles, devices, settings and secrets live |
| `host`, `port` | `127.0.0.1`, `8765` | `LDS_HOST`, `LDS_PORT` | address of the web UI and API |
| `allowed_hosts` | `[]` | `LDS_ALLOWED_HOSTS` (comma-separated) | extra `Host`/`Origin` values, for a reverse proxy in front of LDS |
| `session_ttl_hours` | 12 | — | sign-in lifetime, extended while you are active |
| `chromium_path` | found automatically | `LDS_CHROMIUM` | the LDS Chromium build to use by default |
| — | found automatically | `LDS_WEBKIT_PREFIX` | the LDS WebKit build to use |
| `android_sdk_root` | `ANDROID_SDK_ROOT`, `ANDROID_HOME` or `/opt/android-sdk` | `LDS_ANDROID_SDK_ROOT` | Android SDK |
| `android_software_fallback` | false | `LDS_ANDROID_SOFTWARE_FALLBACK` | slow Android emulation without KVM (testing only) |
| `helper_socket` | `/run/lds-helper.sock` | `LDS_HELPER_SOCKET` | the privileged helper (Linux) |
| `max_parallel_browsers`, `max_parallel_android` | 10, 2 | `LDS_MAX_PARALLEL_BROWSERS`, `LDS_MAX_PARALLEL_ANDROID` | how many run at once |
| `min_free_ram_mb`, `min_free_disk_mb` | 512, 1024 | — | a profile does not start below these |
| `start_timeout_s` | 60 | — | how long a profile may take to start |
| `snapshot_quota_mb` | 5120 | — | snapshot space per profile; the oldest go first |
| `secrets_backend` | `auto` | `LDS_SECRETS_BACKEND` | `auto` (the OS keyring when available, else an encrypted file), `keyring` or `file` |
| `master_key_passphrase_file` | — | `LDS_MASTER_KEY_PASSPHRASE_FILE` | a file (0600) with the passphrase of the encrypted secret store |
| `allow_root` | false | `LDS_ALLOW_ROOT` | allow the server to run as root (containers) |

Network checks (exit IP, GeoIP database, STUN, DNS and ping targets) are set in **Settings → Diagnostics**; LDS contacts
none of them until you do.

## Secrets

Proxy passwords and SSH or VPN keys are stored apart from the configuration: in the OS keyring when one is available,
otherwise in an encrypted file. `lds doctor` shows which store is active. To protect the file store with a passphrase
(server stopped):

```sh
lds secrets passphrase            # set or change
lds secrets passphrase --remove
```

`lds serve` then reads it from `LDS_MASTER_KEY_PASSPHRASE`, from `master_key_passphrase_file`, or asks in the terminal.
A forgotten passphrase means re-entering the secrets.

## Profiles

A profile can be written as YAML or JSON and created with `lds profile create --config FILE` or `POST /api/v1/profiles`;
the UI edits the same fields. The full schema is `config/schemas/profile.schema.json` (and `/api/docs`).

```yaml
schema_version: 1
name: QA Android Chrome
group_name: mobile
tags: [qa, android]
runtime: chromium_mobile          # chromium | chromium_mobile | android_avd
isolation: process                # process | os (Linux: own network space with a kill switch) | vm (Android)
template_id: android-chrome-phone # the template fills the identity
network_id: <network id>          # from Network Center
camera_id: <camera id>            # from Camera Studio
environment:                      # every field is optional; the template's values otherwise
  follow_exit: true               # time zone, location and languages from the network's exit
  languages: [en-US, en]
  timezone: Europe/Berlin
  noise: profile                  # profile: per-profile noise | device: none
  webgl_identity: {mode: masked}  # host | masked | device
```

Templates are in `config/templates/`; **Device Templates** in the UI imports your own.

## Networks

The same for networks (`config/schemas/network.schema.json`): `kind` is `direct`, `http`, `https`, `socks4`, `socks4a`,
`socks5`, `ssh`, `wireguard` or `openvpn` (the last two on Linux), with the server, credentials or key, and options
such as UDP for SOCKS5.

```sh
lds network create --config office-proxy.yaml
lds network test <id>
```
