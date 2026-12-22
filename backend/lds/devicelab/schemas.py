"""Device Lab documents: device snapshots (what a capture page observed and measured), lab profiles (settings
applied on top of a snapshot), validation reports and session reports. Shared with capture/src/core/types.ts."""

from __future__ import annotations

import hashlib
import json
import math
from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, JsonValue, field_validator, model_validator

from lds.schemas.environment import Size, Strict
from lds.services.accuracy import Accuracy

SNAPSHOT_FORMAT = "lds.device-snapshot"
EXPORT_FORMAT = "lds.device-lab-export"
BUNDLE_FORMAT = "lds.device-lab-bundle"
SCHEMA_VERSION = 1
MAX_DOC_BYTES = 4 * 1024 * 1024

Category = Literal["platform", "cpu", "gpu", "display", "audio", "fonts", "browser", "capabilities", "render"]
CATEGORIES: tuple[str, ...] = (
    "platform",
    "cpu",
    "gpu",
    "display",
    "audio",
    "fonts",
    "browser",
    "capabilities",
    "render",
)
Availability = Literal["available", "unavailable", "unsupported", "denied", "error", "user_declared"]
Method = Literal["api", "measurement", "probe", "derived", "user"]
DeviceType = Literal["desktop", "laptop", "phone", "tablet", "other"]
PlatformName = Literal["windows", "macos", "linux", "android", "ios", "ipados", "chromeos", "other"]
BenchCategory = Literal["cpu", "gpu", "audio", "runtime"]
Stability = Literal["stable", "unstable", "failed", "skipped"]
Origin = Literal["capture", "lan", "import"]
Adapter = Literal["browser", "display", "webgl", "audio", "fonts", "performance"]
ADAPTERS: tuple[str, ...] = ("browser", "display", "webgl", "audio", "fonts", "performance")
Severity = Literal["error", "warning", "info"]
IssueArea = Literal["structure", "logic", "performance", "apply"]
ValidationStatus = Literal["VALID", "PARTIALLY_VALID", "INVALID", "UNSUPPORTED"]
Plan = Literal["APPLY", "UNSUPPORTED", "NOT_REQUESTED", "INFO"]
ReportResult = Literal[
    "APPLIED", "UNSUPPORTED", "MISMATCH", "WITHIN_TOLERANCE", "OUT_OF_TOLERANCE", "NOT_REQUESTED", "INFO"
]
SessionStatus = Literal["starting", "running", "stopping", "stopped", "failed"]

# Benchmarks that run on the page's main thread (patch 0070 slows it and the page's workers alike).
CONTROL_SET: tuple[str, ...] = ("cpu.int_arith", "cpu.float_arith", "cpu.matmul", "cpu.sort", "runtime.js_objects")
# What the GPU process's quota is calibrated on (gpu.frame_time follows the display's refresh, not the GPU's speed)
GPU_SET: tuple[str, ...] = ("gpu.webgl_fill", "gpu.webgl_geometry", "gpu.webgl_texture")
UNSTABLE_CV = 0.15  # coefficient of variation above which a benchmark is "unstable"
UNSTABLE_OUTLIER_SHARE = 0.25
# Tukey outliers only mark a benchmark unstable when the spread is real: timer-rounded, tight runs have outliers too.
UNSTABLE_OUTLIER_MIN_CV = 0.05
DEFAULT_TOLERANCE = 0.25  # AC-010: calibration error target


# ---- snapshot document ---------------------------------------------------------------------------------------------


def _standard_json(v: Any) -> Any:
    # JsonValue ignores allow_inf_nan when parsing JSON text and keeps lone surrogates: a stored value must always
    # serialise as standard JSON (exports, sha256), so both are refused at every entry point
    try:
        canonical_json(v)
    except ValueError:
        raise ValueError("not standard JSON: NaN, Infinity or a lone surrogate") from None
    return v


Json = Annotated[JsonValue, AfterValidator(_standard_json)]
JsonObject = Annotated[dict[str, JsonValue], AfterValidator(_standard_json)]


