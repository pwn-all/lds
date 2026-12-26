"""Device Lab sessions: a lab profile applied to a new, ephemeral browser profile (nothing inherited from
another session), verified by the capture page inside it, with CPU throttling measured and calibrated."""

from __future__ import annotations

import asyncio
import builtins
import contextlib
import re
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import ValidationError
from sqlalchemy import and_, func, or_, select, update

from lds import __version__
from lds.core.errors import Conflict, LdsError, NotFound
from lds.core.jobs import JobContext
from lds.core.logging import get_logger
from lds.devicelab import engines, tls, webrtc
from lds.devicelab.calibrate import calibrate, control_medians
from lds.devicelab.profiles import referenced, spec_of
from lds.devicelab.registry import changed
from lds.devicelab.report import GPU_THROTTLE, THROTTLE, build_report, stun_tiers
from lds.devicelab.resolve import (
    MISSING_ANDROID_EMOJI_3D,
    REDUCED_LANGUAGES,
    SAFARI_PROTECTION_NOISE,
    direct_ice,
    noised_surfaces,
    resolve,
)
from lds.devicelab.schemas import (
    CONTROL_SET,
    GPU_SET,
    CalibrateRequest,
    DeviceSnapshotDoc,
    ExpectedRow,
    LabProfileCreate,
    LabProfileUpdate,
    PerformanceSettings,
    SessionCreate,
)
from lds.devicelab.validator import validate_profile
from lds.diagnostics.browser import CAPTURE_PAGE
from lds.media.audio import VirtualAudio
from lds.models.orm import LabSession
from lds.platform import cpu_quota
from lds.runtime import control, display, webkit
from lds.runtime.browser import emulation, gpu
from lds.schemas.camera import CameraBody
from lds.schemas.environment import BrowserEnvironmentConfig
from lds.schemas.profile import DEVICE_LABEL, MediaConfig, ProfileCreate
from lds.services import chrome_ranges, diag_settings, exit_locale
from lds.services.accuracy import BY_KEY
from lds.services.consistency import (
    DEVICE_LAB_GROUP,
    FAIL_CLOSED,
    NOISE_HINT,
    NOISE_UNSUPPORTED,
    PATCHED,
    PROXY_MODE_KINDS,
    READBACK_HINT,
    READBACK_UNSUPPORTED,
)

GROUP = DEVICE_LAB_GROUP
BASE_FIELDS = ("network_id", "camera_id", "media", "permissions", "isolation", "browser_build_id", "start_urls")
ACTIVE = ("starting", "running", "stopping")
PAGE_TIMEOUT = 120.0  # per capture-page run; the runtime scales it by the live throttling rate
ENDED = ("STOPPED", "CRASHED", "ERROR")  # browser profile statuses that end a running session
# Verification render (ТЗ FR-012 §10.2), in a blank tab of the session: MAX_TEXTURE_SIZE enforced by texImage2D at the
# limit and one above it, WebGL2 in a canvas, an OffscreenCanvas and a worker, and one gpu.webgl_fill draw read back
# from a framebuffer (exact under profile noise, which touches only the canvas's own pixels). report.py judges it.
WEBGL_PROBE = r"""(async () => {
  const tex = (gl) => {
    for (let i = 0; i < 10 && gl.getError() !== gl.NO_ERROR; i++);
    const max = gl.getParameter(gl.MAX_TEXTURE_SIZE);
    gl.bindTexture(gl.TEXTURE_2D, gl.createTexture());
    const up = (n) => { gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, n, 1, 0, gl.RGBA, gl.UNSIGNED_BYTE, null);
                        return gl.getError(); };
    return { max, at: up(max), above: up(max + 1) };
  };
  const draw = (gl) => {
    const p = gl.createProgram();
    for (const [type, src] of [[gl.VERTEX_SHADER, 'attribute vec2 p; void main() { gl_Position = vec4(p, 0.0, 1.0); }'],
        [gl.FRAGMENT_SHADER, `precision mediump float; uniform float seed; void main() { float acc = 0.0;
          for (int i = 0; i < 32; i++) { float a = gl_FragCoord.x * 0.013 + gl_FragCoord.y * 0.007 + seed
            + float(i) * 0.1; float s = sin(a); float c = cos(a); acc += s * s + c * c; }
          gl_FragColor = vec4(acc / 32.0, 0.5, 0.25, 1.0); }`]]) {
      const s = gl.createShader(type); gl.shaderSource(s, src); gl.compileShader(s); gl.attachShader(p, s);
    }
    gl.linkProgram(p);
    if (!gl.getProgramParameter(p, gl.LINK_STATUS)) return { error: 'program: ' + gl.getProgramInfoLog(p) };
    gl.useProgram(p);
    const t = gl.createTexture();
    gl.bindTexture(gl.TEXTURE_2D, t);
    gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, 256, 256, 0, gl.RGBA, gl.UNSIGNED_BYTE, null);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.NEAREST);
    gl.bindFramebuffer(gl.FRAMEBUFFER, gl.createFramebuffer());
    gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, t, 0);
    gl.viewport(0, 0, 256, 256);
    gl.bindBuffer(gl.ARRAY_BUFFER, gl.createBuffer());
    gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 3, -1, -1, 3]), gl.STATIC_DRAW);
    const loc = gl.getAttribLocation(p, 'p');
    gl.enableVertexAttribArray(loc);
    gl.vertexAttribPointer(loc, 2, gl.FLOAT, false, 0, 0);
    gl.drawArrays(gl.TRIANGLES, 0, 3);
    const px = new Uint8Array(4);
    gl.readPixels(128, 128, 1, 1, gl.RGBA, gl.UNSIGNED_BYTE, px);
    return { pixel: [...px], gl_error: gl.getError() };
  };
  const gl = document.createElement('canvas').getContext('webgl');
  const gl2 = document.createElement('canvas').getContext('webgl2');
  const out = { webgl2: { canvas: gl2 !== null, offscreen: new OffscreenCanvas(1, 1).getContext('webgl2') !== null },
                texture: {} };
  if (gl) out.texture.canvas = tex(gl);
  if (gl2) out.texture.webgl2 = tex(gl2);
  const src = `const tex = ${tex}; onmessage = () => { const gl = new OffscreenCanvas(1, 1).getContext('webgl');
    postMessage({ webgl2: new OffscreenCanvas(1, 1).getContext('webgl2') !== null, texture: gl && tex(gl) }); };`;
  const w = new Worker(URL.createObjectURL(new Blob([src], { type: 'text/javascript' })));
  const r = await new Promise((res) => {
    w.onmessage = (e) => res(e.data);
    w.onerror = (e) => res({ error: 'worker: ' + e.message });
    setTimeout(() => res({ error: 'worker timeout' }), 20000);
    w.postMessage(0);
  });
  w.terminate();
  if (r.error) out.worker_error = r.error;
  else { out.webgl2.worker = r.webgl2; if (r.texture) out.texture.worker = r.texture; }
  out.render = gl ? draw(gl) : { error: 'no WebGL context' };
  return out;
})()"""

log = get_logger(__name__)


def _now() -> datetime:
    return datetime.now(UTC)


def _page_built() -> None:
    if not CAPTURE_PAGE.is_file():
        raise LdsError(
            "web_ui_not_built",
            "the Device Lab capture page is not built",
            status=409,
            hint="cd frontend && npm run build",
        )


HEADLESS_FALLBACK = (
    "the device's window ends at {right}x{bottom} px, beyond this host's screen ({w}x{h} px): a headed window would "
    "be refused (window_exceeds_screen) or opened smaller than its page, so the session runs headless with the "
    "device's viewport and scale"
)


def with_fonts(resolved: dict[str, Any], r: Any) -> dict[str, Any]:
    """A session's stored plan with the font rows and font set of the plan `r` (Sessions._replan_fonts)."""

    # A fetch can supply Noto 3D Emoji and make the two text comparisons applicable.
    def font_row(p: str) -> bool:
        return p.startswith("fonts.") or p in ("render.text_metrics", "render.text_scripts")

    fonts = [x.model_dump(mode="json") for x in r.rows if font_row(x.parameter)]
    return {
        **resolved,
        "rows": [x for x in resolved["rows"] if not font_row(x["parameter"])] + fonts,
        "env": {**resolved["env"], "fonts": r.env.fonts.model_dump(mode="json", exclude_none=True)},
    }


def headless_fallback(env: BrowserEnvironmentConfig, screen: tuple[int, int] | None) -> ExpectedRow | None:
    """LD9 for a session: a profile left headed (headless None) on a host with its own screen (a Windows desktop, a
    Mac's display) whose device window does not fit it (a Mac at scale 2 or a phone on a 1920x1080 desktop) would
    not start; a session has no other mode to choose, so it runs headless and its plan says why. None: it fits.
    `screen`: display.window_screen's, the screen the window would open on (None: none of its own)."""
    if env.headless is not None or screen is None:
        return None
    right, bottom = display.window_extent(env)
    if right <= screen[0] and bottom <= screen[1]:
        return None
    why = HEADLESS_FALLBACK.format(right=right, bottom=bottom, w=screen[0], h=screen[1])
    return ExpectedRow(adapter="display", parameter="display.headless", requested=True, plan="INFO", reason=why)


