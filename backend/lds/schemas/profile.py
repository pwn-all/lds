"""Profile API/config documents."""

from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, computed_field, field_validator, model_validator

from lds.schemas.environment import BrowserEnvironmentConfig, Strict

Runtime = Literal["chromium", "chromium_mobile", "android_avd"]
Isolation = Literal["process", "os", "vm"]
PermissionSetting = Literal["granted", "denied", "prompt"]

# Permissions API names (PermissionDescriptor.name); the runtime writes them as Chromium content settings.
PERMISSION_NAMES = frozenset(
    {
        "geolocation",
        "notifications",
        "camera",
        "microphone",
        "clipboard-read",
        "clipboard-write",
        "midi",
        "background-sync",
        "persistent-storage",
        "screen-wake-lock",
        "accelerometer",
        "gyroscope",
        "magnetometer",
        "idle-detection",
        "local-fonts",
        "window-management",
        "storage-access",
        "payment-handler",
    }
)

PROFILE_STATES = (
    "CREATED",
    "VALIDATING",
    "QUEUED",
    "STARTING",
    "RUNNING",
    "STOPPING",
    "STOPPED",
    "ERROR",
    "CRASHED",
    "IMPORT_FAILED",
)


# Live audio inputs ffmpeg reads: HTTP(S) (Icecast/Shoutcast, MP3/AAC/OGG, HLS), RTSP, RTMP(S), SRT, UDP/RTP.
AUDIO_STREAM_URL = re.compile(r"(https?|rtsps?|rtmps?|srt|udp|rtp)://[^\s'\"]+")
# Device names pages see (PulseAudio description): no quotes, they go into a property list.
DEVICE_LABEL = re.compile(r"^[\w .,()\-]{1,63}$")


class AudioSource(Strict):
    """What the virtual microphone plays."""

    kind: Literal["tone", "file", "stream", "silence"] = "tone"
    path: str | None = None  # file: absolute path of an audio file (WAV, MP3, OGG, FLAC, M4A...)
    url: str | None = None  # stream
    loop: bool = True  # file: start over at the end (else silence)
    frequency: int = Field(default=440, ge=20, le=20000)  # tone, Hz

    @model_validator(mode="after")
    def _fields(self) -> AudioSource:
        if self.kind == "file" and not (self.path and Path(self.path).is_absolute()):  # this host's absolute path
            raise ValueError("an audio file source needs an absolute path")
        if self.kind == "stream" and not (self.url and AUDIO_STREAM_URL.fullmatch(self.url)):
            raise ValueError("an audio stream needs url=http(s)://, rtsp://, rtmp(s)://, srt://, udp:// or rtp://")
        return self


class MediaConfig(Strict):
    """Microphone: the host's devices; Chromium's fake capture device playing a WAV file; or a virtual
    microphone (a PulseAudio server of the profile with a named microphone and speakers)."""

    microphone: Literal["none", "fake_file", "virtual"] = "none"
    microphone_file: str | None = None  # fake_file: absolute path of a WAV file (looped by Chromium)
    microphone_source: AudioSource | None = None  # virtual
    microphone_label: str = "Microphone"  # virtual: the input device name pages see
    speakers_label: str = "Speakers"  # virtual: the output device name pages see
    # virtual on a build with patch 0066: further microphones by name, playing the same source (a phone's Chrome lists
    # "Speakerphone" and "Headset earpiece"); PulseAudio's microphone is one device
    microphone_extra_labels: list[str] = Field(default_factory=list, max_length=7)
    # The device's groupId classes by device name (a capture's, or the device class's): the microphones and speakers of
    # one class share a groupId (patch 0066 "group"), as a laptop's Realtek codec does; a name not in it, its own
    device_groups: dict[str, int] = Field(default_factory=dict, max_length=16)
    # The microphones' latency range in seconds (a capture's MediaTrackCapabilities.latency, [min, max]): patch 0085
    # gives the engine's microphone that buffer range; None: 10 ms only (Chromium's file microphone)
    microphone_latency: tuple[float, float] | None = None
    sample_rate: Literal[44100, 48000] = 48000  # what real microphones deliver
    channels: Literal[1, 2] = 1  # the microphones' channels (MediaTrackCapabilities.channelCount.max)
    # The platform's echo canceller (patch 0098): echoCancellation "all" among the microphones' capabilities, as a
    # Mac's and an Android phone's Chrome list it; None: the identity's OS's (emulation.ECHO_CANCELLER_SYSTEMS)
    echo_canceller: bool | None = None
    # Where Chrome's "default" entry stands among the microphones the page lists (0: first, Chrome's own order). A
    # Chrome whose user picked a microphone ranks it first (pref media.audio_input.user_preference_ranking): a
    # MacBook's capture lists its microphone, then "Default - <it>". Mac and Windows identities (named default entry).
    microphone_default_index: int = Field(default=0, ge=0, le=8)

    @model_validator(mode="after")
    def _file(self) -> MediaConfig:
        if self.microphone == "fake_file" and not (self.microphone_file and Path(self.microphone_file).is_absolute()):
            raise ValueError("microphone=fake_file needs an absolute microphone_file (WAV)")
        if self.microphone == "virtual" and self.microphone_source is None:
            raise ValueError("microphone=virtual needs a microphone_source")
        if self.microphone_latency and not 0 < self.microphone_latency[0] <= self.microphone_latency[1] <= 0.5:
            raise ValueError("microphone_latency: [min, max] seconds, 0 < min <= max <= 0.5")
        for label in (self.microphone_label, self.speakers_label, *self.microphone_extra_labels):
            if not DEVICE_LABEL.fullmatch(label):
                raise ValueError(f"device name {label!r}: 1-63 letters, digits, spaces and . , ( ) - _")
        return self