# {(category, an earlier collector's name): the name since}. A stored document keeps its own names (its sha256 covers
# them); every reader asks for the current one.
RENAMED = {("capabilities", "mixvisit_mime"): "media_type_answers"}  # collector 1.19.0


class Observation(Strict):
    category: Category
    name: str = Field(pattern=r"^[a-z0-9_]+(\.[a-z0-9_]+)*$", max_length=64)
    value: Json = None
    status: Availability
    source: str = Field(default="", max_length=200)  # the API / method it came from
    method: Method = "api"
    note: str = Field(default="", max_length=500)

    @property
    def current_name(self) -> str:
        return RENAMED.get((self.category, self.name), self.name)


class BenchStats(Strict):
    n: int = Field(ge=1)
    median: float
    min: float
    max: float
    p95: float
    mean: float
    variance: float
    stdev: float
    cv: float


class BenchmarkResult(Strict):
    name: str = Field(pattern=r"^(cpu|gpu|audio|runtime)\.[a-z0-9_]{1,48}$")
    version: int = Field(ge=1, le=1000)
    category: BenchCategory
    unit: Literal["ms"] = "ms"
    description: str = Field(default="", max_length=500)
    timing: Literal["wall", "gpu_timer", "frame"] = "wall"
    warmup: int = Field(default=0, ge=0, le=100)
    samples: list[float] = Field(default_factory=list, max_length=1000)
    stats: BenchStats | None = None
    outliers: list[int] = Field(default_factory=list, max_length=1000)
    stability: Stability
    correct: bool | None = None
    check: JsonObject = Field(default_factory=dict)
    error: str = Field(default="", max_length=1000)
    extra: JsonObject = Field(default_factory=dict)

    @field_validator("samples")
    @classmethod
    def _finite(cls, v: list[float]) -> list[float]:
        if any(not math.isfinite(x) or x < 0 for x in v):
            raise ValueError("samples must be finite, non-negative milliseconds")
        return v

    @model_validator(mode="after")
    def _consistent(self) -> BenchmarkResult:
        if self.name.split(".", 1)[0] != self.category:
            raise ValueError("benchmark name prefix must equal its category")
        return self


class MeasurementConditions(Strict):
    started_at: datetime
    finished_at: datetime | None = None
    visibility: str = Field(default="", max_length=32)
    focused: bool | None = None
    battery: JsonObject | None = None  # {level 0..1, charging}
    timer_resolution_ms: float | None = Field(default=None, ge=0)
    secure_context: bool | None = None
    cross_origin_isolated: bool | None = None
    hardware_concurrency: int | None = Field(default=None, ge=1, le=4096)
    user_note: str = Field(default="", max_length=1000)
    throttling_rate: float | None = Field(default=None, ge=1, le=100)  # set by LDS sessions only


class DeviceHint(Strict):
    """What the user says the device is. Shown as user-declared, never as measured."""

    name: str = Field(min_length=1, max_length=128)
    device_type: DeviceType = "other"
    platform: PlatformName = "other"
    description: str = Field(default="", max_length=4000)


class Consent(Strict):
    accepted_at: datetime
    categories: list[Category] = Field(default_factory=list)
    benchmarks: bool = False


class CollectorError(Strict):
    collector: str = Field(max_length=64)
    message: str = Field(max_length=1000)


class DeviceSnapshotDoc(Strict):
    format: Literal["lds.device-snapshot"] = "lds.device-snapshot"
    schema_version: Literal[1] = 1
    collector_version: str = Field(min_length=1, max_length=32)
    captured_at: datetime
    device: DeviceHint
    consent: Consent
    conditions: MeasurementConditions
    observations: list[Observation] = Field(default_factory=list, max_length=5000)
    benchmarks: list[BenchmarkResult] = Field(default_factory=list, max_length=100)
    errors: list[CollectorError] = Field(default_factory=list, max_length=200)

    @model_validator(mode="after")
    def _unique(self) -> DeviceSnapshotDoc:
        keys = [(o.category, o.current_name) for o in self.observations]
        if len(keys) != len(set(keys)):
            raise ValueError("observation (category, name) pairs must be unique")
        names = [b.name for b in self.benchmarks]
        if len(names) != len(set(names)):
            raise ValueError("benchmark names must be unique")
        return self

    def obs(self, category: str, name: str) -> Observation | None:
        return next((o for o in self.observations if o.category == category and o.current_name == name), None)

    def value(self, category: str, name: str) -> Any:
        """The value of an available (or user-declared) observation, else None."""
        o = self.obs(category, name)
        return o.value if o is not None and o.status in ("available", "user_declared") else None