def device_microphone(doc: DeviceSnapshotDoc | None, media: Any, pulseaudio: bool) -> dict[str, Any] | None:
    """The session's microphone where the device had one: LDS's virtual microphone (patch 0066's WAV, else
    PulseAudio), silent or the base profile's virtual microphone's source, under the device's own microphone and
    speaker names (a Mac or a phone that lists no microphone reads as a server); every microphone it named (patch
    0066: a phone's Speakerphone and Headset earpiece), not the default entries the browser makes itself
    (engines.captured_devices). None where the base profile sets a fake-capture file or names its devices itself."""
    current = MediaConfig.model_validate(media or {})
    devices = doc.value("capabilities", "media_devices") if doc is not None else None
    if current.microphone == "fake_file" or not pulseaudio or not isinstance(devices, list):
        return None
    named = (current.microphone_label, current.speakers_label, current.microphone_extra_labels)
    if current.microphone == "virtual" and named != ("Microphone", "Speakers", []):
        return None
    if not any(isinstance(d, dict) and d.get("kind") == "audioinput" for d in devices):
        return None

    groups: dict[str, int] = {}  # collector 1.11.5: the device's groupId classes (patch 0066 "group")

    def names(kind: str) -> list[str]:
        out = []
        for d in engines.captured_devices(doc, kind):
            name = d["label"].replace("\u00a0", " ")[:63].strip()
            if DEVICE_LABEL.fullmatch(name):
                out.append(name)
                if isinstance(d.get("group"), int) and not isinstance(d["group"], bool):
                    groups[name] = d["group"]
        return out

    mics = names("audioinput")[:8] or ["Microphone"]
    # Chrome's ranking of the device's microphones (its user's pick first): where its named default entry stood
    listed = [d.get("label") for d in devices if isinstance(d, dict) and d.get("kind") == "audioinput"]
    default_at = next((i for i, x in enumerate(listed) if isinstance(x, str) and " - " in x), 0)
    speakers = (names("audiooutput") or ["Speakers"])[0]
    source = current.microphone_source.model_dump(mode="json") if current.microphone_source else {"kind": "silence"}
    kept = {n: g for n, g in groups.items() if n in (*mics, speakers)}
    modes = doc.value("capabilities", "microphone_modes") if doc is not None else None  # the capture page's
    span = ((modes or {}).get("capabilities") or {}).get("latency") if isinstance(modes, dict) else None
    lo, hi = (span.get("min"), span.get("max")) if isinstance(span, dict) else (None, None)
    latency = None
    if isinstance(lo, int | float) and isinstance(hi, int | float) and 0 < lo <= hi <= 0.5:
        latency = [lo, hi]
    return {**current.model_dump(mode="json"), "microphone": "virtual", "microphone_source": source,
            "microphone_label": mics[0], "microphone_extra_labels": mics[1:], "speakers_label": speakers,
            "device_groups": kept, "microphone_latency": latency, "microphone_default_index": min(default_at, 8),
            **microphone_format(modes)}  # fmt: skip


def microphone_format(modes: Any) -> dict[str, Any]:
    """The device microphone's channels (capabilities.channelCount.max: a Pixel 9a's 2, a MacBook's 1) and whether
    its Chrome lists the platform's echo canceller (echoCancellation "all": Mac, Android; patch 0098); nothing the
    capture did not read."""
    caps = (modes or {}).get("capabilities") if isinstance(modes, dict) else None
    if not isinstance(caps, dict):
        return {}
    out: dict[str, Any] = {}
    count = caps.get("channelCount")
    if isinstance(count, dict) and count.get("max") in (1, 2) and not isinstance(count["max"], bool):
        out["channels"] = count["max"]
    if isinstance(echo := caps.get("echoCancellation"), list):
        out["echo_canceller"] = "all" in echo
    return out


CAMERA_NAME = "Device Lab · {label}"


def device_camera_label(doc: DeviceSnapshotDoc | None, *, exact: bool = False) -> str | None:
    """The device's first camera's name; None for a device that listed no camera. `exact`: as the page read it (an
    engine file camera's, which keeps Apple's NBSP and Chrome's USB model suffix "(05ac:8600)"); else as a
    v4l2loopback card label (32 bytes with its NUL), without the suffix and the characters a label cannot hold."""
    devices = doc.value("capabilities", "media_devices") if doc is not None else None
    labels = [d.get("label") or "" for d in devices or [] if isinstance(d, dict) and d.get("kind") == "videoinput"]
    if not labels:
        return None
    if exact:
        label = re.sub(r"[\x00-\x1f\x7f]", "", labels[0]).strip()
        while len(label.encode()) > 127:
            label = label[:-1]
        return label or "Camera"
    own = labels[0].replace("\u00a0", " ")  # Apple writes "MacBook\u00a0Air"
    label = re.sub(r"\s*\([0-9a-fA-F]{4}:[0-9a-fA-F]{4}\)$", "", own)
    label = re.sub(r"[^\w .()\-]", "", label).strip()
    while len(label.encode()) > 31:
        label = label[:-1].rstrip()
    return label or "Camera"


def microphone_ring(media: dict[str, Any] | None, sid: str) -> dict[str, Any] | None:
    """WebKit 0063: the base profile's microphone source that is no WAV file (a stream, a tone, another file) as the
    live ring LDS feeds while the session runs (VirtualAudio, at the mock microphone's 48 kHz mono); None for
    silence or a library without 0063."""
    src = (media or {}).get("microphone_source") or {}
    if src.get("kind") in (None, "silence") or "audio_live" not in webkit.features():
        return None
    where = Path(tempfile.gettempdir()) / f"lds-mic-{sid[:13]}"
    return {"microphone_source": src, "sample_rate": 48000, "channels": 1, "dir": str(where),
            "ring": str(where / "mic.ring")}  # fmt: skip


def microphone_wav(media: dict[str, Any] | None) -> str | None:
    """The base profile's microphone file when WebKit's microphone can play it (0058: a WAV file), else None (WebKit
    gives silence, as the virtual microphone's default)."""
    src = (media or {}).get("microphone_source") or {}
    path = str(src.get("path") or "")
    return path if src.get("kind") == "file" and path.lower().endswith(".wav") else None


async def device_camera(cameras: Any, label: str, actor: str, *, file: bool = False) -> str | None:
    """A Chromium session's camera where the device had one, made once and shared by the sessions
    of devices with that name. `file` (a build with patch 0065: portable, no root): the engine's
    file camera under the device's exact name; else LDS's v4l2loopback camera, None where this host has none (no
    lds-helper). shortcut: one camera, the device's first; a phone's front and back cameras would need one each."""
    backend = "chromium_fake_capture" if file else "v4l2loopback"
    name = CAMERA_NAME.format(label=label)[:128]
    for cam in await cameras.list():
        if cam.name == name and cam.backend == backend:
            return str(cam.id)
    try:
        cam = await cameras.create(CameraBody(name=name, os_label=label, backend=backend), actor)
    except LdsError as e:
        log.info("device lab: no camera for the session (%s)", e.code)
        return None
    return str(cam.id)


def _target(doc: DeviceSnapshotDoc | None, snapshot_id: str) -> dict[str, Any]:
    """What relative throttling compares with: the target's control-set medians and their benchmark versions."""
    benchmarks = doc.benchmarks if doc else []
    return {
        "snapshot_id": snapshot_id,
        "medians": control_medians(benchmarks),
        "gpu_medians": control_medians(benchmarks, names=GPU_SET),  # the GPU process's quota (throttling.gpu)
        "versions": {b.name: b.version for b in benchmarks},
    }


EXIT_PARAMS = {"browser.languages": "languages", "browser.locale": "locale", "browser.timezone": "timezone"}
EXIT_REASON = "the session's exit decides it at start: a page's place-bound values follow the exit"


def follows_exit(sess: Any) -> bool:
    """The session's Device Lab profile lets the exit decide the time zone, position, languages and locale."""
    cfg = ((sess.profile_doc.get("profile") or {}).get("configuration_settings") or {}).get("browser") or {}
    return bool(cfg.get("follow_exit", True))


def exit_rows(
    rows: list[dict[str, Any]], got: dict[str, Any], engine: str, classes: dict[str, Any] | None = None
) -> list[dict[str, Any]]:
    """The plan's rows expecting what the exit gave (lds.services.exit_locale.exit_values) instead of the capture's;
    `classes`: by parameter, the class value in the exit's language (class_values) where nothing captured it."""
    out = []
    for r in rows:
        want = got.get(EXIT_PARAMS.get(r["parameter"], ""))
        if r["parameter"] == "browser.accept_language" and engine == "webkit" and got.get("languages"):
            want = engines.safari_accept_language(got["languages"])
        if r["parameter"] == "capabilities.speech_voices" and got.get("speech_voices") and r.get("requested"):
            # the language's default; a Mac's list named in the exit's language where exit_values renamed it
            same = {v.get("name") for v in r["requested"]} >= {v.get("name") for v in got["speech_voices"]}
            first = got["speech_voices"][0]["name"]
            want = exit_locale.voice_first(r["requested"], first) if same else got["speech_voices"]
        elif r.get("source") is None and r["parameter"] in (classes or {}) and r["plan"] in ("APPLY", "NOT_REQUESTED"):
            # nothing captured: the class's in the exit's language, or none where that language has none (ChromeOS'
            # voices), whatever the device's own language had
            want = (classes or {})[r["parameter"]]
            if want is None and r["plan"] == "APPLY":
                r = {**r, "requested": None, "plan": "NOT_REQUESTED", "mechanism": "", "accuracy": None,
                     "reason": f"{EXIT_REASON}; the exit's language has no class value"}  # fmt: skip
            elif want is not None and r["plan"] == "NOT_REQUESTED":
                r = {**r, "plan": "APPLY", "mechanism": PATCHED, "accuracy": CLASS_ACCURACY[r["parameter"]]}
        out.append({**r, "requested": want, "reason": EXIT_REASON} if want is not None else r)
    return out