class AutomationConfig(Strict):
    # An automation channel: the authenticated LDS relay /api/v1/profiles/{id}/cdp over the runtime's DevTools pipe
    # (no debugging port); pages then see navigator.webdriver true.
    cdp_enabled: bool = False
    # Automation stealth (only with cdp_enabled; on by default for new profiles, the person can turn
    # it off): pages see navigator.webdriver false and no trace the client leaves through the V8 inspector (patch 0063,
    # --lds-automation-stealth); shown in the editor, the audit log (profile.start) and the diagnostics report. A build
    # without the feature does not start it.
    stealth: bool = True
    # The agent tools' natural input (lds.runtime.input): the profile's motor profile, drawn from its noise seed for its
    # device class, typing and pointing this many times faster (None: 1); the next start takes it.
    input_speed: float | None = Field(default=None, ge=0.5, le=2)


class StorageConfig(Strict):
    password_store: Literal["basic", "os_keyring"] = "basic"  # noqa: S105 - a mode name
    # Chromium pref profile.cookie_controls_mode, written at every start. The default is Chromium's own ("allow");
    # ProfileManager.create sets "block" on new browser profiles.
    third_party_cookies: Literal["allow", "block"] = "allow"
    # Each start from an empty user-data dir that is deleted at stop; environment, noise seed and network stay.
    ephemeral: bool = False


class ResourceLimits(Strict):
    # the logical CPUs the browser runs on (affinity, lds.platform.cpu_affinity; a fraction counts as a whole one, at
    # least 3): Web Workers find the cores the page is told about. Linux and Windows; None: as many as the profile's
    # hardwareConcurrency where that is below the host's count, else every CPU of the host
    cpu_cores: float | None = Field(default=None, gt=0, le=256)
    ram_mb: int | None = Field(default=None, ge=128, le=1048576)


def _check_urls(v: list[str]) -> list[str]:
    for url in v:
        parts = urlsplit(url)
        if url != "about:blank" and (parts.scheme not in {"http", "https"} or not parts.netloc):
            raise ValueError(f"start URL must be http(s) or about:blank: {url!r}")
    return v


def _check_tags(v: list[str]) -> list[str]:
    if len(v) > 32 or any(not t or len(t) > 32 for t in v):
        raise ValueError("up to 32 tags of 1..32 characters")
    return v


def _check_permissions(v: dict[str, str]) -> dict[str, str]:
    unknown = set(v) - PERMISSION_NAMES
    if unknown:
        raise ValueError(f"unknown permissions: {sorted(unknown)}")
    return v