def canonical_json(data: Any) -> bytes:
    """Raises ValueError for what standard JSON cannot carry (NaN, Infinity, a lone surrogate)."""
    return json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode()


def canonical_sha256(doc: DeviceSnapshotDoc) -> str:
    return hashlib.sha256(canonical_json(doc.model_dump(mode="json"))).hexdigest()


# ---- validation ----------------------------------------------------------------------------------------------------


class Issue(Strict):
    code: str = Field(max_length=64)
    severity: Severity
    area: IssueArea
    category: str | None = None
    parameter: str | None = None
    message: str
    hint: str = ""


class ValidationReport(Strict):
    status: ValidationStatus
    issues: list[Issue] = Field(default_factory=list)
    validator_version: str
    checked_at: datetime
    summary: dict[str, int] = Field(default_factory=dict)  # counts by severity


# ---- devices and snapshots (API) -----------------------------------------------------------------------------------


class DeviceCreate(Strict):
    name: str = Field(min_length=1, max_length=128)
    device_type: DeviceType = "other"
    platform: PlatformName = "other"
    description: str = Field(default="", max_length=4000)


class DeviceUpdate(Strict):
    name: str | None = Field(default=None, min_length=1, max_length=128)
    device_type: DeviceType | None = None
    platform: PlatformName | None = None
    description: str | None = Field(default=None, max_length=4000)
    archived: bool | None = None


class DeviceOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    name: str
    device_type: str
    platform: str
    description: str
    archived_at: datetime | None
    created_at: datetime
    updated_at: datetime
    snapshot_count: int = 0
    last_captured_at: datetime | None = None
    last_validation_status: str | None = None
    profile_ids: list[str] = Field(default_factory=list)


class SnapshotCreate(Strict):
    """Save a snapshot: to an existing device, or create the device from `device` (default: the doc's hint)."""

    device_id: str | None = None
    device: DeviceCreate | None = None
    doc: DeviceSnapshotDoc | None = None
    inbox_id: str | None = None  # a LAN-capture submission instead of `doc`
    note: str = Field(default="", max_length=4000)

    @model_validator(mode="after")
    def _one_source(self) -> SnapshotCreate:
        if (self.doc is None) == (self.inbox_id is None):
            raise ValueError("give exactly one of doc or inbox_id")
        if self.device_id is not None and self.device is not None:
            raise ValueError("give device_id or device, not both")
        return self


class SnapshotOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    device_id: str
    schema_version: int
    captured_at: datetime
    collector_version: str
    origin: str
    sha256: str
    validation_status: str
    validation: dict[str, Any]
    note: str
    created_at: datetime
    data: dict[str, Any] | None = None  # omitted in lists
    os_family: str | None = None  # validator.os_name: the platform a profile of it has (lists: the editor's choices)


# ---- lab profiles --------------------------------------------------------------------------------------------------


class AdapterSet(Strict):
    browser: bool = True
    display: bool = True
    webgl: bool = True
    audio: bool = True
    fonts: bool = True
    performance: bool = False


class BrowserSettings(Strict):
    languages: list[str] | None = Field(default=None, min_length=1, max_length=16)
    # Chrome's UI language (its Intl locale), and the system's of a Mac or Windows identity: their voices' names and
    # default, the device names, Chrome's generic fonts. None: the capture's (a session following its exit: the exit's)
    locale: str | None = Field(default=None, pattern=r"^[A-Za-z]{2,3}(-[A-Za-z0-9]{2,8})*$")
    # An explicit zone; without one a session takes its exit's zone at start, as a phone takes its zone from its
    # network: the captured zone is location state, not a device trait
    timezone: str | None = None
    apply_identity: bool = True  # UA / Client Hints / navigator.platform from a Chrome snapshot
    # the session's exit decides the time zone, geolocation, languages and locale, not the capture
    follow_exit: bool = True


