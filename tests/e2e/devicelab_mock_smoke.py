"""Device Lab pages against a mocked API (no LDS server): each page renders its key elements, the main actions send
the right requests, and no page error or console error happens. review_fixes() then checks the frontend review fixes
(report rows, 422s, 404 pages, LAN labels, 390 and 768 px dark layouts) one named check at a time.

    cd frontend && npm run build
    .venv/bin/python tests/e2e/devicelab_mock_smoke.py [--screenshots DIR]

The built SPA (backend/lds/web/dist) is served by http.server and every /api/v1 request is answered by
page.route. Responses are built from tests/fixtures/devicelab/*.json with the backend's own models, validator and
resolver, so their shapes follow the API. Standalone like ui_smoke.py (not collected by pytest).
"""

from __future__ import annotations

import argparse
import functools
import json
import re
import sys
import threading
from http.server import HTTPServer, SimpleHTTPRequestHandler
from pathlib import Path
from typing import Any, Literal
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import Browser, FilePayload, Page, Route, WebSocketRoute, expect, sync_playwright
from pydantic import ValidationError

from lds.devicelab import open_fonts
from lds.devicelab.capabilities import matrix
from lds.devicelab.profiles import REFUSED
from lds.devicelab.resolve import HostInfo, resolve
from lds.devicelab.schemas import (
    Calibration,
    ConfigurationSettings,
    DeviceOut,
    DeviceSnapshotDoc,
    LabProfileCreate,
    LabProfileOut,
    LabProfileUpdate,
    PerformanceSettings,
    ReportRow,
    SessionOut,
    SnapshotOut,
    WebGLSettings,
    canonical_sha256,
)
from lds.devicelab.validator import os_name, validate_profile, validate_snapshot
from lds.schemas.environment import BrowserEnvironmentConfig
from lds.services.profiles import stored_env

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = ROOT / "tests" / "fixtures" / "devicelab"
DIST = ROOT / "backend" / "lds" / "web" / "dist"
TS = "2026-11-14T10:00:00Z"
NAMES = ("windows_chrome_nvidia", "macos_safari_m1", "android_chrome")
HOST = HostInfo(
    host_os="linux",
    build={
        "id": "lds-157",
        "version": "157.0.7400.0",
        "major": 157,
        "features": ["color_depth", "device_memory", "webgl_caps", "webgl_identity", "profile_noise"],
    },
    pulseaudio=True,
    font_families={"DejaVu Sans", "DejaVu Serif", "Arial", "Liberation Sans"},
    name="lds-host",
)


def lst(items: Any) -> dict[str, Any]:
    items = list(items)
    return {"items": items, "total": len(items)}