class ProfileBase(Strict):
    name: str = Field(min_length=1, max_length=128)
    group_name: str = Field(default="default", min_length=1, max_length=64)
    tags: list[str] = Field(default_factory=list)
    description: str = Field(default="", max_length=4000)
    notes: str = Field(default="", max_length=20000)
    runtime: Runtime = "chromium"
    isolation: Isolation = "process"
    template_id: str | None = None
    browser_build_id: str | None = None
    network_id: str | None = None
    camera_id: str | None = None
    android_instance_id: str | None = None
    environment: BrowserEnvironmentConfig | None = None
    permissions: dict[str, PermissionSetting] = Field(default_factory=dict)
    media: MediaConfig = Field(default_factory=MediaConfig)
    automation: AutomationConfig = Field(default_factory=AutomationConfig)
    storage: StorageConfig = Field(default_factory=StorageConfig)
    resource_limits: ResourceLimits = Field(default_factory=ResourceLimits)
    start_urls: list[str] = Field(default_factory=list, max_length=20)
    priority: int = Field(default=0, ge=-100, le=100)

    _urls = field_validator("start_urls")(_check_urls)
    _tags = field_validator("tags")(_check_tags)
    _perms = field_validator("permissions")(_check_permissions)


class ProfileCreate(ProfileBase):
    pass


class ProfileUpdate(Strict):
    name: str | None = Field(default=None, min_length=1, max_length=128)
    group_name: str | None = Field(default=None, min_length=1, max_length=64)
    tags: list[str] | None = None
    description: str | None = Field(default=None, max_length=4000)
    notes: str | None = Field(default=None, max_length=20000)
    runtime: Runtime | None = None
    isolation: Isolation | None = None
    template_id: str | None = None
    browser_build_id: str | None = None
    network_id: str | None = None
    camera_id: str | None = None
    android_instance_id: str | None = None
    environment: BrowserEnvironmentConfig | None = None
    permissions: dict[str, PermissionSetting] | None = None
    media: MediaConfig | None = None
    automation: AutomationConfig | None = None
    storage: StorageConfig | None = None
    resource_limits: ResourceLimits | None = None
    start_urls: list[str] | None = Field(default=None, max_length=20)
    priority: int | None = Field(default=None, ge=-100, le=100)

    @field_validator("start_urls")
    @classmethod
    def _u(cls, v: list[str] | None) -> list[str] | None:
        return None if v is None else _check_urls(v)

    @field_validator("tags")
    @classmethod
    def _t(cls, v: list[str] | None) -> list[str] | None:
        return None if v is None else _check_tags(v)

    @field_validator("permissions")
    @classmethod
    def _p(cls, v: dict[str, str] | None) -> dict[str, str] | None:
        return None if v is None else _check_permissions(v)


class ProfileOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    schema_version: int
    name: str
    group_name: str
    tags: list[str]
    description: str
    notes: str
    status: str
    status_reason: str | None
    runtime: str
    isolation: str
    isolation_effective: dict[str, Any] | None
    template_id: str | None
    browser_build_id: str | None
    network_id: str | None
    camera_id: str | None
    android_instance_id: str | None
    environment: dict[str, Any]
    permissions: dict[str, Any]
    media: dict[str, Any]
    automation: dict[str, Any]
    storage: dict[str, Any]
    resource_limits: dict[str, Any]
    start_urls: list[str]
    priority: int
    validation_state: str
    validation: dict[str, Any]
    compatibility: dict[str, Any]
    archived_at: datetime | None
    created_at: datetime
    updated_at: datetime
    last_started_at: datetime | None
    last_stopped_at: datetime | None
    data_key: dict[str, Any] | None = Field(default=None, exclude=True)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def data_encrypted(self) -> bool:
        """The profile has a password: its browser data is encrypted while it is closed."""
        return self.data_key is not None


class StartRequest(Strict):
    password: str | None = Field(default=None, max_length=1024)  # a profile whose data is encrypted


class PasswordChange(Strict):
    """Set (no password yet: `new_password`), change (`password` and `new_password`) or remove (`password` only)."""

    password: str | None = Field(default=None, max_length=1024)
    new_password: str | None = Field(default=None, min_length=8, max_length=1024)


class CloneRequest(Strict):
    name: str | None = Field(default=None, max_length=128)
    count: int = Field(default=1, ge=1, le=500)
    include_user_data: bool = False
    include_network: bool = True  # network *reference*; secrets are never duplicated


class BulkAction(Strict):
    ids: list[str] = Field(min_length=1, max_length=1000)
    action: Literal["start", "stop", "delete", "archive", "unarchive", "move_group", "set_network", "export"]
    group_name: str | None = None
    network_id: str | None = None
    not_before: datetime | None = None  # scheduled start
    delete_backups: bool = False  # delete: also the profiles' snapshot archives and exported packages