# Where a dimension's values come from. "device": the snapshot its category comes from, the source
# snapshot or sources[category] (another saved device of the profile's own platform: Resolved.platform); "custom": the
# values given (an empty one: the device's; "device" applies given values too, as profiles saved before stored them);
# "host": this host's own, offered only where the host runs the profile's platform (resolve.host_choices).
DimensionSource = Literal["device", "custom", "host"]
# The CPU class: canvas raster code paths, WebAudio's DSP class, libm and the default NaN. "device":
# the class of the snapshot the cpu category comes from; "host": no class switch, this host's own; or one class
# (arm64-apple: Apple Silicon, arm64's raster with the Mac's audio), which must fit the platform (CPU_CLASS_OS).
CpuClass = Literal["device", "host", "arm64", "arm64-apple", "x64-ml3", "x64-ml4"]
CPU_CLASS_OS: dict[str, frozenset[str]] = {
    "android": frozenset({"arm64"}),
    "ios": frozenset({"arm64", "arm64-apple"}),
    "macos": frozenset({"arm64-apple", "x64-ml3", "x64-ml4"}),
    "windows": frozenset({"arm64", "x64-ml3", "x64-ml4"}),
    "linux": frozenset({"arm64", "x64-ml3", "x64-ml4"}),
    "chromeos": frozenset({"arm64", "x64-ml3", "x64-ml4"}),
}
# Each output surface: "noise" this profile's static noise, "config" the device class's
# deterministic output, "host" this host's own (no class switch). None: as `noise` says (profile: noise, else config).
SurfaceMode = Literal["noise", "config", "host"]
SURFACES: tuple[str, ...] = ("canvas", "webgl", "audio")


class DisplaySettings(Strict):
    source: DimensionSource = "device"
    screen: Size | None = None
    viewport: Size | None = None
    device_scale_factor: float | None = Field(default=None, ge=0.5, le=5)


class WebGLSettings(Strict):
    backend: Literal["auto", "gpu", "swiftshader", "disabled"] = "auto"
    webgl2: bool | None = None  # None: as captured
    extensions: Literal["snapshot", "host"] = "snapshot"  # restrict to the captured list, or leave the host's
    limits: Literal["snapshot", "host"] = "snapshot"
    # GPU identity (patch 0006): the host's strings, masked (the generalised bucket of the host's GPU, as for
    # browser profiles), or the snapshot's unmasked strings and WebGPU adapter info (reported values only: rendering
    # stays on the host GPU). auto: device, on this host's GPU and on SwiftShader alike
    # (masked when the snapshot has no strings), so a page reads neither the host GPU's strings nor SwiftShader's
    identity: Literal["auto", "host", "masked", "device"] = "auto"


class AudioSettings(Strict):
    source: DimensionSource = "device"  # the output format
    sample_rate: int | None = Field(default=None, ge=8000, le=192000)
    channels: int | None = Field(default=None, ge=1, le=8)
    # The microphone, where the device had one: "file" LDS's virtual microphone under the device's
    # names playing the base profile's source (silence without one); "live" the same fed while the session runs
    # (WebKit 0063's ring, a WAV source too; Chromium's virtual microphone plays any source so); "none" no LDS
    # microphone (Chromium: the base profile's own media settings; WebKit: the device's microphones unlisted).
    input: Literal["file", "live", "none"] = "file"


class FontSettings(Strict):
    # The font set: "device" the captured families (or sources["fonts"]'s), "preset" the platform's default
    # installation (lds.services.font_presets; Android: its release's fonts.xml), "host" this host's system fonts
    source: Literal["device", "preset", "host"] = "device"
    families: list[str] | None = Field(default=None, min_length=1, max_length=2000)  # custom: over any source
    # Text rendering: "portable" LDS's stack (FreeType with the platform's parameters, the same on every host);
    # "system" this host's native one (CoreText, DirectWrite, the host's fontconfig: environment.font_render)
    rendering: Literal["portable", "system"] = "portable"