class Fake:
    """The API state the pages see, and the mutating requests they sent."""

    def __init__(self) -> None:
        self.docs = {
            f"snap-{n}": DeviceSnapshotDoc.model_validate_json((FIXTURES / f"{n}.json").read_text()) for n in NAMES
        }
        self.snapshots = {
            sid: self.snapshot(sid, sid.replace("snap-", "dev-"), doc, "import" if "android" in sid else "capture")
            for sid, doc in self.docs.items()
        }
        statuses = {k: v["validation_status"] for k, v in self.snapshots.items()}
        win = "snap-windows_chrome_nvidia"
        specs = {
            "prof-office": LabProfileCreate(
                name="Office PC",
                source_snapshot_id=win,
                performance_settings=PerformanceSettings(mode="relative"),
                # GPU identity host, which the page then switches to device (a new profile's default is auto)
                configuration_settings=ConfigurationSettings(webgl=WebGLSettings(identity="host")),
            ),
            # saved before the platform rule: a Windows profile with a Mac's GPU, now INVALID
            "prof-mixed": LabProfileCreate(
                name="Mixed GPU",
                source_snapshot_id=win,
                configuration_settings=ConfigurationSettings(sources={"gpu": "snap-macos_safari_m1"}),
            ),
        }
        self.specs = specs
        self.profiles = {
            pid: LabProfileOut(
                id=pid,
                profile_version=3,
                validation_status=(rep := validate_profile(spec, self.docs, HOST, statuses)).status,
                validation=rep.model_dump(mode="json"),
                archived_at=None,
                created_at=TS,
                updated_at=TS,
                composite=bool(spec.configuration_settings.sources),
                device_id="dev-windows_chrome_nvidia",
                **spec.model_dump(mode="json"),
            ).model_dump(mode="json")
            for pid, spec in specs.items()
        }
        self.devices = {
            sid.replace("snap-", "dev-"): DeviceOut(
                id=sid.replace("snap-", "dev-"),
                **doc.device.model_dump(),
                archived_at=None,
                created_at=TS,
                updated_at=TS,
                snapshot_count=1,
                last_captured_at=doc.captured_at,
                last_validation_status=statuses[sid],
                profile_ids=list(self.profiles) if sid == win else [],
            ).model_dump(mode="json")
            for sid, doc in self.docs.items()
        }
        self.sessions = {
            s["id"]: s
            for s in (
                self.session("sess-1", "running"),
                self.session("sess-2", "stopped"),
                self.session("sess-3", "starting", identity="masked"),
            )
        }
        # job-2: the start of sess-3, still running when the pages load (a reload must still show and cancel it)
        self.jobs = {
            "job-1": self.job("job-1", "device_lab.session", "succeeded", {}),
            "job-2": self.job("job-2", "device_lab.session", "running", {"session_id": "sess-3"}),
            "job-3": self.job("job-3", "device_lab.calibrate", "succeeded", {"session_id": "sess-1"}),
        }
        self.lan: dict[str, Any] = {"active": False, "addresses": ["192.168.1.20"], "stopped": "expired"}
        self.browser_profiles: dict[str, dict[str, Any]] = {}  # the regular profile editor's Privacy tab
        self.ws: WebSocketRoute | None = None
        self.sent: list[tuple[str, str, Any]] = []
        self.unknown: list[str] = []

    @staticmethod
    def snapshot(sid: str, device_id: str, doc: DeviceSnapshotDoc, origin: str) -> dict[str, Any]:
        rep = validate_snapshot(doc)
        return SnapshotOut(
            id=sid,
            device_id=device_id,
            schema_version=1,
            captured_at=doc.captured_at,
            collector_version=doc.collector_version,
            origin=origin,
            sha256=canonical_sha256(doc),
            validation_status=rep.status,
            validation=rep.model_dump(mode="json"),
            note="",
            created_at=TS,
            data=doc.model_dump(mode="json"),
            os_family=os_name(doc),
        ).model_dump(mode="json")

    def refused(self, spec: LabProfileCreate) -> tuple[int, Any] | None:
        """The API's 422 for what a profile may not take (LabProfiles.validate with refuse)."""
        bad = [i for i in validate_profile(spec, self.docs, HOST).issues if i.code in REFUSED]
        if not bad:
            return None
        details = [{"loc": ["body", *(i.parameter or "").split(".")], "msg": i.message, "type": i.code} for i in bad]
        return 422, {"code": bad[0].code, "message": "; ".join(i.message for i in bad), "details": details}

    @staticmethod
    def job(jid: str, kind: str, status: str, params: dict[str, Any]) -> dict[str, Any]:
        done = status != "running"
        return {
            "id": jid,
            "kind": kind,
            "status": status,
            "progress": 1 if done else 0.05,
            "message": None if done else "creating the browser profile",
            "params": params,
            "result": {} if done else None,
            "error": None,
            "created_at": TS,
            "started_at": TS,
            "finished_at": TS if done else None,
        }

    def send(self, event: dict[str, Any]) -> None:
        """A server event over the (mocked) event socket."""
        if self.ws:
            self.ws.send(json.dumps(event))

    def emit(self, entity: str, ident: str, action: str) -> None:
        self.send({"type": "device_lab.changed", "entity": entity, "id": ident, "action": action})

    def session(self, sid: str, status: str, identity: Literal["device", "masked"] = "device") -> dict[str, Any]:
        # frozen at start: an earlier version of Office PC with a GPU identity and profile noise
        cfg = ConfigurationSettings(webgl=WebGLSettings(identity=identity), noise="profile", noise_seed="5eed" * 8)
        spec = self.specs["prof-office"].model_copy(update={"configuration_settings": cfg})
        res = resolve(spec, self.docs, HOST)
        outcome = {"APPLY": "APPLIED", "UNSUPPORTED": "UNSUPPORTED", "INFO": "INFO", "NOT_REQUESTED": "NOT_REQUESTED"}
        rows = []
        for r in res.rows:
            result = "INFO" if r.parameter == "fingerprint.noise" else outcome[r.plan]  # as report.build_report
            row = ReportRow(**r.model_dump(exclude={"plan"}), observed=r.requested, result=result)
            if r.parameter == "display.color_depth":  # one honest mismatch
                row = row.model_copy(update={"observed": 30, "result": "MISMATCH", "reason": "the page reported 30"})
            rows.append(row.model_dump(mode="json"))
        summary: dict[str, int] = {}
        for out in rows:
            summary[out["result"]] = summary.get(out["result"], 0) + 1
        cal = Calibration(
            host=HOST.key,
            target_snapshot_id="snap-windows_chrome_nvidia",
            rate=1.0,
            error=0.0,
            tolerance=0.25,
            status="unsupported",
            iterations=[
                {
                    "rate": 1.0,
                    "error": 0.64,  # int_arith v2: this host 11.2 ms, the Windows fixture 6.85 ms
                    "benchmarks": {"cpu.int_arith": {"measured": 11.2, "target": 6.85, "error": 0.64}},
                }
            ],
            measured_at=TS,
        )
        return SessionOut(
            id=sid,
            profile_id="prof-office",
            profile_version=3,
            profile_doc={
                "profile": spec.model_dump(mode="json"),
                "resolved": res.to_dict(),
                "host": HOST.summary(),
            },
            browser_profile_id="bp-1" if status == "running" else None,
            base_profile_id=None,
            keep_browser_profile=False,
            status=status,
            status_reason=None,
            runtime_version={"lds": "0.1.0", "build": HOST.build},
            start_time=TS,
            end_time=None if status == "running" else TS,
            application_results={"env": res.to_dict()["env"]},
            benchmark_results={"calibration": cal.model_dump(mode="json")},
            validation_report={"rows": rows, "summary": summary},
            created_at=TS,
        ).model_dump(mode="json")

    def compare(self, ids: list[str]) -> tuple[int, dict[str, Any]]:
        if missing := [i for i in ids if i not in self.snapshots]:
            return 404, {"code": "not_found", "message": f"snapshot not found: {', '.join(missing)}"}
        benches: dict[tuple[str, int], list[dict[str, Any]]] = {}
        for sid in ids:
            for b in self.docs[sid].benchmarks:
                st = b.stats
                benches.setdefault((b.name, b.version), []).append(
                    {
                        "snapshot_id": sid,
                        "median": st.median if st else None,
                        "p95": st.p95 if st else None,
                        "cv": st.cv if st else None,
                        "stability": b.stability,
                        "correct": b.correct,
                    }
                )
        for values in benches.values():
            base = next((v["median"] for v in values if v["median"]), None)
            for v in values:
                v["ratio"] = v["median"] / base if base and v["median"] is not None else None
        return 200, {
            "snapshots": [
                {
                    "id": i,
                    "device_id": self.snapshots[i]["device_id"],
                    "device_name": self.docs[i].device.name,
                    "captured_at": self.snapshots[i]["captured_at"],
                    "validation_status": self.snapshots[i]["validation_status"],
                }
                for i in ids
            ],
            "benchmarks": [{"name": n, "version": v, "values": vals} for (n, v), vals in sorted(benches.items())],
            "observations": [
                {
                    "category": "cpu",
                    "name": "logical_processors",
                    "values": [
                        {
                            "snapshot_id": i,
                            "value": self.docs[i].value("cpu", "logical_processors"),
                            "status": "available",
                        }
                        for i in ids
                    ],
                }
            ],
        }

    def browser_profile(self, method: str, pid: str | None, body: Any) -> tuple[int, Any]:
        """A regular browser profile; its environment goes through the backend's schema and seed rules."""
        if method == "POST":
            pid = f"bp-{len(self.browser_profiles) + 1}"
            self.browser_profiles[pid] = {
                **body,
                "id": pid,
                "environment": stored_env(BrowserEnvironmentConfig.model_validate(body["environment"])),
                "status": "CREATED",
                "status_reason": None,
                "isolation_effective": None,
                "validation_state": "valid",
                "validation": {"state": "valid", "issues": [], "params": {}},
                "archived_at": None,
                "created_at": TS,
                "updated_at": TS,
                "last_started_at": None,
                "last_stopped_at": None,
            }
            return 201, self.browser_profiles[pid]
        assert pid is not None
        prof = self.browser_profiles[pid]
        if method == "PATCH":
            if (env := body.get("environment")) is not None:  # as services/profiles.py: an explicit null seed is new
                if "noise_seed" not in env:
                    env = {**env, "noise_seed": prof["environment"].get("noise_seed")}
                body = {**body, "environment": stored_env(BrowserEnvironmentConfig.model_validate(env))}
            prof.update(body)
        return 200, prof

    def answer(self, method: str, path: str, query: dict[str, list[str]], body: Any) -> tuple[int, Any]:
        p = path.removeprefix("device-lab/")
        if method != "GET":
            self.sent.append((method, path, body))
        if path == "auth/status":
            return 200, {"setup_required": False, "authenticated": True, "user": "admin", "csrf_token": "x"}
        if path == "capabilities":
            return 200, {"host_os": "linux", "capabilities": []}
        if path in ("networks", "cameras", "device-templates", "browser-builds"):
            return 200, []
        if path == "profiles" and method == "GET":
            return 200, lst(self.browser_profiles.values())
        if path == "profiles/groups":
            return 200, []
        if path == "profiles":  # POST: a new one
            return self.browser_profile(method, None, body)
        if m := re.fullmatch(r"profiles/(bp-[\w-]+)", path):
            return self.browser_profile(method, m[1], body)
        if path == "jobs":
            return 200, list(self.jobs.values())
        if m := re.fullmatch(r"jobs/([\w-]+)", path):
            return 200, self.jobs[m[1]]
        if not path.startswith("device-lab/"):
            self.unknown.append(f"{method} {path}")
            return 404, {"code": "not_found", "message": path}
        if method == "GET":
            if p == "capabilities":
                return 200, matrix(HOST)
            if p == "devices":
                return 200, lst(self.devices.values())
            if p == "snapshots":
                return 200, lst({**s, "data": None} for s in self.snapshots.values())
            if m := re.fullmatch(r"snapshots/([\w-]+)", p):
                return 200, self.snapshots[m[1]]
            if m := re.fullmatch(r"snapshots/([\w-]+)/observations", p):
                return 200, lst(o.model_dump(mode="json") for o in self.docs[m[1]].observations) | {"errors": []}
            if p == "profiles":
                return 200, lst(self.profiles.values())
            if m := re.fullmatch(r"profiles/([\w-]+)", p):
                return 200, self.profiles[m[1]]
            if m := re.fullmatch(r"profiles/([\w-]+)/resolved", p):
                return 200, resolve(self.specs[m[1]], self.docs, HOST).to_dict() | {"host": HOST.summary()}
            if re.fullmatch(r"profiles/([\w-]+)/history", p):
                return 200, lst(
                    [
                        {
                            "id": 2,
                            "ts": TS,
                            "actor": "admin",
                            "action": "device_lab.profile.update",
                            "outcome": "ok",
                            "details": {"fields": ["name"], "profile_version": 3},
                        },
                        {
                            "id": 1,
                            "ts": TS,
                            "actor": "admin",
                            "action": "device_lab.profile.create",
                            "outcome": "ok",
                            "details": {"name": "Office PC"},
                        },
                    ]
                )
            if p == "compare":
                return self.compare(query["snapshot_ids"][0].split(","))
            if p == "sessions":
                return 200, lst(self.sessions.values())
            if m := re.fullmatch(r"sessions/([\w-]+)", p):
                return 200, self.sessions[m[1]]
            if p == "lan-capture":
                return 200, self.lan
            if p == "inbox":
                d = self.docs["snap-android_chrome"]
                return 200, lst(
                    [
                        {
                            "id": "0" * 8 + "-0000-4000-8000-" + "0" * 12,
                            "received_at": TS,
                            "remote": "192.168.1.31",
                            "device": d.device.model_dump(),
                            "captured_at": TS,
                            "size": 33788,
                        }
                    ]
                )
            if p == "fonts/open":  # the open font sets (lds fonts fetch), none in the library yet
                return 200, open_fonts.summary({})
            if p == "fonts":
                font = {
                    "name": "Inter.ttf",
                    "size": 310000,
                    "families": ["Inter"],
                    "faces": [{"family": "Inter", "style": "Regular", "postscript_name": "Inter-Regular"}],
                }
                return 200, {**lst([font]), "available_families": sorted(HOST.font_families | {"Inter"})}
        if method == "DELETE" and p == "devices/dev-windows_chrome_nvidia":
            return 409, {
                "code": "conflict",
                "message": "lab profiles Mixed GPU use the snapshot (composed category or throttling target)",
                "hint": "change or delete those profiles first",
            }
        if method == "POST" and p == "devices":
            return 201, {**self.devices["dev-macos_safari_m1"], "id": "dev-new", **body}
        if method == "PATCH" and (m := re.fullmatch(r"snapshots/([\w-]+)", p)):
            self.snapshots[m[1]] = {**self.snapshots[m[1]], "note": body["note"]}
            self.emit("snapshot", m[1], "note")
            return 200, self.snapshots[m[1]]
        if method == "POST" and p == "snapshots" and "doc" in body:  # Device Capture: the real collector's output
            doc = DeviceSnapshotDoc.model_validate(body["doc"])
            did = body.get("device_id") or "dev-captured"
            self.snapshots["snap-captured"] = self.snapshot("snap-captured", did, doc, "capture")
            if did not in self.devices:
                self.devices[did] = {**self.devices["dev-macos_safari_m1"], **doc.device.model_dump(), "id": did}
            self.emit("snapshot", "snap-captured", "create")
            return 201, self.snapshots["snap-captured"]
        if method == "POST" and p == "snapshots":  # from the LAN inbox
            return 201, {**self.snapshots["snap-android_chrome"], "data": None}
        if method == "POST" and p == "profiles":  # the editor's "Save as new profile"
            self.profiles["prof-variant"] = {
                **self.profiles["prof-office"],
                **body,
                "id": "prof-variant",
                "profile_version": 1,
            }
            self.specs["prof-variant"] = self.specs["prof-office"]  # the resolved preview, as for the base
            return 201, self.profiles["prof-variant"]
        if method == "PATCH" and (m := re.fullmatch(r"profiles/([\w-]+)", p)):
            if {"configuration_settings", "source_snapshot_id"} & body.keys():  # as the API: a change it may refuse
                spec = LabProfileCreate.model_validate({**self.specs[m[1]].model_dump(mode="json"), **body})
                if no := self.refused(spec):
                    return no
            self.profiles[m[1]] = {**self.profiles[m[1]], **body, "profile_version": 4}
            return 200, self.profiles[m[1]]
        if method == "POST" and (m := re.fullmatch(r"profiles/([\w-]+)/validate", p)):
            return 200, self.profiles[m[1]]
        if method == "POST" and p == "validate":
            return 200, validate_snapshot(body).model_dump(mode="json")
        if method == "POST" and p == "sessions":
            return 202, {**self.sessions["sess-1"], "job_id": "job-1"}
        if method == "POST" and (m := re.fullmatch(r"sessions/([\w-]+)/verify", p)):
            return 200, self.sessions[m[1]]
        if method == "POST" and re.fullmatch(r"sessions/sess-1/calibrate", p):
            return 202, {"job_id": "job-3"}
        if method == "POST" and (m := re.fullmatch(r"sessions/([\w-]+)/stop", p)):
            if self.sessions[m[1]]["status"] == "starting":  # the server cancels the start job first
                self.jobs["job-2"] = {**self.jobs["job-2"], "status": "cancelled", "finished_at": TS}
                self.send({"type": "job.cancelled", "id": "job-2", "kind": "device_lab.session"})
            self.sessions[m[1]] = {
                **self.sessions[m[1]],
                "status": "stopped",
                "browser_profile_id": None,
                "end_time": TS,
            }
            self.emit("session", m[1], "stop")
            return 200, self.sessions[m[1]]
        if method == "DELETE" and (m := re.fullmatch(r"sessions/([\w-]+)", p)):
            del self.sessions[m[1]]
            self.emit("session", m[1], "delete")
            return 200, {"ok": True}
        if method == "POST" and p == "export/bundle":
            return 200, {"zip": "a .ldslab file"}
        if method == "POST" and p == "lan-capture":
            self.lan = {
                "active": True,
                "addresses": ["192.168.1.20"],
                "url": f"https://{body['bind']}:8443/c/tok/",
                "bind": body["bind"],
                "port": 8443,
                "expires_at": "2026-11-14T10:15:00Z",
                "cert_sha256": "AB:CD:" + "EF:" * 29 + "01",
                "submissions": 0,
                "max_submissions": body["max_submissions"],
            }
            return 201, self.lan
        if method == "DELETE" and p == "lan-capture":
            self.lan = {"active": False, "addresses": ["192.168.1.20"], "stopped": "by user"}
            return 200, {"ok": True}
        if method == "POST" and p == "fonts/import":  # the files and archives as a job (fonts.import_fonts)
            self.jobs["job-font-import"] = {
                **self.job("job-font-import", "device_lab.import_fonts", "succeeded", {"platform": "windows"}),
                "result": {"added": ["Test.ttf"], "present": 0, "skipped": [], "refused": {}, "platforms": {"windows": 1},
                           "files": {"Test.ttf": {"platform": "windows", "how": "explicit"}}, "dry_run": False},
            }
            return 202, {"job_id": "job-font-import"}
        if method == "POST" and p == "fonts/open":
            self.jobs["job-fonts"] = {
                **self.job("job-fonts", "device_lab.open_fonts", "succeeded", body),
                "result": {"added": ["Roboto-Regular.ttf", "NotoSerif-Regular.ttf"], "present": 0, "licenses": 2},
            }
            return 202, {"job_id": "job-fonts"}
        if method == "DELETE" and p == "fonts/Inter.ttf":
            return 200, {"ok": True}
        if method == "POST" and p == "import" and 'name="mode"\r\n\r\napply' in body:
            self.devices["dev-copy"] = {
                **self.devices["dev-windows_chrome_nvidia"],
                "id": "dev-copy",
                "snapshot_count": 0,
            }
            self.emit("device", "dev-copy", "create")
            return 200, {
                "mode": "apply",
                "kind": "snapshot",
                "counts": {"copied": 1, "skipped": 1},
                "items": [
                    {
                        "kind": "device",
                        "id": "dev-windows_chrome_nvidia",
                        "name": "Office PC (RTX 3060)",
                        "action": "conflict",
                        "validation_status": None,
                        "warnings": [],
                        "result": "copied",
                        "new_id": "dev-copy",
                    },
                    {
                        "kind": "snapshot",
                        "id": "snap-windows_chrome_nvidia",
                        "name": "Office PC (RTX 3060)",
                        "action": "identical",
                        "validation_status": "VALID",
                        "warnings": [],
                        "result": "skipped",
                        "new_id": None,
                    },
                ],
            }
        if method == "POST" and p == "import":
            return 200, {
                "mode": "dry_run",
                "kind": "snapshot",
                "counts": {"created": 2, "skipped": 0},
                "items": [
                    {
                        "kind": "device",
                        "id": "dev-windows_chrome_nvidia",
                        "name": "Office PC (RTX 3060)",
                        "action": "conflict",
                        "validation_status": None,
                        "warnings": [],
                        "result": "skipped",
                        "new_id": None,
                    },
                    {
                        "kind": "snapshot",
                        "id": "snap-windows_chrome_nvidia",
                        "name": "Office PC (RTX 3060)",
                        "action": "conflict",
                        "validation_status": "VALID",
                        "warnings": [],
                        "result": "skipped",
                        "new_id": None,
                    },
                ],
            }
        self.unknown.append(f"{method} {path}")
        return 404, {"code": "not_found", "message": path}

    def route(self, route: Route) -> None:
        req = route.request
        url = urlsplit(req.url)
        path = url.path.split("/api/v1/", 1)[1]
        body: Any = None
        raw = req.post_data_buffer
        if raw and "json" in (req.headers.get("content-type") or ""):
            body = json.loads(raw)
        elif raw:  # multipart: the text of the form (file bytes may not be UTF-8)
            body = raw.decode(errors="replace")
        status, data = self.answer(req.method, path, parse_qs(url.query), body)
        route.fulfill(status=status, content_type="application/json", body=json.dumps(data))


