"""SQLAlchemy ORM models. JSON columns hold Pydantic-validated documents (see lds.schemas)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import JSON, Boolean, DateTime, Float, ForeignKey, Integer, String, Text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from sqlalchemy.types import TypeDecorator


def new_id() -> str:
    return str(uuid.uuid4())


def utcnow() -> datetime:
    return datetime.now(UTC)


class UTCDateTime(TypeDecorator[datetime]):
    """SQLite drops tzinfo; store UTC and hand back aware datetimes."""

    impl = DateTime
    cache_ok = True

    def process_bind_param(self, value: datetime | None, dialect: Any) -> datetime | None:
        if value is not None and value.tzinfo is not None:
            value = value.astimezone(UTC).replace(tzinfo=None)
        return value

    def process_result_value(self, value: datetime | None, dialect: Any) -> datetime | None:
        return value.replace(tzinfo=UTC) if value is not None else None


class Base(DeclarativeBase):
    type_annotation_map = {dict[str, Any]: JSON, list[Any]: JSON, datetime: UTCDateTime}  # noqa: RUF012


class Timestamps:
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(default=utcnow, onupdate=utcnow)


class User(Base):
    __tablename__ = "users"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    username: Mapped[str] = mapped_column(String(64), unique=True)
    password_hash: Mapped[str] = mapped_column(String(256))
    role: Mapped[str] = mapped_column(String(8), default="owner", server_default="owner")
    created_at: Mapped[datetime] = mapped_column(default=utcnow)


class AuthSession(Base):
    __tablename__ = "auth_sessions"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)  # sha256 of the cookie value
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    csrf_token: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    expires_at: Mapped[datetime]
    last_seen_at: Mapped[datetime] = mapped_column(default=utcnow)


class ApiToken(Base):
    __tablename__ = "api_tokens"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    name: Mapped[str] = mapped_column(String(128))
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    prefix: Mapped[str] = mapped_column(String(16))
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    last_used_at: Mapped[datetime | None]
    # full, or automation: only the routes of lds.api.scopes
    scope: Mapped[str] = mapped_column(String(16), default="full", server_default="full")


class DeviceTemplate(Base, Timestamps):
    __tablename__ = "device_templates"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    schema_version: Mapped[int] = mapped_column(default=1)
    name: Mapped[str] = mapped_column(String(128))
    kind: Mapped[str] = mapped_column(String(32))
    backend: Mapped[str] = mapped_column(String(48))
    os: Mapped[str] = mapped_column(String(16))
    builtin: Mapped[bool] = mapped_column(Boolean, default=False)
    data: Mapped[dict[str, Any]] = mapped_column(default=dict)
    validation_state: Mapped[str] = mapped_column(String(16), default="valid")
    compatibility: Mapped[dict[str, Any]] = mapped_column(default=dict)


class BrowserBuild(Base):
    __tablename__ = "browser_builds"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    name: Mapped[str] = mapped_column(String(128))
    path: Mapped[str] = mapped_column(Text, unique=True)
    version: Mapped[str] = mapped_column(String(32))
    major: Mapped[int] = mapped_column(Integer)
    source: Mapped[str] = mapped_column(String(16))  # system | lds | playwright | imported | configured
    sha256: Mapped[str | None] = mapped_column(String(64))
    lds_patch: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    available: Mapped[bool] = mapped_column(Boolean, default=True)
    added_at: Mapped[datetime] = mapped_column(default=utcnow)


class Secret(Base, Timestamps):
    __tablename__ = "secrets"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    name: Mapped[str] = mapped_column(String(128))
    kind: Mapped[str] = mapped_column(String(32))
    backend: Mapped[str] = mapped_column(String(16))  # keyring | file
    ciphertext: Mapped[bytes | None]


class NetworkConfig(Base, Timestamps):
    __tablename__ = "networks"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    schema_version: Mapped[int] = mapped_column(default=1)
    name: Mapped[str] = mapped_column(String(128))
    kind: Mapped[str] = mapped_column(String(16))
    config: Mapped[dict[str, Any]] = mapped_column(default=dict)
    secret_refs: Mapped[dict[str, Any]] = mapped_column(default=dict)
    notes: Mapped[str] = mapped_column(Text, default="")
    validation_state: Mapped[str] = mapped_column(String(16), default="valid")
    compatibility: Mapped[dict[str, Any]] = mapped_column(default=dict)
    last_test: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    last_test_at: Mapped[datetime | None]


class NetworkCheck(Base):
    """One network check report (history): a network's, or this machine's direct exit when network_id is None."""

    __tablename__ = "network_checks"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    network_id: Mapped[str | None] = mapped_column(ForeignKey("networks.id", ondelete="CASCADE"), index=True)
    trigger: Mapped[str] = mapped_column(String(16))  # manual, save, start, recheck
    status: Mapped[str] = mapped_column(String(16))
    report: Mapped[dict[str, Any]] = mapped_column(default=dict)
    created_at: Mapped[datetime] = mapped_column(default=utcnow, index=True)


class Camera(Base, Timestamps):
    __tablename__ = "cameras"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    schema_version: Mapped[int] = mapped_column(default=1)
    name: Mapped[str] = mapped_column(String(128))
    os_label: Mapped[str] = mapped_column(String(128))
    backend: Mapped[str] = mapped_column(String(32))
    source: Mapped[dict[str, Any]] = mapped_column(default=dict)
    settings: Mapped[dict[str, Any]] = mapped_column(default=dict)
    status: Mapped[str] = mapped_column(String(16), default="stopped")
    device_path: Mapped[str | None] = mapped_column(String(64))
    pid: Mapped[int | None]
    last_check: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    validation_state: Mapped[str] = mapped_column(String(16), default="valid")
    compatibility: Mapped[dict[str, Any]] = mapped_column(default=dict)


class AndroidInstance(Base, Timestamps):
    __tablename__ = "android_instances"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    schema_version: Mapped[int] = mapped_column(default=1)
    name: Mapped[str] = mapped_column(String(128))
    avd_name: Mapped[str] = mapped_column(String(64), unique=True)
    system_image: Mapped[str] = mapped_column(String(160))
    config: Mapped[dict[str, Any]] = mapped_column(default=dict)
    status: Mapped[str] = mapped_column(String(16), default="created")
    status_reason: Mapped[str | None] = mapped_column(Text)
    console_port: Mapped[int | None]
    pid: Mapped[int | None]
    pid_create_time: Mapped[float | None] = mapped_column(Float)
    camera_id: Mapped[str | None] = mapped_column(ForeignKey("cameras.id", ondelete="SET NULL"))
    network_id: Mapped[str | None] = mapped_column(ForeignKey("networks.id", ondelete="SET NULL"))
    last_started_at: Mapped[datetime | None]
    validation_state: Mapped[str] = mapped_column(String(16), default="valid")
    compatibility: Mapped[dict[str, Any]] = mapped_column(default=dict)


class Profile(Base, Timestamps):
    __tablename__ = "profiles"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    schema_version: Mapped[int] = mapped_column(default=1)
    name: Mapped[str] = mapped_column(String(128), index=True)
    group_name: Mapped[str] = mapped_column(String(64), default="default", index=True)
    tags: Mapped[list[Any]] = mapped_column(default=list)
    description: Mapped[str] = mapped_column(Text, default="")
    notes: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(16), default="CREATED", index=True)
    status_reason: Mapped[str | None] = mapped_column(Text)
    runtime: Mapped[str] = mapped_column(String(24), default="chromium")
    isolation: Mapped[str] = mapped_column(String(8), default="process")
    isolation_effective: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    template_id: Mapped[str | None] = mapped_column(ForeignKey("device_templates.id", ondelete="SET NULL"))
    browser_build_id: Mapped[str | None] = mapped_column(ForeignKey("browser_builds.id", ondelete="SET NULL"))
    network_id: Mapped[str | None] = mapped_column(ForeignKey("networks.id", ondelete="SET NULL"))
    camera_id: Mapped[str | None] = mapped_column(ForeignKey("cameras.id", ondelete="SET NULL"))
    android_instance_id: Mapped[str | None] = mapped_column(ForeignKey("android_instances.id", ondelete="SET NULL"))
    environment: Mapped[dict[str, Any]] = mapped_column(default=dict)
    permissions: Mapped[dict[str, Any]] = mapped_column(default=dict)
    media: Mapped[dict[str, Any]] = mapped_column(default=dict)
    automation: Mapped[dict[str, Any]] = mapped_column(default=dict)
    storage: Mapped[dict[str, Any]] = mapped_column(default=dict)
    resource_limits: Mapped[dict[str, Any]] = mapped_column(default=dict)
    start_urls: Mapped[list[Any]] = mapped_column(default=list)
    priority: Mapped[int] = mapped_column(default=0)
    # profile password: the public key that seals its data and the private key wrapped with the password (crypto)
    data_key: Mapped[dict[str, Any] | None] = mapped_column(JSON(none_as_null=True))
    validation_state: Mapped[str] = mapped_column(String(16), default="unknown")
    validation: Mapped[dict[str, Any]] = mapped_column(default=dict)
    compatibility: Mapped[dict[str, Any]] = mapped_column(default=dict)
    archived_at: Mapped[datetime | None]
    last_started_at: Mapped[datetime | None]
    last_stopped_at: Mapped[datetime | None]


class ProfileSnapshot(Base):
    __tablename__ = "profile_snapshots"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    profile_id: Mapped[str] = mapped_column(ForeignKey("profiles.id", ondelete="CASCADE"), index=True)
    schema_version: Mapped[int] = mapped_column(default=1)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    path: Mapped[str] = mapped_column(Text)
    size_bytes: Mapped[int] = mapped_column(Integer)
    sha256: Mapped[str] = mapped_column(String(64))
    file_count: Mapped[int] = mapped_column(Integer)
    note: Mapped[str] = mapped_column(Text, default="")


class RuntimeInstance(Base):
    __tablename__ = "runtime_instances"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    profile_id: Mapped[str] = mapped_column(ForeignKey("profiles.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(16), default="browser")
    host_pid: Mapped[int | None]
    host_create_time: Mapped[float | None] = mapped_column(Float)
    browser_pid: Mapped[int | None]
    socket_path: Mapped[str | None] = mapped_column(Text)
    netns: Mapped[str | None] = mapped_column(String(32))
    started_at: Mapped[datetime] = mapped_column(default=utcnow)
    ended_at: Mapped[datetime | None]
    exit_reason: Mapped[str | None] = mapped_column(Text)
    info: Mapped[dict[str, Any]] = mapped_column(default=dict)


class Job(Base):
    __tablename__ = "jobs"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    kind: Mapped[str] = mapped_column(String(48), index=True)
    status: Mapped[str] = mapped_column(String(16), default="queued", index=True)
    progress: Mapped[float] = mapped_column(Float, default=0.0)
    message: Mapped[str] = mapped_column(Text, default="")
    params: Mapped[dict[str, Any]] = mapped_column(default=dict)
    result: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    error: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    correlation_id: Mapped[str | None] = mapped_column(String(64), index=True)
    priority: Mapped[int] = mapped_column(default=0)
    retry_on_restart: Mapped[bool] = mapped_column(Boolean, default=False)
    cancel_requested: Mapped[bool] = mapped_column(Boolean, default=False)
    not_before: Mapped[datetime | None]
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    started_at: Mapped[datetime | None]
    finished_at: Mapped[datetime | None]


class AuditEvent(Base):
    __tablename__ = "audit_events"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    ts: Mapped[datetime] = mapped_column(default=utcnow, index=True)
    actor: Mapped[str] = mapped_column(String(64))
    action: Mapped[str] = mapped_column(String(64), index=True)
    target_type: Mapped[str | None] = mapped_column(String(32))
    target_id: Mapped[str | None] = mapped_column(String(64))
    outcome: Mapped[str] = mapped_column(String(16), default="ok")
    correlation_id: Mapped[str | None] = mapped_column(String(64))
    details: Mapped[dict[str, Any]] = mapped_column(default=dict)


class DiagnosticReport(Base):
    __tablename__ = "diagnostic_reports"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    kind: Mapped[str] = mapped_column(String(32), index=True)
    target_type: Mapped[str | None] = mapped_column(String(32))
    target_id: Mapped[str | None] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(16))
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    data: Mapped[dict[str, Any]] = mapped_column(default=dict)


class Setting(Base):
    __tablename__ = "settings"
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[dict[str, Any]] = mapped_column(default=dict)


class LabDevice(Base, Timestamps):
    __tablename__ = "lab_devices"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    name: Mapped[str] = mapped_column(String(128))
    device_type: Mapped[str] = mapped_column(String(16), default="other")
    platform: Mapped[str] = mapped_column(String(16), default="other")
    description: Mapped[str] = mapped_column(Text, default="")
    archived_at: Mapped[datetime | None]


class LabSnapshot(Base):
    """Immutable: `data` and `sha256` are never updated; only `note` and the validation result change."""

    __tablename__ = "lab_snapshots"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    device_id: Mapped[str] = mapped_column(ForeignKey("lab_devices.id", ondelete="CASCADE"), index=True)
    schema_version: Mapped[int] = mapped_column(default=1)
    captured_at: Mapped[datetime]
    collector_version: Mapped[str] = mapped_column(String(32))
    origin: Mapped[str] = mapped_column(String(16))  # capture | lan | import
    sha256: Mapped[str] = mapped_column(String(64))
    data: Mapped[dict[str, Any]] = mapped_column(default=dict)
    validation_status: Mapped[str] = mapped_column(String(24), default="")
    validation: Mapped[dict[str, Any]] = mapped_column(default=dict)
    note: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(default=utcnow)


class LabProfile(Base, Timestamps):
    __tablename__ = "lab_profiles"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    name: Mapped[str] = mapped_column(String(128))
    description: Mapped[str] = mapped_column(Text, default="")
    source_snapshot_id: Mapped[str] = mapped_column(ForeignKey("lab_snapshots.id", ondelete="CASCADE"), index=True)
    profile_version: Mapped[int] = mapped_column(default=1)
    configuration_settings: Mapped[dict[str, Any]] = mapped_column(default=dict)
    performance_settings: Mapped[dict[str, Any]] = mapped_column(default=dict)
    enabled_adapters: Mapped[dict[str, Any]] = mapped_column(default=dict)
    validation_status: Mapped[str] = mapped_column(String(24), default="")
    validation: Mapped[dict[str, Any]] = mapped_column(default=dict)
    archived_at: Mapped[datetime | None]


class LabSession(Base):
    __tablename__ = "lab_sessions"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    profile_id: Mapped[str | None] = mapped_column(ForeignKey("lab_profiles.id", ondelete="SET NULL"), index=True)
    profile_version: Mapped[int] = mapped_column(default=1)
    profile_doc: Mapped[dict[str, Any]] = mapped_column(default=dict)
    browser_profile_id: Mapped[str | None] = mapped_column(ForeignKey("profiles.id", ondelete="SET NULL"))
    base_profile_id: Mapped[str | None] = mapped_column(String(36))
    keep_browser_profile: Mapped[bool] = mapped_column(Boolean, default=False)
    status: Mapped[str] = mapped_column(String(16), default="starting")
    status_reason: Mapped[str | None] = mapped_column(Text)
    runtime_version: Mapped[dict[str, Any]] = mapped_column(default=dict)
    start_time: Mapped[datetime | None]
    end_time: Mapped[datetime | None]
    application_results: Mapped[dict[str, Any]] = mapped_column(default=dict)
    benchmark_results: Mapped[dict[str, Any]] = mapped_column(default=dict)
    validation_report: Mapped[dict[str, Any]] = mapped_column(default=dict)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)


class AutomationFlow(Base, Timestamps):
    """A flow of the automation builder (lds.schemas.automation.FlowBody): steps are validated FlowStep documents."""

    __tablename__ = "automation_flows"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    name: Mapped[str] = mapped_column(String(128))
    description: Mapped[str] = mapped_column(Text, default="")
    steps: Mapped[list[Any]] = mapped_column(default=list)