class CpuSettings(Strict):
    cpu_class: CpuClass = "device"


class SurfaceSettings(Strict):
    canvas: SurfaceMode | None = None  # 2D canvas exports and CPU raster
    webgl: SurfaceMode | None = None  # WebGL readback (SwiftShader's render class)
    audio: SurfaceMode | None = None  # offline audio


class ConfigurationSettings(Strict):
    browser: BrowserSettings = Field(default_factory=BrowserSettings)
    display: DisplaySettings = Field(default_factory=DisplaySettings)
    webgl: WebGLSettings = Field(default_factory=WebGLSettings)
    audio: AudioSettings = Field(default_factory=AudioSettings)
    fonts: FontSettings = Field(default_factory=FontSettings)
    cpu: CpuSettings = Field(default_factory=CpuSettings)
    surfaces: SurfaceSettings = Field(default_factory=SurfaceSettings)
    # Composite profile: take a category from another snapshot (validated; never shown as one physical device). The
    # editor's "take from saved device X" per dimension: display, gpu (GPU strings), cpu (CPU class), fonts, audio;
    # only devices of the profile's own platform (resolve: foreign_platform, a 422 at the API).
    sources: dict[Category, str] = Field(default_factory=dict)
    # Canvas/WebGL export and offline-audio noise (patch 0007): "profile" uses noise_seed, which LDS draws when the
    # lab profile is created and keeps, so every session of the profile has the same noise. `surfaces` sets it per
    # surface; a surface left None follows this.
    noise: Literal["device", "profile"] = "device"
    noise_seed: str | None = Field(default=None, pattern=r"^[0-9a-f]{32}$")
    # Opt-in: with noise "profile", getImageData gets the exports' noise too (patch 0059; WebKit 0048).
    noise_readback: bool = False
    # Opt-in: with noise on audio, the inputs a page reads in a realtime AudioContext (AnalyserNode,
    # ScriptProcessor, AudioWorklet) get it too (noise_surfaces audio_realtime: Chromium 0086, WebKit 0077); else exact.
    noise_realtime: bool = False


class Calibration(Strict):
    host: str = ""  # which LDS host/build it was measured on
    target_snapshot_id: str
    rate: float
    error: float  # median relative error of the control set at `rate`
    tolerance: float
    status: Literal["within_tolerance", "out_of_tolerance", "unsupported"]
    iterations: list[JsonObject] = Field(default_factory=list)
    measured_at: datetime


class PerformanceSettings(Strict):
    mode: Literal["off", "manual", "relative"] = "off"
    cpu_rate: float | None = Field(default=None, ge=1, le=20)  # manual
    target_snapshot_id: str | None = None  # relative; default: the source snapshot
    categories: list[BenchCategory] = Field(default_factory=lambda: list[BenchCategory](["cpu", "runtime"]))
    tolerance: float = Field(default=DEFAULT_TOLERANCE, gt=0, le=1)
    calibration: Calibration | None = None

    @model_validator(mode="after")
    def _manual(self) -> PerformanceSettings:
        if self.mode == "manual" and self.cpu_rate is None:
            raise ValueError("manual throttling needs cpu_rate")
        return self


class LabProfileCreate(Strict):
    name: str = Field(min_length=1, max_length=128)
    description: str = Field(default="", max_length=4000)
    source_snapshot_id: str
    enabled_adapters: AdapterSet = Field(default_factory=AdapterSet)
    configuration_settings: ConfigurationSettings = Field(default_factory=ConfigurationSettings)
    performance_settings: PerformanceSettings = Field(default_factory=PerformanceSettings)


class LabProfileUpdate(Strict):
    name: str | None = Field(default=None, min_length=1, max_length=128)
    description: str | None = Field(default=None, max_length=4000)
    source_snapshot_id: str | None = None
    enabled_adapters: AdapterSet | None = None
    configuration_settings: ConfigurationSettings | None = None
    performance_settings: PerformanceSettings | None = None
    archived: bool | None = None


class LabProfileOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    name: str
    description: str
    source_snapshot_id: str
    profile_version: int
    enabled_adapters: dict[str, Any]
    configuration_settings: dict[str, Any]
    performance_settings: dict[str, Any]
    validation_status: str
    validation: dict[str, Any]
    archived_at: datetime | None
    created_at: datetime
    updated_at: datetime
    composite: bool = False
    device_id: str | None = None


# ---- resolution and session reports --------------------------------------------------------------------------------


class ExpectedRow(Strict):
    adapter: Adapter
    parameter: str
    source: JsonValue = None  # the snapshot's value
    requested: JsonValue = None  # what LDS asks the runtime to apply (None: nothing)
    mechanism: str = ""  # NATIVE / NATIVE (LDS patch) / EMULATED / UNSUPPORTED
    accuracy: Accuracy | None = None  # bit_exact / class / plausible, with a working mechanism only
    plan: Plan
    reason: str = ""
    alternative: str = ""


class ReportRow(Strict):
    adapter: Adapter
    parameter: str
    source: JsonValue = None
    requested: JsonValue = None
    observed: JsonValue = None
    mechanism: str = ""
    accuracy: Accuracy | None = None
    result: ReportResult
    reason: str = ""
    alternative: str = ""


class SessionCreate(Strict):
    profile_id: str
    base_profile_id: str | None = None  # network, camera, media, permissions, start URLs (never user data)
    keep_browser_profile: bool = False
    start_url: str | None = Field(default=None, max_length=2048)


class CalibrateRequest(Strict):
    target_snapshot_id: str | None = None
    save_to_profile: bool = False


class SessionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    profile_id: str | None
    profile_version: int
    profile_doc: dict[str, Any]
    browser_profile_id: str | None
    base_profile_id: str | None
    keep_browser_profile: bool
    status: str
    status_reason: str | None
    runtime_version: dict[str, Any]
    start_time: datetime | None
    end_time: datetime | None
    application_results: dict[str, Any]
    benchmark_results: dict[str, Any]
    validation_report: dict[str, Any]
    created_at: datetime


# ---- portability ---------------------------------------------------------------------------------------------------


class ExportSnapshotItem(Strict):
    id: str
    device_id: str
    origin: Origin
    captured_at: datetime
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    note: str = Field(default="", max_length=4000)
    benchmarks_only: bool = False
    doc: DeviceSnapshotDoc


class ExportDeviceItem(Strict):
    id: str
    name: str = Field(min_length=1, max_length=128)
    device_type: DeviceType
    platform: PlatformName
    description: str = Field(default="", max_length=4000)


class ExportProfileItem(Strict):
    id: str
    name: str = Field(min_length=1, max_length=128)
    description: str = Field(default="", max_length=4000)
    source_snapshot_id: str
    profile_version: int = Field(ge=1)
    enabled_adapters: AdapterSet
    configuration_settings: ConfigurationSettings
    performance_settings: PerformanceSettings


class ExportDoc(Strict):
    format: Literal["lds.device-lab-export"] = "lds.device-lab-export"
    schema_version: Literal[1] = 1
    kind: Literal["device", "snapshot", "benchmarks", "profile", "bundle"]
    exported_at: datetime
    lds_version: str
    devices: list[ExportDeviceItem] = Field(default_factory=list, max_length=1000)
    snapshots: list[ExportSnapshotItem] = Field(default_factory=list, max_length=5000)
    profiles: list[ExportProfileItem] = Field(default_factory=list, max_length=5000)


class BundleRequest(Strict):
    device_ids: list[str] = Field(default_factory=list, max_length=1000)
    snapshot_ids: list[str] = Field(default_factory=list, max_length=5000)
    profile_ids: list[str] = Field(default_factory=list, max_length=5000)


class LanCaptureStart(Strict):
    bind: str = Field(max_length=64)
    ttl_minutes: int = Field(default=15, ge=1, le=60)
    max_submissions: int = Field(default=5, ge=1, le=20)