class Quiet(SimpleHTTPRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:
        pass


def heading(page: Page, name: str) -> None:
    expect(page.get_by_role("heading", name=name, exact=True)).to_be_visible(timeout=10_000)


def tip_a11y(page: Page, scope: Any, name: str, text: str, control: Any = None) -> None:
    """An InfoTip: its button is named by its content and says aria-expanded; it opens by click,
    Enter or Space and never by hover; Esc closes the popover only (a dialog around it stays) and returns the focus to
    the button. An eager body is in the DOM while closed and describes its field (`control`); a lazy one is not."""
    btn = scope.get_by_role("button", name=name, exact=True)
    pid = btn.get_attribute("aria-controls")
    pop = page.locator(f'[id="{pid}"]')
    expect(btn).to_have_attribute("aria-expanded", "false")
    expect(pop).to_be_hidden()
    if control is not None:
        body = pop.locator("[data-desc]").get_attribute("id")
        assert body and body in (control.get_attribute("aria-describedby") or "").split(), (body, name)
        expect(pop).to_contain_text(text)  # textContent: in the DOM, once, while closed
    else:
        expect(pop).not_to_contain_text(text)
    btn.hover()
    page.wait_for_timeout(700)
    expect(pop).to_be_hidden()
    btn.click()
    expect(pop).to_be_visible()
    expect(pop).to_contain_text(text)
    expect(btn).to_have_attribute("aria-expanded", "true")
    page.keyboard.press("Escape")
    expect(pop).to_be_hidden()
    expect(btn).to_be_focused()
    for key in ("Enter", "Space"):
        page.keyboard.press(key)
        expect(pop).to_be_visible()
        page.keyboard.press("Escape")
        expect(pop).to_be_hidden()
        expect(btn).to_be_focused()
    expect(btn).to_have_attribute("aria-expanded", "false")


def shot(page: Page, out: Path | None, name: str) -> None:
    if out:
        page.screenshot(path=str(out / f"devicelab-{name}.png"), full_page=True)


def run(page: Page, base: str, fake: Fake, out: Path | None) -> None:
    lab_link = page.get_by_role("navigation", name="Main").get_by_role("link", name="Device Lab", exact=True)
    sub = page.get_by_role("navigation", name="Device Lab")

    page.goto(base + "#/devices")
    heading(page, "Device Templates")
    lab_link.click()
    heading(page, "My Devices")  # #/device-lab redirects to its devices page
    expect(lab_link).to_have_class(re.compile("font-semibold"))
    expect(page.get_by_role("row")).to_have_count(4)  # header + 3 devices
    shot(page, out, "devices")

    page.get_by_role("button", name="Add device").click()
    dialog = page.get_by_role("dialog")
    dialog.get_by_label("Name").fill("Test phone")
    dialog.get_by_label("Type").select_option("phone")
    dialog.get_by_role("button", name="Create device").click()
    expect(dialog).to_have_count(0)
    assert (
        "POST",
        "device-lab/devices",
        {"name": "Test phone", "device_type": "phone", "platform": "windows", "description": ""},
    ) in fake.sent
    page.get_by_role("button", name="More actions for Office PC (RTX 3060)").click()  # Archive and Delete: the row menu
    page.get_by_role("menuitem", name="Delete").click()
    page.get_by_role("dialog").get_by_role("button", name="Delete").click()
    expect(page.get_by_text("lab profiles Mixed GPU use the snapshot")).to_be_visible()  # the 409 message

    page.get_by_role("link", name="Office PC (RTX 3060)", exact=True).click()
    heading(page, "Office PC (RTX 3060)")
    expect(sub.get_by_role("link", name="My Devices")).to_have_class(re.compile("font-semibold"))
    expect(page.get_by_role("heading", name="Snapshots (1)")).to_be_visible()
    obs = page.get_by_role("region", name=re.compile("^Observations"))
    expect(obs.get_by_role("cell", name="gpu.webgl.unmasked_renderer")).to_be_visible()
    obs.get_by_label("Filter by category").select_option("display")
    expect(obs.get_by_role("cell", name="gpu.webgl.unmasked_renderer")).to_have_count(0)
    expect(obs.get_by_role("cell", name="display.screen_width")).to_be_visible()
    expect(
        page.get_by_role("region", name="Benchmarks (17)").get_by_role("cell", name=re.compile("^cpu.int_arith"))
    ).to_be_visible()
    expect(page.get_by_role("link", name="Export benchmarks")).to_have_attribute("href", re.compile("kind=benchmarks"))
    page.get_by_role("button", name=re.compile("^Edit the note of snapshot")).click()
    page.get_by_label("Snapshot note").fill("  on battery ")
    page.get_by_role("button", name="Save", exact=True).click()
    expect(page.get_by_role("region", name=re.compile("^Snapshots")).get_by_text("on battery")).to_be_visible()
    assert ("PATCH", "device-lab/snapshots/snap-windows_chrome_nvidia", {"note": "on battery"}) in fake.sent
    shot(page, out, "device")

    page.get_by_role("link", name="Rescan").first.click()
    heading(page, "Device Capture")
    page.get_by_role("button", name="I agree, continue").click()
    expect(page.get_by_label("Save to device")).to_have_value("dev-windows_chrome_nvidia")
    expect(page.get_by_role("button", name="Save snapshot")).to_be_disabled()  # nothing measured yet
    sub.get_by_role("link", name="Device Capture").click()  # same page without ?device: no stale target
    expect(page.get_by_label("Save to device")).to_have_value("")
    page.get_by_label("Device name").fill("Smoke test browser")
    page.get_by_role("button", name="Scan Device").click()  # the real collectors, in this Chromium
    expect(page.get_by_role("button", name="Save snapshot")).to_be_enabled(timeout=120_000)
    page.get_by_role("button", name="Save snapshot").click()
    heading(page, "Smoke test browser")  # the mock validated the posted doc with DeviceSnapshotDoc
    posted = next(b for m, p, b in fake.sent if p == "device-lab/snapshots" and isinstance(b, dict) and "doc" in b)
    assert "device_id" not in posted and posted["doc"]["device"]["name"] == "Smoke test browser", posted.keys()

    sub.get_by_role("link", name="Benchmarks").click()
    heading(page, "Benchmarks")
    page.get_by_role("button", name="Help: Benchmarks").click()  # the page intro is in its (?)
    expect(page.get_by_text("Only measured numbers are compared")).to_be_visible()
    page.keyboard.press("Escape")
    for label in ("Office PC (RTX 3060)", "MacBook Air M1"):
        page.get_by_role("group", name=re.compile("^" + re.escape(label))).get_by_role("checkbox").check()
    expect(page.get_by_role("img", name=re.compile("Benchmark medians"))).to_be_visible()
    table = page.get_by_role("region", name=re.compile("^Results"))
    int_arith = table.get_by_role("row").filter(has_text="cpu.int_arith")
    expect(int_arith).to_contain_text("×1.29")  # 8.82 / 6.85
    expect(int_arith.get_by_role("cell").nth(1)).to_contain_text("baseline")
    page.wait_for_timeout(300)
    shot(page, out, "benchmarks")
    page.get_by_role("group", name=re.compile("^Pixel 7")).get_by_role("checkbox").check()
    expect(table.locator("thead th")).to_have_count(4)
    pixel = fake.snapshots.pop("snap-android_chrome")  # deleted elsewhere: the selection drops it
    fake.emit("snapshot", "snap-android_chrome", "delete")
    expect(page.get_by_role("heading", name="Snapshots (2 selected, up to 20)")).to_be_visible()
    expect(table.locator("thead th")).to_have_count(3)
    fake.snapshots["snap-android_chrome"] = pixel
    fake.emit("snapshot", "snap-android_chrome", "create")
    expect(page.get_by_role("group", name=re.compile("^Pixel 7")).get_by_role("checkbox")).not_to_be_checked()

    sub.get_by_role("link", name="Configuration Profiles").click()
    heading(page, "Configuration Profiles")
    expect(page.get_by_text("composite — not one physical device")).to_be_visible()
    page.get_by_role("link", name="Office PC", exact=True).click()
    heading(page, "Office PC")
    resolved = page.get_by_role("region", name="What a session will apply on this host")
    for col in ("Device value", "Profile setting", "Will apply", "Mechanism", "Plan", "Reason", "Alternative"):
        expect(resolved.get_by_role("cell", name=col, exact=True)).to_be_visible()
    gpu = resolved.get_by_role("row").filter(
        has=page.get_by_role("cell", name="gpu.webgl.unmasked_renderer", exact=True)
    )
    expect(gpu.locator('[data-status="UNSUPPORTED"]')).not_to_have_count(0)
    expect(gpu).to_contain_text("not substituted")
    expect(gpu).to_contain_text("— (not applied)")
    expect(page.get_by_role("region", name="History").get_by_role("cell", name="update")).to_be_visible()
    page.get_by_label("Name", exact=True).fill("Office PC v2")
    page.get_by_label("Languages", exact=True).fill("de-DE, de")
    page.get_by_label("Screen width", exact=True).fill("1280")
    page.get_by_label("Screen height", exact=True).fill("800")
    expect(gpu.get_by_role("cell", name="GPU identity host")).to_be_visible()  # the "Profile setting" column
    # each dimension from the device, a saved device of its platform, custom or (on a host of the
    # platform only) this host; this Linux host runs no Windows, so its own values are not offered
    expect(page.get_by_label("Screen source")).to_have_value("custom")  # the typed screen above
    cpu = page.get_by_label(re.compile("^CPU class"))  # a select's label text holds its options too
    expect(cpu).to_have_value("device")
    expect(cpu.locator("option", has_text="this host's own")).to_have_js_property("disabled", True)
    expect(cpu.locator("option", has_text="arm64-apple")).to_have_js_property("disabled", True)  # no Windows class
    expect(cpu.locator("option", has_text="x64-ml4")).to_have_js_property("disabled", False)
    for label in ("CPU class", "GPU strings", "Font set", "Audio output", "Screen source"):  # Windows devices only
        options = page.get_by_label(re.compile("^" + label)).locator("option")
        expect(options.filter(has_text=re.compile("MacBook|Pixel"))).to_have_count(0)
    expect(page.get_by_label("Text rendering").locator("option", has_text="system")).to_have_js_property("disabled", True)
    expect(page.get_by_label(re.compile("^Canvas")).locator("option", has_text="host")).to_have_js_property("disabled", True)
    recommended = page.get_by_role("region", name="Recommended on this host")
    expect(recommended).to_contain_text("this host's own values are not offered")
    expect(recommended).to_contain_text("fonts.rendering = portable")
    page.get_by_label("Microphone").select_option("none")
    page.get_by_label("GPU strings").select_option("device")
    expect(page.locator("p.hint", has_text="Reported strings only")).to_be_visible()
    page.get_by_label("Noise mode").select_option("profile")
    page.get_by_role("button", name="Help: Noise mode").click()  # the mode's text is in its (?)
    expect(page.get_by_text("the report lists them as INFO")).to_be_visible()
    page.keyboard.press("Escape")
    page.get_by_role("button", name="Save", exact=True).click()
    expect(page.get_by_text(re.compile("Saved Office PC v2"))).to_be_visible()
    patch = next(b for m, p, b in fake.sent if m == "PATCH" and p.startswith("device-lab/profiles/"))
    cfg = patch["configuration_settings"]
    assert patch["name"] == "Office PC v2" and cfg["browser"]["languages"] == ["de-DE", "de"], patch
    assert cfg["display"]["screen"] == {"width": 1280, "height": 800} and cfg["display"]["viewport"] is None, cfg
    assert cfg["display"]["source"] == "custom" and cfg["audio"]["input"] == "none", cfg
    assert cfg["webgl"]["identity"] == "device" and cfg["noise"] == "profile", cfg
    # a class of another platform: the API's 422 (cpu_class_platform) shows at the CPU class field; nothing is saved
    cpu.select_option("x64-ml4")
    page.get_by_label(re.compile("^Source snapshot")).select_option("snap-android_chrome")
    page.get_by_role("button", name="Save", exact=True).click()
    at_cpu = page.locator("div.min-w-0", has=cpu).get_by_role("alert")
    expect(at_cpu).to_contain_text("does not fit a android device")
    assert fake.profiles["prof-office"]["source_snapshot_id"] == "snap-windows_chrome_nvidia"
    page.get_by_role("button", name="Discard changes").click()
    assert "performance_settings" not in patch and "enabled_adapters" not in patch, patch.keys()  # only what changed
    page.get_by_role("button", name="Validate", exact=True).click()
    expect(page.get_by_text("not known yet")).to_be_visible()  # no WebGL baseline of this host
    # A session saves a calibration while the editor has unsaved edits: the save keeps it.
    page.get_by_label("Tolerance (0.25 = 25 %)").fill("0.3")
    cal = Calibration(
        host=HOST.key,
        target_snapshot_id="snap-windows_chrome_nvidia",
        rate=2.5,
        error=0.08,
        tolerance=0.25,
        status="within_tolerance",
        iterations=[],
        measured_at=TS,
    ).model_dump(mode="json")
    perf = fake.profiles["prof-office"]["performance_settings"]
    fake.profiles["prof-office"]["performance_settings"] = {**perf, "calibration": cal, "cpu_rate": 2.5}
    fake.emit("profile", "prof-office", "update")
    last = page.get_by_role("status", name="Last calibration")
    expect(last).to_contain_text("×2.50")
    expect(last.locator('[data-status="WITHIN_TOLERANCE"]')).to_be_visible()
    expect(page.get_by_label("Tolerance (0.25 = 25 %)")).to_have_value("0.3")  # the edit survived the reload
    page.get_by_role("button", name="Save", exact=True).click()
    expect(page.get_by_text(re.compile("Saved Office PC v2"))).to_have_count(2)
    perf = [b for m, _, b in fake.sent if m == "PATCH" and "performance_settings" in b][-1]["performance_settings"]
    assert perf["tolerance"] == 0.3 and perf["calibration"] == cal and perf["cpu_rate"] == 2.5, perf
    shot(page, out, "profile")
    # Another time zone as a separate profile: this one is not patched, the editor opens the new one.
    patches = sum(1 for m, _, _ in fake.sent if m == "PATCH")
    page.get_by_label("Time zone", exact=True).fill("America/New_York")
    page.get_by_role("button", name="Save as new profile").click()
    expect(page.get_by_text("Saved as Office PC v2 (variant)")).to_be_visible()
    heading(page, "Office PC v2 (variant)")
    new = next(b for m, p, b in fake.sent if m == "POST" and p == "device-lab/profiles")
    assert new["configuration_settings"]["browser"]["timezone"] == "America/New_York", new
    assert new["source_snapshot_id"] and new["performance_settings"]["calibration"] == cal, new  # a full body
    assert sum(1 for m, _, _ in fake.sent if m == "PATCH") == patches  # the base profile is unchanged
    page.evaluate("location.hash = '#/device-lab/profiles/prof-office'")
    heading(page, "Office PC v2")
    # Unsaved edits never follow the URL to another profile.
    page.get_by_label("Name", exact=True).fill("Edited in A")
    page.evaluate("location.hash = '#/device-lab/profiles/prof-mixed'")
    heading(page, "Mixed GPU")
    expect(page.get_by_label("Name", exact=True)).to_have_value("Mixed GPU")
    expect(page.get_by_role("button", name="Save", exact=True)).to_have_count(0)  # the unsaved bar shows only while dirty
    # the API always returns full settings: the backend's defaults (identity auto, noise device) do not mark it changed
    # its GPU from a Mac (saved before the platform rule): shown as such, refused on save; no other Mac is offered
    expect(page.get_by_label("GPU strings")).to_have_value("saved:snap-macos_safari_m1")
    expect(page.get_by_label("GPU strings").locator("option", has_text="a macos device: refused")).to_have_count(1)
    expect(page.get_by_label(re.compile("^CPU class")).locator("option", has_text="MacBook")).to_have_count(0)
    expect(page.get_by_label("Noise mode")).to_have_value("device")
    expect(page.get_by_role("cell", name="GPU identity auto").first).to_be_visible()
    expect(page.get_by_text("undefined")).to_have_count(0)

    sub.get_by_role("link", name="Validator").click()
    heading(page, "Configuration Validator")
    page.get_by_role("button", name=re.compile("^MacBook Air M1")).click()
    expect(page.get_by_role("region", name=re.compile("^Issues: MacBook Air M1"))).to_be_visible()
    page.get_by_label("Snapshot file to validate").set_input_files(str(FIXTURES / "android_chrome.json"))
    expect(page.get_by_role("region", name=re.compile(r"^Issues: android_chrome.json \(not saved\)"))).to_be_visible()

    sub.get_by_role("link", name="Capabilities").click()
    heading(page, "Capabilities")
    apply_rows = page.get_by_role("region", name="Apply on this host").get_by_role("row")
    expect(apply_rows.filter(has_text="webgl: extension allow-list").locator('[data-status="supported"]')).to_be_visible()
    identity = apply_rows.filter(has_text="gpu identity:")
    expect(identity.locator('[data-status="supported"]')).to_be_visible()  # HOST has webgl_identity
    expect(identity.locator('[data-status="EMULATED (LDS patch)"]')).to_be_visible()
    expect(identity).to_contain_text("reported strings only")
    noise = apply_rows.filter(has_text="fingerprint: profile noise (device, profile)")
    expect(noise.locator('[data-status="NATIVE (LDS patch)"]')).to_be_visible()
    expect(noise).to_contain_text("getImageData, compute, display and playback stay exact")
    expect(apply_rows.filter(has_text="webgl: shader precision").locator('[data-status="unsupported"]')).to_be_visible()
    collect = page.get_by_role("region", name=re.compile("^Capture: what a browser exposes"))
    expect(collect.get_by_role("row").filter(has_text="cpu: model")).to_contain_text("user-declared only")
    shot(page, out, "capabilities")

    sub.get_by_role("link", name="LDS Sessions").click()
    heading(page, "LDS Sessions")
    stopped = page.get_by_role("row").filter(has_text="stopped")
    expect(stopped.get_by_role("button", name=re.compile("^Stop"))).to_be_disabled()
    stopped.get_by_role("button", name=re.compile("^Delete")).click()
    page.get_by_role("dialog").get_by_role("button", name="Delete").click()
    expect(page.get_by_role("row").filter(has_text="stopped")).to_have_count(0)
    # sess-3 is starting and this page did not start its job: the job is found and followed; Stop cancels it
    expect(page.get_by_text("Start session: creating the browser profile")).to_be_visible()
    page.get_by_role("row").filter(has_text="starting").get_by_role("button", name=re.compile("^Stop")).click()
    expect(page.get_by_text("Start session: cancelled")).to_be_visible()
    expect(page.get_by_text("Stop: done")).to_be_visible()
    assert ("POST", "device-lab/sessions/sess-3/stop", None) in fake.sent
    expect(page.get_by_role("row").filter(has_text="stopped")).to_be_visible()
    running = page.get_by_role("row").filter(has_text="Live view")
    running.get_by_role("button", name=re.compile("^Calibrate")).click()
    dialog = page.get_by_role("dialog", name="Calibrate CPU throttling")
    target = dialog.get_by_label("Target snapshot", exact=True)
    tip_a11y(page, dialog, "Help: Target snapshot", "the profile's throttling target", control=target)
    expect(dialog).to_be_visible()  # Esc closed only the popover
    dialog.get_by_label("Save the calibrated rate to the configuration profile").check()
    dialog.get_by_role("button", name="Calibrate", exact=True).click()
    expect(page.get_by_text("Calibration: done")).to_be_visible()
    assert (
        "POST",
        "device-lab/sessions/sess-1/calibrate",
        {"target_snapshot_id": None, "save_to_profile": True},
    ) in fake.sent
    form = page.get_by_role("form", name="Start a session")
    form.get_by_label("Configuration profile").select_option("prof-office")
    form.get_by_role("button", name="Start session").click()
    expect(page.get_by_text("Start session: done")).to_be_visible()
    assert any(p == "device-lab/sessions" and b["profile_id"] == "prof-office" for _, p, b in fake.sent)
    expect(page.get_by_role("link", name="Live view")).to_be_visible()
    shot(page, out, "sessions")

    page.get_by_role("row").filter(has_text="Live view").get_by_role("link").first.click()
    heading(page, "Session report — Office PC")
    report = page.get_by_role("region", name="Expected vs requested vs observed")
    expect(report.get_by_role("cell", name="Observed", exact=True)).to_be_visible()
    report.get_by_role("button", name=re.compile("^Mismatch")).click()
    expect(report.get_by_role("row")).to_have_count(2)  # header + the color depth row
    expect(report.get_by_role("row").nth(1)).to_contain_text("display.color_depth")
    calibration = page.get_by_role("region", name=re.compile("CPU throttling calibration"))
    expect(calibration).to_contain_text("cannot accelerate")
    expect(calibration).to_contain_text("cpu.int_arith: 11.20 / 6.85 ms (64 %)")
    page.get_by_role("button", name="Verify", exact=True).click()
    expect(page.get_by_text("Verification: done")).to_be_visible()
    report.get_by_role("button", name=re.compile("^Unsupported")).click()
    precision = report.get_by_role("row").filter(has=page.get_by_role("cell", name="gpu.webgl.precision", exact=True))
    expect(precision).to_contain_text("— (not applied)")  # nothing was requested for an UNSUPPORTED row
    report.get_by_role("button", name=re.compile("^Unsupported")).click()  # filter off
    # GPU identity "device" and profile noise in this session
    expect(report.get_by_text("the GPU strings are reported values only")).to_be_visible()
    expect(report.get_by_text("Profile noise is on")).to_be_visible()
    gpu = report.get_by_role("row").filter(has=page.get_by_role("cell", name="gpu.webgl.unmasked_renderer", exact=True))
    expect(gpu.locator('[data-status="EMULATED (LDS patch)"]')).to_be_visible()  # the raw code; the label is humanised
    expect(gpu).to_contain_text("reported strings only")
    report.get_by_role("button", name=re.compile("^Info")).click()
    expect(report.get_by_role("row").filter(has_text="fingerprint.noise").locator('[data-status="INFO"]')).to_be_visible()
    shot(page, out, "report")
    page.get_by_role("button", name="Stop", exact=True).click()
    expect(page.get_by_text("Stop: done").last).to_be_visible()  # the sessions page toast may still show
    expect(page.get_by_role("button", name="Stop", exact=True)).to_have_count(0)  # a stopped session has no actions
    expect(page.get_by_role("link", name="Open the browser profile")).to_have_count(0)
    page.evaluate("location.hash = '#/device-lab/sessions/sess-3'")  # frozen with the GPU identity masked
    heading(page, "Session report — Office PC")
    expect(page.get_by_text("GPU identity masked")).to_be_visible()
    expect(page.get_by_text("reported values only")).to_have_count(0)

    sub.get_by_role("link", name="Import / Export").click()
    heading(page, "Import / Export")
    page.get_by_label("File (.json, .ldslab)").set_input_files(str(FIXTURES / "windows_chrome_nvidia.json"))
    preview = page.get_by_role("status", name="Import preview")
    expect(preview).to_be_visible()
    snap_decision = preview.get_by_label(re.compile("^Decision for snapshot"))
    expect(snap_decision.locator("option")).to_have_text(["skip", "copy (new id)"])  # never "replace" for snapshots
    expect(preview.get_by_label(re.compile("^Decision for device")).locator("option")).to_have_count(3)
    preview.get_by_label(re.compile("^Decision for device")).select_option("copy")
    page.get_by_role("button", name="Apply import").click()
    result = page.get_by_role("status", name="Import result")
    expect(result.get_by_role("link", name="Office PC (RTX 3060)")).to_have_attribute("href", re.compile("dev-copy$"))
    expect(result).to_contain_text("no snapshots: all of them were skipped")
    imports = [b for m, p, b in fake.sent if p == "device-lab/import"]
    assert '{"dev-windows_chrome_nvidia":"copy"}' in imports[-1] and "apply" in imports[-1], imports[-1]

    page.get_by_role("group", name="Single snapshots").get_by_role(
        "checkbox", name=re.compile("^MacBook Air M1")
    ).check()
    with page.expect_download() as dl:
        page.get_by_role("button", name="Download bundle").click()
    assert dl.value.suggested_filename.endswith(".ldslab")
    bundle = {"device_ids": [], "snapshot_ids": ["snap-macos_safari_m1"], "profile_ids": []}
    assert ("POST", "device-lab/export/bundle", bundle) in fake.sent

    expect(page.get_by_label("Address")).to_have_value("192.168.1.20")
    page.get_by_role("button", name="Start LAN capture").click()
    expect(page.get_by_text("https://192.168.1.20:8443/c/tok/")).to_be_visible()
    expect(page.get_by_text(re.compile("AB:CD:EF"))).to_be_visible()
    assert (
        "POST",
        "device-lab/lan-capture",
        {"bind": "192.168.1.20", "ttl_minutes": 15, "max_submissions": 5},
    ) in fake.sent
    page.get_by_role("button", name="Stop LAN capture").click()
    expect(page.get_by_role("button", name="Start LAN capture")).to_be_visible()
    page.get_by_label(re.compile("^Device for the submission")).select_option("dev-android_chrome")
    page.get_by_role("button", name="Save snapshot").click()  # the inbox item
    expect(page.get_by_text("Snapshot saved")).to_be_visible()
    inbox = {"inbox_id": "0" * 8 + "-0000-4000-8000-" + "0" * 12, "device_id": "dev-android_chrome"}
    assert ("POST", "device-lab/snapshots", inbox) in fake.sent

    page.get_by_label("Platform of the imported fonts").select_option("windows")
    page.get_by_label("Font files or archives").set_input_files(
        files=FilePayload(name="Test.ttf", mimeType="font/ttf", buffer=b"\x00\x01\x00\x00 not a real font")
    )
    expect(page.get_by_text("Fonts imported")).to_be_visible()  # the import job's result
    expect(page.get_by_text("1 added, 0 already here (Windows 1)")).to_be_visible()
    form = next(str(b) for m, p, b in fake.sent if m == "POST" and p == "device-lab/fonts/import")
    assert 'filename="Test.ttf"' in form and 'name="platform"\r\n\r\nwindows' in form, form[:300]
    page.get_by_role("button", name="Delete Inter.ttf").click()
    page.get_by_role("dialog").get_by_role("button", name="Delete").click()
    expect(page.get_by_role("dialog")).to_have_count(0)
    assert ("DELETE", "device-lab/fonts/Inter.ttf", None) in fake.sent
    # the open font sets: their sizes, a download of one followed as a job
    expect(page.get_by_text("Open fonts", exact=True)).to_be_visible()
    page.get_by_label("Download the android set").check()
    page.get_by_role("button", name="Download selected").click()
    expect(page.get_by_text("Open fonts downloaded")).to_be_visible()
    assert ("POST", "device-lab/fonts/open", {"sets": ["android"]}) in fake.sent
    shot(page, out, "transfer")
    privacy_tab(page, base, fake, out)


SEED = re.compile(r"^[0-9a-f]{32}$")


def privacy_tab(page: Page, base: str, fake: Fake, out: Path | None) -> None:
    """The regular profile editor's Privacy tab: GPU identity copied from a snapshot, noise, a new seed, slowdown."""
    page.goto(base + "#/profiles")
    heading(page, "Profiles")
    page.locator("body").press("n")
    dialog = page.get_by_role("dialog", name="New profile")
    dialog.get_by_label("Name", exact=True).fill("Privacy test")
    dialog.get_by_role("tab", name="Privacy").click()
    seed = dialog.get_by_label("Seed", exact=True)
    expect(seed).to_have_value("drawn when the profile is created")
    expect(dialog.get_by_role("button", name="New seed")).to_be_disabled()
    dialog.get_by_label("GPU identity mode").select_option("device")
    expect(dialog).to_contain_text("Reported strings only")
    dialog.get_by_label("Copy from a Device Lab snapshot").select_option("snap-macos_safari_m1")
    expect(dialog.get_by_role("status")).to_contain_text("Not copied: this snapshot is of safari (webkit)")
    expect(dialog.get_by_label("UNMASKED_RENDERER_WEBGL")).to_have_value("")
    dialog.get_by_label("Copy from a Device Lab snapshot").select_option("snap-windows_chrome_nvidia")
    doc = fake.docs["snap-windows_chrome_nvidia"]
    renderer = doc.value("gpu", "webgl.unmasked_renderer")
    expect(dialog.get_by_label("UNMASKED_RENDERER_WEBGL")).to_have_value(renderer)
    expect(dialog.get_by_label("VENDOR (getParameter)")).to_have_value("")  # Chrome's 'WebKit' stays the build's
    expect(dialog.get_by_label("RENDERER (getParameter)")).to_have_value("")
    expect(dialog.get_by_role("status")).to_contain_text("no webgpu.device, webgpu.description")  # '' in Chrome
    dialog.get_by_label("Noise mode").select_option("profile")
    expect(dialog).to_contain_text("Not undetectable")
    # the caveat is in the Noise mode field's one (!), red as its "needs the LDS build" part: keyboard, Esc (the editor
    # stays open) and its field's description
    tip_a11y(page, dialog, "Blocks start: Noise mode", "Not undetectable", control=dialog.get_by_label("Noise mode"))
    # the header's "N caveats" lists them by field label; an item leads to its field
    dialog.get_by_role("button", name=re.compile(r"^\d+ caveats?$")).click()
    dialog.get_by_role("button", name="GPU identity mode", exact=True).click()
    expect(dialog.get_by_label("GPU identity mode")).to_be_focused()
    dialog.get_by_label("Static CPU slowdown (main thread)").fill("3")
    shot(page, out, "privacy")
    dialog.get_by_role("button", name="Create profile").click()
    expect(page.get_by_text("Saved Privacy test")).to_be_visible()
    env = next(b for m, p, b in fake.sent if m == "POST" and p == "profiles")["environment"]
    assert env["webgl_identity"] == {
        "mode": "device",
        **{k: doc.value("gpu", f"webgl.{k}") for k in ("unmasked_vendor", "unmasked_renderer")},
        "webgpu": {"vendor": "nvidia", "architecture": "ampere"},
    }, env["webgl_identity"]
    assert env["noise"] == "profile" and env["noise_seed"] is None and env["cpu_throttling_rate"] == 3, env
    dialog = page.get_by_role("dialog", name="Edit profile — Privacy test")  # the editor stays open, in edit mode
    seed = dialog.get_by_label("Seed", exact=True)
    expect(seed).to_have_value(SEED)  # drawn by the server at create
    old = seed.input_value()
    dialog.get_by_label("Static CPU slowdown (main thread)").fill("4")  # an ordinary edit keeps the seed
    dialog.get_by_role("button", name="Save", exact=True).click()
    expect(dialog.get_by_text("Unsaved changes")).to_have_count(0)
    patch = [b for m, p, b in fake.sent if m == "PATCH" and p.startswith("profiles/bp-")][-1]
    # the unchanged seed is left out, so the server keeps the stored one (a stale draft cannot write an old one back)
    assert "noise_seed" not in patch["environment"] and patch["environment"]["cpu_throttling_rate"] == 4, patch
    expect(seed).to_have_value(old)
    dialog.get_by_role("button", name="New seed").click()
    confirm = page.get_by_role("dialog", name="Draw a new noise seed?")
    expect(confirm).to_contain_text("fingerprint will change")
    confirm.get_by_role("button", name="New seed").click()
    expect(seed).to_have_value("new seed: drawn when you save")
    dialog.get_by_role("button", name="Save", exact=True).click()
    expect(seed).to_have_value(SEED)  # the saved profile, with the seed the server drew
    patch = [b for m, p, b in fake.sent if m == "PATCH" and p.startswith("profiles/bp-")][-1]
    assert list(patch) == ["environment"] and patch["environment"]["noise_seed"] is None, patch
    assert seed.input_value() != old, "the seed did not change"
    dialog.get_by_role("button", name="Close", exact=True).click()
    expect(dialog).to_have_count(0)


# ---- frontend review fixes (stage 3): report rows, 422s, 404 pages, LAN labels, narrow and dark layouts -----------------
ROW = """(p) => [...document.querySelectorAll('table.tbl tbody tr')].filter(tr => tr.cells[1] && tr.cells[1].innerText.trim()
  === p).map(tr => [...tr.cells].map(c => c.innerText.trim().replace(/\\s+/g, ' ')))"""
MAIN = """() => { const m = document.querySelector('main'); const n = document.querySelector('nav[aria-label="Device Lab"]');
  return {client: m.clientWidth, scroll: m.scrollWidth, doc: document.documentElement.scrollWidth, vw: innerWidth,
          labNav: n ? Math.round(n.getBoundingClientRect().height) : null} }"""
LAYOUT_ROUTES = (
    "capture",
    "devices",
    "devices/dev-windows_chrome_nvidia",
    "benchmarks",
    "profiles",
    "profiles/prof-office",
    "profiles/prof-mixed",
    "validator",
    "sessions",
    "sessions/sess-1",
    "transfer",
    "capabilities",
)


def strict_route(fake: Fake, empty_devices: bool = False) -> Any:
    """fake.route, plus 404 for the ids 'gone', an empty install, and a PATCH of a lab profile validated with the
    backend's LabProfileUpdate (422 with the body api/app.py validation_error() sends)."""

    def route(r: Route) -> None:
        req = r.request
        path = req.url.split("/api/v1/", 1)[1].split("?")[0]
        if re.fullmatch(r"device-lab/(profiles|sessions)/gone(/\w+)?", path):
            body: Any = {"code": "not_found", "message": f"{path} not found"}
            return r.fulfill(status=404, content_type="application/json", body=json.dumps(body))
        if empty_devices and path in ("device-lab/devices", "device-lab/snapshots", "device-lab/profiles"):
            return r.fulfill(status=200, content_type="application/json", body=json.dumps(lst([])))
        if req.method == "PATCH" and path.startswith("device-lab/profiles/"):
            try:
                LabProfileUpdate.model_validate(json.loads(req.post_data or "{}"))
            except ValidationError as e:
                det = [{"loc": ["body", *x["loc"]], "msg": x["msg"], "type": x["type"]} for x in e.errors()]
                body = {"code": "invalid_request", "message": "request validation failed", "details": det}
                return r.fulfill(status=422, content_type="application/json", body=json.dumps(body))
        return fake.route(r)

    return route


def review_fixes(browser: Browser, base: str, dist: Path) -> list[str]:
    """The frontend review fixes, one named check each; returns the failed ones (and page/console errors)."""
    results: list[tuple[str, bool]] = []
    errors: list[str] = []

    def check(name: str, ok: Any, seen: Any = None) -> None:
        results.append((name, bool(ok)))
        print("PASS" if ok else "FAIL", name, json.dumps(seen, default=str)[:400])

    def new_page(route: Any, **ctx: Any) -> Page:
        page = browser.new_context(**ctx).new_page()
        page.on("pageerror", lambda e: errors.append(f"page error: {e}"))
        # the 404/422 answers below are logged by Chromium as failed resources; anything else is an error
        page.on(
            "console",
            lambda m: (
                errors.append(f"console {m.text}")
                if m.type == "error" and not re.search(r"status of (404|422)", m.text)
                else None
            ),
        )
        page.route("**/api/v1/**", route)
        page.route_web_socket("**/api/v1/ws", lambda ws: None)
        return page

    desktop = {"viewport": {"width": 1440, "height": 900}}
    fake = Fake()
    fake.sessions["sess-2"]["status"] = "failed"
    fake.sessions["sess-2"]["status_reason"] = "the browser exited during start (code 1)"
    page = new_page(strict_route(fake), **desktop)

    # session report: applied profile noise is not shown as "not applied"; other INFO rows still are
    page.goto(base + "#/device-lab/sessions/sess-1")
    page.wait_for_selector("table.tbl tbody tr")
    noise = page.evaluate(ROW, "fingerprint.noise")
    req = noise[0][4] if noise else ""  # Adapter, Parameter, Result, Device value, Requested
    check(
        "report: noise row Requested shows the applied value",
        noise
        and req.startswith("profile")
        and "applied, not verifiable by a page" in req
        and "not applied" not in req.replace("applied, not", ""),
        noise,
    )
    title = page.evaluate(
        """() => { const tr = [...document.querySelectorAll('table.tbl tbody tr')]
          .find(t => t.cells[1]?.innerText.trim() === 'fingerprint.noise'); return tr ? tr.cells[4].title : null }"""
    )
    check("report: noise row Requested tooltip is the requested value", title == "profile", title)
    plain_info = page.evaluate(
        """() => [...document.querySelectorAll('table.tbl tbody tr')]
          .filter(t => t.cells[2]?.querySelector('[data-status]')?.dataset.status === 'INFO' && !t.cells[6]?.innerText.trim())
          .map(t => [t.cells[1].innerText.trim(), t.cells[4].innerText.trim()])"""
    )
    check(
        "report: INFO rows without a mechanism still say not applied",
        plain_info and all(c == "— (not applied)" for _, c in plain_info),
        plain_info[:4],
    )
    raw = page.locator("details pre").text_content() or ""
    check(
        "report: raw JSON includes validation_report rows",
        '"validation_report"' in raw and '"fingerprint.noise"' in raw,
        len(raw),
    )

    # a failed session's reason is visible text on the list, not only a tooltip
    page.goto(base + "#/device-lab/sessions")
    page.wait_for_selector("table.tbl tbody tr")
    vis = page.get_by_text("the browser exited during start (code 1)", exact=True)
    vis.wait_for(timeout=5000)
    check("sessions: failed reason shown as text", vis.count() == 1 and vis.is_visible(), vis.count())
    failed_row = page.get_by_role("row").filter(has_text="the browser exited during start (code 1)")
    try:
        tip_a11y(page, failed_row, re.compile(r"^Status reason: "), "the browser exited during start (code 1)")  # named by its row
        tip_err = ""
    except Exception as e:  # expect() raises AssertionError, a missing element Playwright's TimeoutError
        tip_err = str(e)[:300]
    check("sessions: the status reason (i) opens by click, Enter and Space, closes on Esc; lazy body", not tip_err, tip_err)
    check("sessions: the reason is one text again once its (i) is closed", vis.count() == 1, vis.count())
    page.emulate_media(reduced_motion="reduce")
    durations = page.evaluate(
        """() => [...document.querySelectorAll('.tip-pop, .btn')].slice(0, 20)
          .flatMap(e => getComputedStyle(e).transitionDuration.split(',').map(d => parseFloat(d) * 1000))"""
    )
    check("reduced motion: popovers and buttons have no transition", durations and max(durations) < 1, durations[:6])
    page.emulate_media(reduced_motion="no-preference")

    # profile editor: the manual rate is required; a 422 whose path no Field covers is shown on the page
    page.goto(base + "#/device-lab/profiles/prof-office")
    page.get_by_label("Manual rate").check()
    rate = page.get_by_label("Rate (×slower, 1–20)")
    check(
        "editor: manual rate input is required and empty is invalid",
        rate.evaluate("e => e.required && !e.validity.valid"),
    )
    before = len(fake.sent)
    page.get_by_role("button", name="Save", exact=True).click()
    page.wait_for_timeout(500)
    check(
        "editor: Save with an empty manual rate is blocked by the browser",
        not any(m == "PATCH" for m, _, _ in fake.sent[before:]),
        fake.sent[before:],
    )
    rate.evaluate("e => e.removeAttribute('required')")  # what an older page or another client would send
    page.get_by_role("button", name="Save", exact=True).click()
    page.wait_for_timeout(800)
    alerts = [t.strip() for t in page.locator("main [role=alert]").all_inner_texts()]
    check(
        "editor: model-level 422 reason shown on the page",
        any("manual throttling needs cpu_rate" in a for a in alerts),
        alerts,
    )
    # a covered field error stays on its Field and is not repeated at the top
    page.get_by_label("Off", exact=True).check()
    page.get_by_label("Name", exact=True).fill("x" * 3)
    page.evaluate("""() => document.querySelector('input[maxlength="128"]').removeAttribute('maxlength')""")
    page.get_by_label("Name", exact=True).fill("y" * 200)
    page.get_by_role("button", name="Save", exact=True).click()
    page.wait_for_timeout(800)
    alerts = [t.strip() for t in page.locator("main [role=alert]").all_inner_texts()]
    check("editor: a field error shows once, on its Field", len(alerts) == 1 and "128" in alerts[0], alerts)

    # the noise text names the build feature
    page.goto(base + "#/device-lab/profiles/prof-office")
    page.get_by_label("Noise mode").select_option("profile")
    check(
        "editor: profile noise text states the profile_noise build",
        page.get_by_text("Needs the LDS Chromium build (profile_noise)").count() == 1,
    )

    # deleted ids: a statement and a way back, not Loading… forever
    for h, text, link in (
        ("profiles/gone", "This configuration profile does not exist", "All configuration profiles"),
        ("sessions/gone", "This session does not exist", "All sessions"),
        ("devices/gone", "This device does not exist", "All devices"),
    ):
        page.goto(base + "#/device-lab/" + h)
        page.wait_for_timeout(1200)
        main = page.locator("main").inner_text()
        check(
            f"404 {h}: says it does not exist, links back",
            text in main and page.get_by_role("link", name=link).count() == 1 and "Loading" not in main,
            main[-200:],
        )

    # LAN inbox buttons have per-row names that start with the visible label
    page.goto(base + "#/device-lab/transfer")
    page.wait_for_selector("text=Inbox (1)")
    names = page.evaluate(
        """() => [...document.querySelectorAll('table.tbl button')]
          .filter(b => ['Save snapshot', 'Delete'].includes(b.innerText.trim()) && b.closest('table').innerText.includes('Save to'))
          .map(b => b.getAttribute('aria-label'))"""
    )
    check(
        "LAN inbox: per-row aria-labels",
        len(names) == 2
        and names[0].startswith("Save snapshot from the submission of ")
        and names[1].startswith("Delete the submission of "),
        names,
    )
    page.context.close()

    # no devices at all (fresh install): an unknown device id still resolves
    page = new_page(strict_route(Fake(), empty_devices=True), **desktop)
    page.goto(base + "#/device-lab/devices/gone")
    page.wait_for_timeout(1500)
    main = page.locator("main").inner_text()
    check("404 device on an empty install: not Loading… forever", "This device does not exist" in main, main[-120:])
    page.context.close()

    # phone and tablet widths in dark mode: no sideways page scroll; on a phone the lab nav is one row
    for w in (390, 768):
        page = new_page(Fake().route, viewport={"width": w, "height": 844}, color_scheme="dark")
        for r in LAYOUT_ROUTES:
            page.goto(base + "#/device-lab/" + r)
            page.wait_for_timeout(1200)
            if r == "benchmarks":
                bx = page.locator("input[type=checkbox]")
                bx.nth(0).check()
                bx.nth(1).check()
                page.wait_for_timeout(1000)
            m = page.evaluate(MAIN)
            ok = m["scroll"] <= m["client"] and m["doc"] <= m["vw"]
            if w == 390:
                ok = ok and m["labNav"] is not None and m["labNav"] < 60
            check(f"{w}px {r}: no sideways page scroll" + (", one-row lab nav" if w == 390 else ""), ok, m)
        page.context.close()

    # a device's name (a LAN submission or an imported file names it) is text in the benchmark chart's HTML tooltip
    fake = Fake()
    fake.docs["snap-windows_chrome_nvidia"].device.name = '<img src=x id=lds-xss onerror="window.ldsXss=1">'
    page = new_page(fake.route, **desktop)
    page.goto(base + "#/device-lab/benchmarks")
    bx = page.locator("input[type=checkbox]")
    bx.nth(0).check()
    bx.nth(1).check()
    chart = page.get_by_role("img", name=re.compile("Benchmark medians"))
    chart.wait_for()
    box = chart.bounding_box() or {"x": 0, "y": 0, "width": 0, "height": 0}
    tip = chart.locator("div", has_text="median")
    for y in range(int(box["height"]) - 74, 40, -20):  # rows across the bars, upwards from the axis (grid bottom 72 px)
        for x in range(70, int(box["width"]) - 16, 3):
            page.mouse.move(box["x"] + x, box["y"] + y)
            if tip.count() and tip.first.is_visible():
                break
        else:
            continue
        break
    html = tip.first.inner_html() if tip.count() else ""
    check(
        "benchmarks: a device name is text in the chart tooltip, not markup",
        "&lt;img src=x id=lds-xss" in html and page.locator("#lds-xss").count() == 0 and not page.evaluate("window.ldsXss"),
        html[:200],
    )
    page.context.close()

    # the desktop shell is unchanged: the main nav is the 192 px left sidebar
    page = new_page(Fake().route, **desktop)
    page.goto(base + "#/device-lab/devices")
    page.wait_for_timeout(1000)
    box = page.get_by_role("navigation", name="Main").bounding_box()
    check(
        "desktop: main nav is the 192 px left sidebar",
        box is not None and round(box["width"]) == 192 and box["x"] == 0 and box["height"] == 900,
        box,
    )
    page.context.close()

    cap = (dist / "capture.html").read_text()
    check(
        "capture.html names the Import / Export tab",
        "Device Lab → Import / Export" in cap and "Device Lab → Transfer" not in cap,
    )
    check("no page or console errors", not errors, errors[:5])
    failed = [n for n, ok in results if not ok]
    print(f"review fixes: {len(results) - len(failed)}/{len(results)} checks passed")
    return [f"review check failed: {n}" for n in failed] + errors


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--dist", type=Path, default=DIST, help="built SPA (cd frontend && npm run build)")
    p.add_argument("--screenshots", type=Path, help="directory for full-page screenshots")
    args = p.parse_args()
    if not (args.dist / "index.html").is_file():
        sys.exit(f"{args.dist} has no index.html: run `npm run build` in frontend/")
    if args.screenshots:
        args.screenshots.mkdir(parents=True, exist_ok=True)
    srv = HTTPServer(("127.0.0.1", 0), functools.partial(Quiet, directory=str(args.dist)))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    fake = Fake()
    problems: list[str] = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        page.on("pageerror", lambda e: problems.append(f"page error: {e}"))
        # the event socket has no server here; expected 4xx (409 on delete) are asserted by the flow
        page.on(
            "console",
            lambda m: (
                problems.append(f"console {m.type}: {m.text}")
                if m.type == "error" and "WebSocket" not in m.text and "status of 4" not in m.text
                else None
            ),
        )
        page.route("**/api/v1/**", fake.route)
        page.route_web_socket("**/api/v1/ws", lambda ws: setattr(fake, "ws", ws))  # events come from the mock
        try:
            run(page, f"http://127.0.0.1:{srv.server_port}/", fake, args.screenshots)
            problems += review_fixes(browser, f"http://127.0.0.1:{srv.server_port}/", args.dist)
        except Exception:
            shot(page, args.screenshots, "failure")
            print("\n".join(problems))
            raise
        finally:
            browser.close()
            srv.shutdown()
    problems += [f"unexpected request {u}" for u in fake.unknown]
    for item in problems:
        print("PROBLEM", item)
    print("device lab mock smoke:", "FAILED" if problems else "OK")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