# a class row exit_rows turns on (nothing captured, the device's language had none): its patch's, the class accuracy
# shortcut: the patch's mechanism without the session build's features; a build without 0047 shows MISMATCH instead
CLASS_ACCURACY = {"capabilities.speech_voices": BY_KEY["speech_voices_class"],
                  "browser.keyboard_layout": BY_KEY["keyboard_layout_class"]}  # fmt: skip


def class_values(env: dict[str, Any]) -> dict[str, Any]:
    """The class values that follow a session's languages (its exit's), by plan parameter: the voices and keyboard
    layout of a device whose capture has none (emulation.speech_voices, keyboard_layout)."""
    e = BrowserEnvironmentConfig.model_validate(env)
    voices = emulation.speech_voices(e)
    return {"capabilities.speech_voices": [v.model_dump() for v in voices] if voices else None,
            "browser.keyboard_layout": emulation.keyboard_layout(e)}  # fmt: skip


class Sessions:
    def __init__(self, c: Any, lab: Any) -> None:
        self.c = c
        self.lab = lab
        # one capture-page run at a time on this host: concurrent runs would slow each other's benchmarks
        self._measuring = asyncio.Lock()
        self.closing = False  # LDS is stopping: an interrupted start is left to recover() after the restart
        self._watcher: asyncio.Task[None] | None = None
        # running WebKit sessions: the interactive runner and what it holds (its TLS route, CPU quota)
        self._live: dict[str, tuple[webkit.Live, contextlib.AsyncExitStack]] = {}
        self._zone_followers: dict[str, asyncio.Task[None]] = {}  # a rotating proxy's exit re-check
        self._live_watch: set[asyncio.Task[None]] = set()  # held: the loop keeps only weak references

    # ---- records ---------------------------------------------------------------------------------------------
    async def list(self) -> builtins.list[LabSession]:
        async with self.c.db.session() as s:
            return builtins.list((await s.scalars(select(LabSession).order_by(LabSession.created_at.desc()))).all())

    async def get(self, session_id: str) -> LabSession:
        async with self.c.db.session() as s:
            row: LabSession | None = await s.get(LabSession, session_id)
        if row is None:
            raise NotFound("lab session", session_id)
        return row

    async def _record_job(self, session_id: str, job_id: str) -> None:
        """The start job's id in application_results (stop, recover() and a UI that reloads find the job there), in
        one UPDATE: the job may run before the creator writes it and save results it read without it, so both write
        it this way and no read-modify-write drops it."""
        values = {"application_results": func.json_set(LabSession.application_results, "$.job_id", job_id)}
        async with self.c.db.session() as s:
            await s.execute(update(LabSession).where(LabSession.id == session_id).values(**values))
            await s.commit()
        self.c.bus.publish("device_lab.changed", entity="session", id=session_id, action="update")

    async def _save(self, session_id: str, **fields: Any) -> LabSession:
        """Update fields (JSON columns are replaced, never mutated)."""
        row = await self._move(session_id, (), **fields)
        assert row is not None
        return row

    async def _move(self, session_id: str, only_if: tuple[str, ...], **fields: Any) -> LabSession | None:
        """_save, only from the `only_if` statuses (all when empty); None when the session was in another one.
        One conditional UPDATE: a stop and the start job cannot both win."""
        q = update(LabSession).where(LabSession.id == session_id)
        if only_if:
            q = q.where(LabSession.status.in_(only_if))
        async with self.c.db.session() as s:
            res = await s.execute(q.values(**fields))
            await s.commit()
        row = await self.get(session_id)
        if getattr(res, "rowcount", 0) != 1:
            return None
        self.c.bus.publish("device_lab.changed", entity="session", id=session_id, action="update")
        return row

    async def delete(self, session_id: str, actor: str) -> None:
        row = await self.get(session_id)
        if row.status in ACTIVE:
            raise Conflict(f"the session is {row.status}", hint="stop it first")
        async with self.c.db.session() as s:
            gone = await s.get(LabSession, session_id)
            if gone is None:  # a concurrent DELETE won
                raise NotFound("lab session", session_id)
            await s.delete(gone)
            await s.commit()
        await changed(self.c, "session", "delete", session_id, actor)

    # ---- start -----------------------------------------------------------------------------------------------
    async def create(self, body: SessionCreate, actor: str) -> tuple[LabSession, str]:
        """Validates and resolves now (an INVALID profile is refused with its issues); the job starts it."""
        _page_built()
        prof = await self.lab.profiles.get(body.profile_id)
        spec = spec_of(prof)
        base = await self.c.profiles.get(body.base_profile_id) if body.base_profile_id else None
        docs, status = await self.lab.registry.docs(referenced(spec))
        noised = await self.lab.registry.browser_noise(set(docs))
        headless: BrowserEnvironmentConfig | None = None  # set when the device's window does not fit this desktop
        while True:  # planned again for a headless start: the GPU probe of that launch context, not the desktop's
            host = await self.lab.host_info(base.browser_build_id if base else None, probe=True, env=headless)
            rep = validate_profile(spec, docs, host, status, noised)
            if rep.status == "INVALID":
                closed = next((i for i in rep.issues if i.severity == "error" and i.code in FAIL_CLOSED), None)
                raise LdsError(  # a protection this build cannot apply keeps its own code, as a browser profile start
                    closed.code if closed else "invalid_profile",
                    closed.message if closed else f"lab profile {spec.name!r} is INVALID",
                    status=422,
                    hint=closed.hint if closed else "fix the errors in the profile or its snapshots",
                    details=[i.model_dump(mode="json") for i in rep.issues],
                )
            r = resolve(spec, docs, host, noised)
            assert r.env is not None  # an environment the model refuses is an error issue: INVALID above
            screen = await display.window_screen(r.env, self.c.settings.desktop_session)
            fallback = headless_fallback(r.env, screen)  # the device's window larger than this desktop
            if fallback is None or headless is not None:
                break
            headless = r.env.model_copy(update={"headless": True})
        selected = engines.selected_docs(docs, r.sources)
        engine = engines.snapshot_engine(selected)
        chromium = not webkit.wants_webkit(engine)
        if chromium and not await self._ice_network(base, host.features):
            r.rows = [direct_ice(x) for x in r.rows]  # no placeholder network, no candidate (WebKit: its own)
        if fallback is not None:
            r.env = r.env.model_copy(update={"headless": True})
            r.rows.append(fallback)
        # e.g. no seed: fail closed, on Chromium and on WebKitGTK (LDS_NOISE_KEY needs the seed too)
        protected = not chromium and any(x.reason == SAFARI_PROTECTION_NOISE for x in r.rows)
        if noised_surfaces(spec.configuration_settings) and r.env.noise != "profile" and not protected:
            raise LdsError("noise_unsupported", NOISE_UNSUPPORTED, status=422, hint=NOISE_HINT)
        # e.g. a WebKitGTK without patch 0048: the opt-in fails closed too
        if any(x.parameter == "fingerprint.noise_readback" and x.plan == "UNSUPPORTED" for x in r.rows):
            raise LdsError("noise_readback_unsupported", READBACK_UNSUPPORTED, status=422, hint=READBACK_HINT)
        async with self.c.db.session() as s:
            n = await s.scalar(select(func.count()).select_from(LabSession).where(LabSession.profile_id == prof.id))
        browser: dict[str, Any] = {k: getattr(base, k) for k in BASE_FIELDS} if base else {}
        source = docs.get(r.sources.get("capabilities") or spec.source_snapshot_id)
        playable = host.pulseaudio or "audio_devices" in host.features  # patch 0066/0068 need no PulseAudio
        wants_mic = spec.configuration_settings.audio.input != "none"  # none: the base profile's own media settings
        if wants_mic and (mic := device_microphone(source, browser.get("media"), playable)) is not None:
            browser["media"] = mic
        cameras = self.c.extras.get("cameras")
        file = "file_cameras" in host.features  # the engine plays the camera (patch 0065): every OS, no root
        if (
            chromium
            and not browser.get("camera_id")
            and cameras is not None
            and (label := device_camera_label(source, exact=file))
        ):
            browser["camera_id"] = await device_camera(cameras, label, actor, file=file)
        elif (
            not (chromium or browser.get("camera_id"))
            and cameras is not None
            and "capture_files" in host.webkit_features
        ):
            # WebKit's device camera (0039's label) plays the file camera's picture (0056) instead of a test pattern
            listed = engines.webkit_device(selected).get("capture_devices") or []
            if first := next((d for d in listed if d[0] == "camera"), None):
                browser["camera_id"] = await device_camera(cameras, first[1], actor, file=True)
        if body.start_url:
            browser["start_urls"] = [body.start_url]
        try:
            new = ProfileCreate.model_validate(
                {
                    **browser,
                    "name": f"Lab · {spec.name[:100]} · {(n or 0) + 1}",
                    "group_name": GROUP,
                    "tags": [GROUP],
                    "description": "Ephemeral browser profile of a Device Lab session",
                    # the base profile's network choice too: what a page's STUN gets that its proxy does not carry
                    "environment": r.env.model_copy(update={"webrtc_no_udp": base.environment.get("webrtc_no_udp")})
                    if base and (base.environment or {}).get("webrtc_no_udp") in ("exit_ip", "hide")
                    else r.env,
                }
            )
        except ValidationError as e:
            raise LdsError("bad_session", str(e.errors(include_url=False)[0]["msg"]), status=422) from e
        target_id = spec.performance_settings.target_snapshot_id or spec.source_snapshot_id  # in docs: referenced
        row = LabSession(
            profile_id=prof.id,
            profile_version=prof.profile_version,
            profile_doc={
                "profile": spec.model_dump(mode="json"),
                "resolved": r.to_dict(),
                "validation": rep.model_dump(mode="json"),
                "host": host.summary(),
                # engine routing: a WebKit device (Safari/iOS) verifies on the WebKit backend, not Chromium
                "engine": engine,
                "snapshot_ids": sorted(referenced(spec)),
            },
            base_profile_id=body.base_profile_id,
            keep_browser_profile=body.keep_browser_profile,
            status="starting",
            benchmark_results={"target": _target(docs.get(target_id), target_id)},
        )
        async with self.c.db.session() as s:
            s.add(row)
            await s.commit()
        job = await self.c.jobs.submit(
            "device_lab.session", {"session_id": row.id, "actor": actor, "browser": new.model_dump(mode="json")}
        )
        await self._record_job(row.id, job.id)
        row = await self.get(row.id)
        await changed(self.c, "session", "create", row.id, actor, {"profile_id": prof.id, "job_id": job.id})
        return row, job.id

    async def _android_fonts(self, ctx: JobContext) -> None:
        """An Android device's session on Windows or macOS, whose OS has none of the files Android's fonts.xml names:
        the open Android set (lds.devicelab.open_fonts, AOSP's files pinned by SHA-256) into the font library first,
        as `lds fonts fetch android` does; the launch refused it otherwise (android_fonts_missing). Also when the
        session already has the fonts.xml set but the library misses a pinned file (a newer pin: Android's COLRv1
        emoji replacing the CBDT file LDS pinned first); not for another closed set. Noto 3D Emoji only for a capture
        that measured it, and without failing the session: its text rows then say what is missing."""
        from lds.devicelab import open_fonts

        env = BrowserEnvironmentConfig.model_validate((ctx.params["browser"] or {}).get("environment") or {})
        other_set = env.fonts is not None and env.fonts.android is None
        if sys.platform not in ("win32", "darwin") or other_set or emulation.font_platform(env) != "android":
            return
        held = open_fonts.summary(await self.lab.fonts.hashes())["sets"]["android"]
        if held["installed"] < held["files"]:
            await ctx.progress(0.06, f"fetching Android's open fonts ({held['files'] - held['installed']} files)")
            await open_fonts.fetch(self.lab.fonts, ["android"])
            await self._replan_fonts(ctx)
        if await self._lacks_emoji_3d(ctx):
            await ctx.progress(0.08, "fetching Noto 3D Emoji")
            try:
                await open_fonts.fetch(self.lab.fonts, ["emoji-3d"])
            except (LdsError, OSError) as e:
                log.warning("emoji_3d_not_fetched", error=str(e))
            else:
                await self._replan_fonts(ctx)

    async def _lacks_emoji_3d(self, ctx: JobContext) -> bool:
        """The session's plan wants Noto 3D Emoji and the library does not have it."""
        sess = await self.get(ctx.params["session_id"])
        return any(r["reason"] == MISSING_ANDROID_EMOJI_3D for r in sess.profile_doc["resolved"]["rows"])

    async def _replan_fonts(self, ctx: JobContext) -> None:
        """The session's font rows and font set planned again with the library the fetch filled: create() planned
        them with none of Android's files here, fonts.families UNSUPPORTED and the set left to the launch (a first
        Android session on Windows)."""
        sess = await self.get(ctx.params["session_id"])
        spec = LabProfileCreate.model_validate(sess.profile_doc["profile"])
        docs, _ = await self.lab.registry.docs(referenced(spec))
        browser = ctx.params["browser"] or {}
        host = await self.lab.host_info(browser.get("browser_build_id"))
        r = resolve(spec, docs, host, await self.lab.registry.browser_noise(set(docs)))
        if r.env is None or r.env.fonts is None:
            return
        resolved = with_fonts(sess.profile_doc["resolved"], r)
        browser["environment"] = {**(browser.get("environment") or {}), "fonts": resolved["env"]["fonts"]}
        await self._save(sess.id, profile_doc={**sess.profile_doc, "resolved": resolved})

    async def _ice_network(self, base: Any, features: Any) -> bool:
        """Whether WebRTC gets patch 0003's placeholder network, as the launch decides: behind any proxy (the relay
        carries the proxy's UDP or drops every datagram), or on a direct network or a VPN with patch 0092
        (webrtc_mdns_direct). A session without a base profile's network runs direct."""
        net = None
        if base is not None and base.network_id:
            try:
                net = await self.c.networks.get(base.network_id)
            except LdsError:
                return False
        if net is not None and net.kind in PROXY_MODE_KINDS:
            return "udp_relay" in features
        return "webrtc_mdns_direct" in features

    async def run_job(self, ctx: JobContext) -> dict[str, Any]:
        """Job device_lab.session: create and start the browser profile, calibrate relative throttling that has
        no calibration for this host and target, verify. Any failure: failed + reason, the browser profile goes."""
        sid, actor = ctx.params["session_id"], ctx.params.get("actor", "system")
        try:
            sess0 = await self.get(sid)
            if sess0.status != "starting":  # stopped before its job ran: nothing to start
                raise Conflict(f"the session is {sess0.status}")
            if sess0.application_results.get("job_id") != ctx.job_id:  # it ran before the creator recorded it
                await self._record_job(sid, ctx.job_id)
            if webkit.wants_webkit(sess0.profile_doc.get("engine")):  # Safari/iOS → the WebKit engine, no Chromium
                return await self._webkit_session(ctx, sid, actor)
            await ctx.progress(0.05, "creating the browser profile")
            await self._android_fonts(ctx)
            p = await self.c.profiles.create(ProfileCreate.model_validate(ctx.params["browser"]), actor)
            await self._save(sid, browser_profile_id=p.id)
            await ctx.progress(0.1, "starting the browser")
            p = await self.c.browsers.request_start(p.id, actor, wait=True)
            if p.status != "RUNNING":
                raise LdsError("start_failed", p.status_reason or f"the browser profile is {p.status}")
            build = await self.c.browsers.resolve_build(p)
            features = sorted((build.lds_patch or {}).get("features", [])) if build else []
            version = (
                {"id": build.id, "name": build.name, "version": build.version, "path": build.path} if build else None
            )
            shown: dict[str, Any] = {}  # where its window is and what draws its WebGL (two modes)
            with contextlib.suppress(Exception):  # a status the runtime did not answer: the session runs on
                status = await control.call(self.c.browsers.socket_path(p.id), "status")
                shown = {"display": status.get("display_mode"), "webgl": status.get("webgl_rendering")}
            runtime = {"lds": __version__, "build": version, "features": features, **shown}
            await self._save(sid, start_time=_now(), runtime_version=runtime)
            sess = await self.get(sid)
            perf = PerformanceSettings.model_validate(sess.profile_doc["profile"]["performance_settings"])
            target_id, cal = sess.benchmark_results["target"]["snapshot_id"], perf.calibration
            # the resolver applies a calibration only for this host and target; without one it requested rate 1
            host_key = sess.profile_doc["host"]["key"]
            usable = cal is not None and cal.host == host_key and cal.target_snapshot_id == target_id
            if self._throttled(sess) and perf.mode == "relative" and not usable:
                await ctx.progress(0.2, "calibrating CPU throttling")
                async with self._measuring:
                    await self._calibrate(sid, target_id, False, actor)
            if self._throttled(sess, GPU_THROTTLE) and perf.mode == "relative":
                await ctx.progress(0.5, "calibrating the GPU process's quota (cgroup cpu.max) on the GPU benchmarks")
                async with self._measuring:
                    await self._calibrate_gpu(sid)
            await ctx.progress(0.7, "verifying what the session applied")
            async with self._measuring:
                await self._verify(sid)
            # the browser profile's warning (an exit it could not locate: BrowserRuntimeManager.located_exit)
            if await self._move(sid, ("starting",), status="running", status_reason=p.status_reason) is None:
                raise Conflict(f"the session is {(await self.get(sid)).status}")  # a stop took it over
            await changed(self.c, "session", "start", sid, actor, {"browser_profile_id": p.id})
            return {"session_id": sid, "status": "running"}
        except (Exception, asyncio.CancelledError) as e:
            if self.closing:  # LDS stopping: the runtime outlives it, recover() ends the session after the restart
                raise
            why = await self._why_unreachable(sid, e)
            await self._fail(sid, why, actor)
            if why is e:
                raise
            raise why from e

    async def _why_unreachable(self, sid: str, error: BaseException) -> BaseException:
        """`error`, or for a runtime that is gone the same with what its browser profile says a moment later (Chromium's
        exit code): "closed the socket" alone does not name a crash."""
        pid = (await self.get(sid)).browser_profile_id
        if not isinstance(error, LdsError) or error.code != "runtime_unreachable" or pid is None:
            return error
        for _ in range(50):
            p = await self.c.profiles.get(pid)
            if p.status in ENDED:
                end = f"the browser profile is {p.status}" + (f": {p.status_reason}" if p.status_reason else "")
                return LdsError(error.code, f"{error.message}; {end}", status=error.status, hint=error.hint)
            await asyncio.sleep(0.1)
        return error

    async def _webkit_session(self, ctx: JobContext, sid: str, actor: str) -> dict[str, Any]:
        """A WebKit-engine profile (Safari/iOS) runs on the real WebKit engine: the WebKit verify first (its report),
        then the interactive session (webkit.Live) on the session's start URL, for a person (the live
        view) and an agent (input, evaluate, screenshot), until the session stops. With CPU throttling in the plan the
        control set is calibrated first under a cgroup quota (_webkit_throttle), and the session runs under it. With
        the TLS fingerprint in the plan, every run goes through the session's LDS TLS proxy on the base profile's
        network (lds.devicelab.tls), checked against the fingerprint echo of Settings → Diagnostics when one is set;
        the interactive session keeps that route."""
        if not webkit.available():
            raise LdsError("webkit_unavailable", f"no WebKit backend: {webkit.status()[1]}", status=503)
        sess = await self.get(sid)
        sources = sess.profile_doc["resolved"]["sources"]
        snapshots, _ = await self.lab.registry.docs(set(sources.values()))
        docs = engines.selected_docs(snapshots, sources)
        env, rows = sess.profile_doc["resolved"]["env"], sess.profile_doc["resolved"]["rows"]
        network_id = (ctx.params.get("browser") or {}).get("network_id")
        start_check = await self.c.browsers.check_network(network_id, follow_exit=follows_exit(sess))  # as Chromium's
        exit_zone = follows_exit(sess) or not env.get("timezone")  # the zone is the exit's: a new exit's follows
        unlocated = None  # an exit the start could not locate: the running session's reason says so, as Chromium's
        if follows_exit(sess):  # the exit decides every place-bound value, as Chromium's
            place, unlocated = await self.c.browsers.located_exit(network_id, start_check)  # else the fallback's
            voices = env.get("speech_voices") or engines.webkit_device(docs).get("speech_voices")  # the device's
            got = exit_locale.exit_values(place, "webkit", voices=voices)
            env, rows = {**env, **got}, exit_rows(rows, got, "webkit")
        else:
            if not env.get("timezone") and (tz := await self.c.browsers.exit_timezone(network_id, start_check)):  # R4
                env = {**env, "timezone": tz}
            if not env.get("geolocation") and (where := await self._exit_position(network_id)):
                env = {**env, "geolocation": where}
        permissions = engines.session_permissions(docs, (ctx.params.get("browser") or {}).get("permissions"))
        plan = [ExpectedRow.model_validate(r) for r in rows]
        tls_plan = next((r for r in plan if r.parameter == tls.PARAMETER and r.plan == "APPLY"), None)
        route: tls.Route | str | None = None
        if tls_plan is not None:
            target = tls_plan.requested.get("impersonate") if isinstance(tls_plan.requested, dict) else None
            order = tls_plan.requested.get("header_order") if isinstance(tls_plan.requested, dict) else None
            route = await tls.open_route(
                self.c,
                ctx.params.get("browser") or {},
                str(target),
                session_id=sid,
                env=env,
                start_check=start_check,
                header_order=order if isinstance(order, str) else None,
                partitioned_cookies=bool(
                    engines.webkit_device(docs).get("partitioned_cookies")
                    and "partitioned_cookies" in webkit.features()
                ),
            )
        live = route if isinstance(route, tls.Route) else None
        browser = ctx.params.get("browser") or {}
        if live is None and (network_id or (browser.get("isolation") or "process") != "process"):
            # fail closed: the engine reaches the profile's network only through this route; it would go out from
            # this host instead (a run without the 'tls' extra would open sites on the host's address)
            unplanned = "the plan has no TLS route (the browser adapter is off)"
            planned = (r.reason for r in plan if r.parameter == tls.PARAMETER)
            why = route if isinstance(route, str) else next(planned, unplanned)
            raise LdsError("network_unrouted", f"the WebKit session cannot reach its profile's network: {why}",
                           status=409, hint=tls.HINT)  # fmt: skip
        held = False  # the interactive session took the route over
        try:
            perf, results = None, sess.benchmark_results
            if self._throttled(sess):
                await ctx.progress(0.2, "calibrating the CPU quota (cgroup cpu.max) on the WebKit engine")
                async with self._measuring:
                    perf = await self._webkit_throttle(sess, env, docs, live)
                control_set = {"rate": perf["rate"], "rate_1": perf["base"], "rate_r": perf["measured"]}
                results = {**results, "calibration": perf["calibration"], "control_set": control_set}
            tls_row, network_rows = None, {}
            diag = await diag_settings.load(self.c)
            if tls_plan is not None and route is not None:
                await ctx.progress(0.7, "checking the TLS fingerprint of the session's network")
                tls_row = await asyncio.to_thread(tls.report_row, tls_plan, route, diag.tls_echo_url, env)
                for r in plan:
                    if r.plan != "APPLY":
                        continue
                    if r.parameter == tls.H3_PARAMETER:
                        network_rows[r.parameter] = tls.h3_row(r, route)
                    elif r.parameter == webrtc.PARAMETER:
                        await ctx.progress(0.75, "checking WebRTC's ICE on the session's network")
                        network_rows[r.parameter] = (
                            await webrtc.check(live, env, r, diag.stun_server) if live is not None
                            else webrtc.report_row(r, route, webrtc.NO_ROUTE.format(why=route), "", None)
                        )  # fmt: skip
            await ctx.progress(0.8, "verifying on the WebKit engine")
            report = await asyncio.to_thread(
                engines.webkit_verify, env, docs, plan, font_dir=self.lab.fonts.dir, perf=perf, route=live,
                tls_row=tls_row, network_rows=network_rows, permissions=permissions, echo=diag.tls_echo_url,
            )  # fmt: skip
            await ctx.progress(0.9, "starting the interactive WebKit session")
            start = ((ctx.params.get("browser") or {}).get("start_urls") or ["about:blank"])[0]
            camera = await self._camera_file((ctx.params.get("browser") or {}).get("camera_id"))
            media = (ctx.params.get("browser") or {}).get("media")
            mode = env.get("audio_input") or "file"  # the lab profile's audio.input (resolve: environment)
            mic = (
                None
                if mode == "none"
                else microphone_ring(media, sid) or microphone_wav(media)
                if mode == "live"
                else microphone_wav(media) or microphone_ring(media, sid)
            )
            await self._webkit_live(sid, env, docs, live, perf, start, permissions, camera, mic)
            held = True
            if network_id and exit_zone and env.get("timezone"):  # a network with exit_recheck_s
                ip = ((start_check or {}).get("summary") or {}).get("ip")
                live_view = self._live[sid][0]  # the zone only: WebKit takes the languages at the start
                follow = self.c.browsers.follow_exit_zone(
                    sid, network_id, env["timezone"], ip, lambda got: live_view.set_timezone(got["timezone"])
                )
                self._zone_followers[sid] = asyncio.get_running_loop().create_task(follow)
        finally:
            if live is not None and not held:
                await live.close()
        moved = await self._move(
            sid,
            ("starting",),
            status="running",
            status_reason=unlocated,
            start_time=_now(),
            runtime_version={
                "lds": __version__,
                "engine": "webkit",
                "build": webkit.build_info(),
                "display": self._live[sid][0].display_mode if sid in self._live else None,
                "webgl": webkit.webgl_rendering(env, webkit.features()),
            },
            benchmark_results=results,
            validation_report={**report, "verified_at": _now().isoformat()},
        )
        if moved is None:
            await self._close_live(sid)
            raise Conflict(f"the session is {(await self.get(sid)).status}")  # a stop took it over
        await changed(self.c, "session", "start", sid, actor, {"engine": "webkit", "summary": report["summary"]})
        return {"session_id": sid, "status": "running", "engine": "webkit"}

    async def _exit_position(self, network_id: str | None) -> dict[str, float] | None:
        """Where the session's network exit is (its last network check's GeoIP position): the position a page's granted
        geolocation request gets on WebKit, never this host's (WebKitGTK would ask GeoClue). City level: IP geolocation
        is approximate, the accuracy WebKit reports is the profile model's default."""
        loc = None
        with contextlib.suppress(LdsError):
            loc = await self.c.browsers.networks.exit_location(network_id)
        lat, lon = (loc or {}).get("latitude"), (loc or {}).get("longitude")
        if not isinstance(lat, int | float) or not isinstance(lon, int | float):
            return None
        return {"latitude": float(lat), "longitude": float(lon), "accuracy": 50.0}

    async def _camera_file(self, camera_id: str | None) -> str | None:
        """The rendered MJPEG file of the profile's engine file camera (rendered now if needed), or the ring of a live
        one (WebKit 0064), or None."""
        cameras = self.c.extras.get("cameras")
        if not camera_id or cameras is None or await cameras.backend_of(camera_id) != "chromium_fake_capture":
            return None
        try:
            cam = await cameras.get(camera_id)
            if cam.status not in {"ready", "running", "paused"} or not cam.device_path:  # as chromium_flags
                cam = await cameras.start(camera_id)
        except LdsError as e:
            log.info("device lab: no camera picture for the WebKit session (%s)", e.code)
            return None
        if str(cam.device_path).endswith(".ring") and "camera_live" not in webkit.features():
            log.info("device lab: this WebKit build cannot play the live camera %s (patch 0064)", cam.name)
            return None
        return str(cam.device_path) if cam.device_path else None

    async def _webkit_live(
        self,
        sid: str,
        env: dict[str, Any],
        docs: dict[str, DeviceSnapshotDoc],
        route: tls.Route | None,
        perf: dict[str, Any] | None,
        url: str,
        permissions: dict[str, str] | None = None,
        camera: str | None = None,
        microphone: str | dict[str, Any] | None = None,
    ) -> webkit.Live:
        """The session's interactive WebKit runner with the profile applied as in its verify, on its route and under
        its calibrated CPU quota; it holds both until _close_live. `camera`: the MJPEG file the device's first camera
        plays (0056), every camera of the device (a phone's back ones too, as a Chromium session's); `microphone`: the
        WAV file its first microphone plays (0058; else silence), or microphone_ring's live source, fed while it runs
        (0063)."""
        device = engines.session_device(docs, env)
        stack = contextlib.AsyncExitStack()
        if isinstance(microphone, dict):
            audio = VirtualAudio(Path(microphone["dir"]), microphone)
            try:
                await audio.start()
            except LdsError as e:  # no ffmpeg: the microphone stays silent, the session runs
                log.info("device lab: no live microphone for the WebKit session (%s)", e.code)
                microphone = None
            else:
                stack.push_async_callback(audio.stop)
                microphone = microphone["ring"]
        for kind, path in (("camera", camera), ("microphone", microphone)):
            if path and (devices := device.get("capture_devices")):
                first = next((i for i, d in enumerate(devices) if d[0] == kind), None)
                device["capture_devices"] = [(*d[:3], path) if i == first or (d[0] == "camera" == kind) else d
                                             for i, d in enumerate(devices)]  # fmt: skip
        try:
            if route is not None:
                stack.push_async_callback(route.close)
            quota = stack.enter_context(cpu_quota.cpu_quota(perf["rate"])) if perf and perf["rate"] > 1 else None
            from lds.runtime.browser.manager import display_mode

            shown, desk = display_mode(self.c.settings.desktop_session)  # a physical window where there is one
            live = await webkit.Live.start(
                env, url, font_dir=self.lab.fonts.dir, proxy=route.url if route else None,
                trust_proxy=route is not None, cgroup=quota, device=device,
                permissions=permissions, visible=shown in ("display", "desktop"), desktop=desk,
                **engines.webkit_surface(docs, webkit.features()), **engines.webrtc_run(docs, route),
            )  # fmt: skip
        except BaseException:
            await stack.aclose()
            raise
        stack.push_async_callback(live.close)  # first: the runner leaves its route and quota
        self._live[sid] = (live, stack)
        watch = asyncio.get_running_loop().create_task(self._watch_live(sid, live))
        self._live_watch.add(watch)
        watch.add_done_callback(self._live_watch.discard)
        return live

    async def _watch_live(self, sid: str, live: webkit.Live) -> None:
        """A WebKit runner that ends by itself (a crash, its display gone) ends its session."""
        await live.ended.wait()
        if self._live.get(sid, (None,))[0] is live and not self.closing:
            reason = f"the WebKit session's runner ended: {live.error or 'it exited'}"
            await self._end(sid, ("running",), "stopped", reason, "system")

    async def _close_live(self, sid: str) -> None:
        if follower := self._zone_followers.pop(sid, None):
            follower.cancel()
        held = self._live.pop(sid, None)
        if held is not None:
            await held[1].aclose()

    def live(self, sid: str) -> webkit.Live:
        """The running WebKit session's interactive runner (live view, agent input); 409 for any other session."""
        held = self._live.get(sid)
        if held is None or held[0].ended.is_set():
            raise Conflict("this session has no interactive WebKit runner", hint="start a WebKit session")
        return held[0]

    async def _webkit_throttle(
        self, sess: LabSession, env: dict[str, Any], docs: dict[str, DeviceSnapshotDoc], route: tls.Route | None
    ) -> dict[str, Any]:
        """The cgroup quota (rate: 1/rate of one CPU) at which the WebKit control set comes within tolerance of the
        target, by Chromium's iteration (calibrate): the target device's medians (relative), or this host's own
        medians times the profile's rate (manual: a whole-process quota slows by more than its nominal rate). A
        one-shot session: nothing is saved to the lab profile, whose calibration is a Chromium DevTools rate.
        Returns report.throttle_row's perf."""
        perf = PerformanceSettings.model_validate(sess.profile_doc["profile"]["performance_settings"])
        target = sess.benchmark_results["target"]
        versions = target["versions"] if perf.mode == "relative" else None  # manual: the same page every time
        seen: dict[float, dict[str, float]] = {}

        async def measure(rate: float) -> dict[str, float]:
            if rate not in seen:
                run = asyncio.ensure_future(asyncio.to_thread(
                    engines.webkit_control_set, env, docs, rate, versions,
                    font_dir=self.lab.fonts.dir, timeout_ms=int(PAGE_TIMEOUT * 1000 * rate), route=route,
                ))  # fmt: skip
                try:
                    seen[rate] = await asyncio.shield(run)
                except asyncio.CancelledError:
                    # a stop: the thread runs on; the caller keeps _measuring and the route until it ends
                    await asyncio.wait({run})
                    raise
            return seen[rate]

        goal = (
            target["medians"]
            if perf.mode == "relative"
            else {n: v * float(perf.cpu_rate or 1) for n, v in (await measure(1.0)).items()}
        )
        cal = await calibrate(
            measure,
            goal,
            tolerance=perf.tolerance,
            host=sess.profile_doc["host"]["key"],
            target_snapshot_id=target["snapshot_id"],
        )
        return {
            "mode": perf.mode,
            "rate": cal.rate,
            "tolerance": perf.tolerance,
            "base": seen[1.0],
            "measured": seen[cal.rate],
            "target": goal,
            "calibration": cal.model_dump(mode="json"),
        }

    @staticmethod
    def _throttle_row(sess: LabSession, parameter: str = THROTTLE) -> ExpectedRow | None:
        rows = sess.profile_doc["resolved"]["rows"]
        return next((ExpectedRow.model_validate(r) for r in rows if r["parameter"] == parameter), None)

    def _throttled(self, sess: LabSession, parameter: str = THROTTLE) -> bool:
        row = self._throttle_row(sess, parameter)
        return row is not None and row.plan == "APPLY"

    async def _fail(self, session_id: str, error: BaseException, actor: str) -> None:
        if isinstance(error, LdsError):
            reason = f"{error.code}: {error.message}"
        elif isinstance(error, asyncio.CancelledError):
            reason = "cancelled"
        else:
            reason = f"{type(error).__name__}: {error}"
        await self._end(session_id, ("starting",), "failed", reason, actor)  # not when a stop got there first

    async def _end(self, session_id: str, only_if: tuple[str, ...], status: str, reason: str, actor: str) -> None:
        """Ends the session (from `only_if`) with the reason and removes its browser profile."""
        row = await self._move(session_id, only_if, status=status, status_reason=reason, end_time=_now())
        if row is not None:
            await self._close_live(session_id)
            await self._cleanup(row, actor)
            await changed(
                self.c, "session", "fail" if status == "failed" else "stop", session_id, actor, {"reason": reason}
            )

    async def _cleanup(self, row: LabSession, actor: str) -> None:
        """Stop the browser profile and, unless the session keeps it, delete it."""
        pid = row.browser_profile_id
        if pid is None:
            return
        with contextlib.suppress(LdsError):
            await self.c.browsers.stop(pid, actor)
        if not row.keep_browser_profile:
            try:
                await self.c.profiles.delete(pid, actor)
            except NotFound:
                pass
            except LdsError as e:  # kept for the user to remove; the reason says why
                await self._save(row.id, status_reason=f"{row.status_reason or ''} (browser profile kept: {e.message})")
                return
            await self._save(row.id, browser_profile_id=None)

    async def _start_pending(self, row: LabSession) -> bool:
        """The session's start job is queued or running (it will start or fail the session itself)."""
        job_id = row.application_results.get("job_id")
        if not job_id:
            return False
        try:
            return (await self.c.jobs.get(job_id)).status in ("queued", "running")
        except NotFound:
            return False

    async def recover(self) -> None:
        """After a restart (runtimes outlive LDS; adopt_all has settled their profiles): a session whose browser
        profile is not running, or whose start job will not run, is stopped, with the network namespace a WebKit
        session's TLS proxy ran in (lds.devicelab.tls); an ended session's browser profile that is still there (its
        deletion failed) goes."""
        async with self.c.db.session() as s:
            leftover = and_(LabSession.browser_profile_id.is_not(None), LabSession.keep_browser_profile.is_(False))
            rows = (await s.scalars(select(LabSession).where(or_(LabSession.status.in_(ACTIVE), leftover)))).all()
        for row in rows:
            if row.status not in ACTIVE:
                await self._cleanup(row, "system")
                continue
            if row.status == "starting" and await self._start_pending(row):
                continue  # a start job queued before the restart runs now
            if row.status == "running" and await self._profile_status(row) == "RUNNING":
                continue
            reason = (
                "LDS restarted while the session was starting"
                if row.status == "starting"
                else "the WebKit session's runner ended with LDS"
                if webkit.wants_webkit(row.profile_doc.get("engine"))
                else "the browser profile was not running after an LDS restart"
            )
            await self._end(row.id, ACTIVE, "stopped", reason, "system")
            if (iso := self.c.extras.get("isolation")) is not None:  # a WebKit session's TLS namespace
                with contextlib.suppress(LdsError):  # none there: removed False; no helper: nothing left to remove
                    await iso.release(row.id)

    async def _profile_status(self, row: LabSession) -> str | None:
        if row.browser_profile_id is None:
            return None
        try:
            return str((await self.c.profiles.get(row.browser_profile_id)).status)
        except NotFound:
            return None

    def start_watching(self) -> None:
        self._watcher = asyncio.create_task(self._watch())

    async def close(self) -> None:
        self.closing = True
        for sid in list(self._live):  # its session ends at the next start (recover)
            await self._close_live(sid)
        if self._watcher is not None:
            self._watcher.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._watcher

    async def _watch(self) -> None:
        """A running session ends when its browser profile stops or crashes outside it (profiles API, a crash); a
        session whose start job is cancelled before it ran fails."""
        q = self.c.bus.subscribe()
        try:
            while True:
                ev = await q.get()
                try:
                    if ev["type"] == "profile.status" and ev.get("status") in ENDED:
                        async with self.c.db.session() as s:
                            ids = (
                                await s.scalars(
                                    select(LabSession.id).where(
                                        LabSession.browser_profile_id == ev["id"], LabSession.status == "running"
                                    )
                                )
                            ).all()
                        reason = f"the browser profile is {ev['status']}" + (
                            f": {ev['reason']}" if ev.get("reason") else ""
                        )
                        for sid in ids:
                            await self._end(sid, ("running",), "stopped", reason, "system")
                    elif ev["type"] == "job.cancel" and (await self.c.jobs.get(ev["id"])).status == "cancelled":
                        async with self.c.db.session() as s:
                            rows = (await s.scalars(select(LabSession).where(LabSession.status == "starting"))).all()
                        for row in rows:
                            if row.application_results.get("job_id") == ev["id"]:
                                await self._end(row.id, ("starting",), "failed", "the start was cancelled", "system")
                except Exception:  # one event must not end the watching
                    log.exception("device_lab_session_watch_failed", event=ev.get("type"))
        finally:
            self.c.bus.unsubscribe(q)

    # ---- running session -------------------------------------------------------------------------------------
    async def _running(self, session_id: str) -> LabSession:
        row = await self.get(session_id)
        if row.status == "running" and webkit.wants_webkit(row.profile_doc.get("engine")):
            raise Conflict("a WebKit session is verified at its start", hint="start a new session to verify again")
        if row.status != "running" or row.browser_profile_id is None:
            raise Conflict(f"the session is {row.status}", hint="start a session first")
        _page_built()
        return row

    async def stop(self, session_id: str, actor: str) -> LabSession:
        """Stops the browser profile and deletes it unless kept. A starting session's job is cancelled first (it
        leaves the browser profile to this stop)."""
        row = await self.get(session_id)
        if await self._move(session_id, ACTIVE, status="stopping") is None:
            return row  # stopped or failed already
        job_id = row.application_results.get("job_id")
        if row.status == "starting" and job_id:
            with contextlib.suppress(NotFound):
                await self.c.jobs.cancel(job_id)
                await self.c.jobs.wait(job_id, timeout=120)
        await self._close_live(session_id)
        await self._cleanup(await self.get(session_id), actor)
        row = await self._save(session_id, status="stopped", end_time=_now())
        await changed(self.c, "session", "stop", session_id, actor)
        return row

    async def verify(self, session_id: str, actor: str) -> LabSession:
        await self._running(session_id)
        if self._measuring.locked():
            raise Conflict("another session is being measured", hint="verify again when its job has finished")
        async with self._measuring:
            row = await self._verify(session_id)
        await changed(self.c, "session", "verify", session_id, actor, {"summary": row.validation_report["summary"]})
        return row

    async def request_calibration(self, session_id: str, body: CalibrateRequest, actor: str) -> str:
        """Only a session with relative throttling applied calibrates: any other would run at a rate its report
        does not measure."""
        row = await self._running(session_id)
        throttle = self._throttle_row(row)
        if row.profile_doc["profile"]["performance_settings"]["mode"] != "relative" or throttle is None:
            raise Conflict(
                "this session has no relative CPU throttling to calibrate",
                hint="set the lab profile's performance mode to relative and start a new session",
            )
        if throttle.plan != "APPLY":
            raise Conflict(f"CPU throttling is not applied in this session: {throttle.reason}")
        if body.save_to_profile:
            if row.profile_id is None:
                raise Conflict("the lab profile of this session was deleted", hint="calibrate without saving")
            if (await self.lab.profiles.get(row.profile_id)).performance_settings.get("mode") != "relative":
                raise Conflict(
                    "the lab profile's performance mode is not relative any more", hint="calibrate without saving"
                )
        target_id = body.target_snapshot_id or row.benchmark_results["target"]["snapshot_id"]
        docs, _ = await self.lab.registry.docs({target_id})
        if target_id not in docs:
            raise NotFound("snapshot", target_id)
        if not control_medians(docs[target_id].benchmarks):
            raise LdsError(
                "no_control_set",
                f"snapshot {target_id} has no correct control-set benchmark ({', '.join(CONTROL_SET)})",
                status=422,
                hint="run the benchmarks on the device",
            )
        params = {"session_id": session_id, "target_snapshot_id": target_id, "save_to_profile": body.save_to_profile}
        job = await self.c.jobs.submit("device_lab.calibrate", {**params, "actor": actor})
        return str(job.id)

    async def calibrate_job(self, ctx: JobContext) -> dict[str, Any]:
        """Job device_lab.calibrate: calibrate the running session live, then verify again at the new rate."""
        p = ctx.params
        await self._running(p["session_id"])
        async with self._measuring:
            await ctx.progress(0.1, "calibrating CPU throttling")
            cal = await self._calibrate(p["session_id"], p["target_snapshot_id"], p["save_to_profile"], p["actor"])
            await ctx.progress(0.8, "verifying at the calibrated rate")
            await self._verify(p["session_id"])
        return {"session_id": p["session_id"], "calibration": cal}

    # ---- measurement -----------------------------------------------------------------------------------------
    def _sock(self, row: LabSession) -> Any:
        return self.c.browsers.socket_path(row.browser_profile_id)

    async def _run(
        self, sock: Any, bench: builtins.list[str], fonts: bool, rate: float, echo: str = ""
    ) -> dict[str, Any]:
        """One capture-page run in verify mode. Runtime errors arrive as 502: their code says what failed. `echo`:
        the network echo the page reads (Settings → Diagnostics tls_echo_url), for the network rows."""
        params = {"bench": bench, "fonts": fonts, "timeout": PAGE_TIMEOUT, "echo": echo}
        res: dict[str, Any] = await control.call(sock, "devicelab.run", params, timeout=PAGE_TIMEOUT * rate + 30)
        return res

    @staticmethod
    async def _webgl_probe(sock: Any) -> dict[str, Any]:
        """WEBGL_PROBE in a new blank tab of the session, closed afterwards; {'error': ...} when it could not run."""
        try:
            target = (await control.call(sock, "open_url", {"url": "about:blank"}))["target_id"]
            try:
                res = await control.call(
                    sock, "evaluate", {"target_id": target, "expression": WEBGL_PROBE, "timeout": 60}, timeout=90
                )
            finally:
                with contextlib.suppress(LdsError):
                    await control.call(sock, "cdp", {"method": "Target.closeTarget", "params": {"targetId": target}})
                    # until its detach is seen, emulation.update would throttle the dead tab and fail
                    for _ in range(50):
                        if all(p["id"] != target for p in (await control.call(sock, "status"))["pages"]):
                            break
                        await asyncio.sleep(0.1)
        except LdsError as e:
            return {"error": f"{e.code}: {e.message}"}
        return res if isinstance(res, dict) else {"error": "the probe returned nothing"}

    @staticmethod
    def _doc(res: dict[str, Any]) -> DeviceSnapshotDoc:
        try:
            return DeviceSnapshotDoc.model_validate(res.get("doc"))
        except ValidationError as e:
            raise LdsError(
                "bad_capture", f"the capture page returned an invalid document: {e.errors()[0]['msg']}"
            ) from e

    async def _set_rate(self, sock: Any, rate: float) -> None:
        res = await control.call(sock, "emulation.update", {"cpu_throttling_rate": rate if rate > 1 else None})
        if res.get("error"):
            raise LdsError("throttling_failed", f"CPU throttling {rate:g} was not applied: {res['error']}")

    async def _live_rate(self, sock: Any) -> float:
        status = await control.call(sock, "status")
        return float(status["emulation"].get("cpu_throttling_rate") or 1.0)

    async def _measure(self, sock: Any, rate: float, versions: dict[str, int] | None) -> dict[str, float]:
        """Control-set medians at `rate` (set live first)."""
        await self._set_rate(sock, rate)
        doc = self._doc(await self._run(sock, list(CONTROL_SET), False, rate))
        medians = control_medians(doc.benchmarks, versions)
        if not medians:
            errors = "; ".join(f"{b.name}: {b.error or b.stability}" for b in doc.benchmarks) or "none ran"
            raise LdsError("benchmarks_failed", f"no control-set benchmark ran correctly at rate {rate:g} ({errors})")
        return medians

    async def _gpu_rate(self, sock: Any, rate: float | None = None) -> float:
        """The live rate of the GPU process's quota; with `rate`, set it first (the runtime moves a restarted GPU
        process in again)."""
        if rate is not None:
            await control.call(sock, "gpu_quota.update", {"rate": rate})
        quota = (await control.call(sock, "status")).get("gpu_quota") or {}
        if quota.get("error"):
            raise LdsError("throttling_failed", f"the GPU process's quota is not applied: {quota['error']}")
        return float(quota.get("rate") or 1.0)

    async def _measure_gpu(self, sock: Any, rate: float, versions: dict[str, int] | None) -> dict[str, float]:
        """GPU benchmark medians with the GPU process's quota at `rate` (set live first)."""
        await self._gpu_rate(sock, rate)
        doc = self._doc(await self._run(sock, list(GPU_SET), False, rate))
        medians = control_medians(doc.benchmarks, versions, GPU_SET)
        if not medians:
            errors = "; ".join(f"{b.name}: {b.error or b.stability}" for b in doc.benchmarks) or "none ran"
            raise LdsError("benchmarks_failed", f"no GPU benchmark ran correctly at rate {rate:g} ({errors})")
        return medians

    async def _calibrate_gpu(self, session_id: str) -> None:
        """The GPU quota's rate at which the GPU benchmarks come within tolerance of the target device's (calibrate),
        left live; one-shot, like the WebKit quota: nothing is saved to the lab profile."""
        row = await self.get(session_id)
        sock, target = self._sock(row), row.benchmark_results["target"]
        try:
            cal = await calibrate(
                lambda rate: self._measure_gpu(sock, rate, target["versions"]),
                target.get("gpu_medians") or {},
                tolerance=float(row.profile_doc["profile"]["performance_settings"]["tolerance"]),
                host=row.profile_doc["host"]["key"],
                target_snapshot_id=target["snapshot_id"],
            )
        except BaseException:
            with contextlib.suppress(LdsError):
                await self._gpu_rate(sock, 1.0)
            raise
        await self._gpu_rate(sock, cal.rate)
        await self._save(
            session_id, benchmark_results={**row.benchmark_results, "gpu_calibration": cal.model_dump(mode="json")}
        )

    async def _verify_gpu(self, row: LabSession, sock: Any) -> dict[str, Any] | None:
        """report.throttle_row's perf of the GPU quota: the GPU benchmarks at rate 1 and at the live rate."""
        if not self._throttled(row, GPU_THROTTLE):
            return None
        settings = row.profile_doc["profile"]["performance_settings"]
        target, live = row.benchmark_results["target"], await self._gpu_rate(sock)
        versions = target["versions"] if settings["mode"] == "relative" else None
        try:
            base = await self._measure_gpu(sock, 1.0, versions)
        finally:
            with contextlib.suppress(LdsError):
                await self._gpu_rate(sock, live)
        return {
            "mode": settings["mode"],
            "rate": live,
            "tolerance": settings["tolerance"],
            "base": base,
            "measured": await self._measure_gpu(sock, live, versions),
            "target": target.get("gpu_medians") or {},
            "calibration": row.benchmark_results.get("gpu_calibration"),
        }

    async def _calibrate(self, session_id: str, target_id: str, save: bool, actor: str) -> dict[str, Any]:
        row = await self.get(session_id)
        docs, _ = await self.lab.registry.docs({target_id})
        if target_id not in docs:
            raise NotFound("snapshot", target_id)
        target = _target(docs[target_id], target_id)
        sock = self._sock(row)
        before = await self._live_rate(sock)
        tolerance = float(row.profile_doc["profile"]["performance_settings"]["tolerance"])
        host = await self.lab.host_info((await self.c.profiles.get(row.browser_profile_id)).browser_build_id)
        try:
            cal = await calibrate(
                lambda rate: self._measure(sock, rate, target["versions"]),
                target["medians"],
                tolerance=tolerance,
                host=host.key,
                target_snapshot_id=target_id,
            )
        except BaseException:
            with contextlib.suppress(LdsError):
                await self._set_rate(sock, before)  # a failed calibration leaves the rate as it was
            raise
        await self._set_rate(sock, cal.rate)
        result = cal.model_dump(mode="json")
        await self._save(
            session_id, benchmark_results={**row.benchmark_results, "target": target, "calibration": result}
        )
        if save and row.profile_id is not None:
            prof = await self.lab.profiles.get(row.profile_id)
            perf = PerformanceSettings.model_validate(prof.performance_settings)
            effective = perf.target_snapshot_id or prof.source_snapshot_id
            perf = perf.model_copy(
                update={
                    "calibration": cal,
                    "cpu_rate": cal.rate,
                    "target_snapshot_id": perf.target_snapshot_id if target_id == effective else target_id,
                }
            )
            await self.lab.profiles.update(row.profile_id, LabProfileUpdate(performance_settings=perf), actor)
        await changed(
            self.c,
            "session",
            "calibrate",
            session_id,
            actor,
            {"rate": cal.rate, "status": cal.status, "error": cal.error, "saved_to_profile": save},
        )
        return result

    async def _verify(self, session_id: str) -> LabSession:
        """Observe the session with the capture page; with throttling, run the control set at rate 1 and at the
        live rate (restored afterwards). Stores the report and what the runtime applied."""
        row = await self.get(session_id)
        sock = self._sock(row)
        resolved = dict(row.profile_doc["resolved"])
        if follows_exit(row) and row.browser_profile_id:  # what its browser profile took at launch
            got = self.c.browsers.exit_applied.get(row.browser_profile_id)
            if got is None:  # launched before this LDS started: the stored check's (the check on start is not kept)
                bp = await self.c.profiles.get(row.browser_profile_id)
                place = await self.c.browsers.exit_place(bp.network_id)
                os_name = chrome_ranges.target_os(BrowserEnvironmentConfig.model_validate(resolved["env"]))
                got = exit_locale.exit_values(place, voices=resolved["env"].get("speech_voices"), os_name=os_name)
            resolved["env"] = {**resolved["env"], **{k: v for k, v in got.items() if k != "geolocation"}}
            shown, reduced = dict(got), resolved["env"].get("reduce_accept_language") and got.get("languages")
            if reduced:
                shown["languages"] = got["languages"][:1]  # ReduceAcceptLanguage: navigator.languages the first only
            resolved["rows"] = exit_rows(resolved["rows"], shown, "chromium", class_values(resolved["env"]))
            for r in resolved["rows"] if reduced else []:
                if r["parameter"] == "browser.languages":
                    r["reason"] += f"; {REDUCED_LANGUAGES}"
        env = BrowserEnvironmentConfig.model_validate(resolved["env"])
        rate = await self._live_rate(sock)
        gpu_rate = float(((await control.call(sock, "status")).get("gpu_quota") or {}).get("rate") or 1.0)
        # enumerate fonts the way the device did: a width probe sees per-profile aliases (Android "Arial" -> Roboto),
        # Local Font Access lists only real font files, so comparing unlike methods is meaningless
        want_lfa = resolved.get("fonts_method") == "local_font_access"
        echo = (await diag_settings.load(self.c)).tls_echo_url  # the session's TLS, HTTP/2, headers, QUIC Initial
        res = await self._run(sock, [], want_lfa, rate * gpu_rate, echo)  # the runtime scales its timeout by both
        doc = self._doc(res)
        webgl_on = row.profile_doc["profile"]["enabled_adapters"]["webgl"] and env.webgl != "disabled"
        probe = await self._webgl_probe(sock) if webgl_on else None
        perf = None
        if self._throttled(row):
            target = row.benchmark_results["target"]
            mode = row.profile_doc["profile"]["performance_settings"]["mode"]
            versions = target["versions"] if mode == "relative" else None  # manual: the same page both times
            try:
                base = await self._measure(sock, 1.0, versions)
                measured = await self._measure(sock, rate, versions)
            except BaseException:
                with contextlib.suppress(LdsError):
                    await self._set_rate(sock, rate)  # the session goes on at its rate
                raise
            await self._set_rate(sock, rate)
            perf = {
                "mode": mode,
                "rate": rate,
                "tolerance": row.profile_doc["profile"]["performance_settings"]["tolerance"],
                "base": base,
                "measured": measured,
                "target": target["medians"],
                "calibration": row.benchmark_results.get("calibration"),
            }
        build = row.runtime_version.get("build") or {}
        version = str(build.get("version", ""))
        rows = [ExpectedRow.model_validate(r) for r in resolved["rows"]]
        gpu_perf = await self._verify_gpu(row, sock)
        report = build_report(rows, doc, env, version, res.get("fontconfig"), perf, probe, gpu_perf)
        if row.browser_profile_id:  # which STUN tiers the session's relay used
            with contextlib.suppress(LdsError):
                stun_tiers(report, (await self.c.browsers.runtime_status(row.browser_profile_id)).get("udp_relay"))
        reports_host = env.webgl_identity is None or env.webgl_identity.mode == "host"
        # the build's WebGL here; a run without a WebGL context has nothing to record (no None limits in the baseline)
        webgl = doc.value("gpu", "webgl.available")
        if env.webgl_caps is None and env.webgl == "auto" and reports_host and build and webgl:
            # what ANGLE can lower to (patch 0020) and WebGL auto weighs against SwiftShader
            keys: tuple[str, ...] = ("webgl.extensions", "webgl2.extensions", "webgl.limits", "webgl2.limits",
                                     "webgl.precision", "webgl2.samples", "webgpu.available",
                                     "webgl.computed_precision", "webgl2.msaa_levels")  # fmt: skip
            if env.webgpu_caps is None:  # the adapter's own features and limits (what Dawn lowers)
                keys += ("webgpu.features", "webgpu.limits")
            seen = {k: doc.value("gpu", k) for k in keys}
            a = doc.value("gpu", "webgpu.adapter") if env.webgpu_caps is None else None
            if sizes := gpu.subgroup_sizes(a):
                seen["webgpu.subgroup_sizes"] = sizes
            self.lab.set_webgl_host(build["id"], seen, self.c.browsers.launch_context(env)[0])  # the launch's context
        control_set = {"rate": rate, "rate_1": perf["base"], "rate_r": perf["measured"]} if perf else None
        return await self._save(
            session_id,
            application_results={
                **row.application_results,
                "env": resolved["env"],
                "emulation": res.get("emulation"),
                "browser": res.get("browser"),
                "fontconfig": res.get("fontconfig"),
                "collector_errors": [e.model_dump() for e in doc.errors],
                "webgl_probe": probe,
            },
            benchmark_results={**row.benchmark_results, "control_set": control_set},
            validation_report={**report, "verified_at": _now().isoformat()},
        )
