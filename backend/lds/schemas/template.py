"""Device template documents (YAML/JSON, versioned)."""

from __future__ import annotations

from typing import Literal

from pydantic import Field, model_validator

from lds.schemas.environment import BrowserEnvironmentConfig, Strict

TemplateKind = Literal["desktop", "android_phone", "android_tablet", "ios_preset", "tablet", "custom"]
TemplateBackend = Literal["chromium_desktop", "chromium_mobile_emulation", "android_avd"]
TemplateOs = Literal["windows", "linux", "macos", "android", "ios", "any"]


class AndroidScreen(Strict):
    width: int = Field(ge=240, le=8192)
    height: int = Field(ge=240, le=8192)
    density: int = Field(ge=120, le=800)


class AndroidDeviceSpec(Strict):
    device: str = Field(default="pixel_7", pattern=r"^[A-Za-z0-9_.\-]{1,64}$")  # avdmanager --device id
    api_level: int = Field(default=34, ge=21, le=40)
    variant: str = Field(default="google_apis", pattern=r"^[a-z0-9_\-]{1,40}$")
    abi: Literal["x86_64", "x86", "arm64-v8a"] = "x86_64"
    ram_mb: int = Field(default=4096, ge=1024, le=65536)
    cores: int = Field(default=4, ge=1, le=32)
    screen: AndroidScreen | None = None
    sdcard_mb: int = Field(default=512, ge=0, le=65536)
    audio: bool = False  # host audio in/out for the emulator (microphone); off on headless servers

    @property
    def system_image(self) -> str:
        return f"system-images;android-{self.api_level};{self.variant};{self.abi}"


class DeviceTemplateDoc(Strict):
    schema_version: Literal[1] = 1
    id: str = Field(pattern=r"^[a-z0-9][a-z0-9_\-]{1,63}$")
    name: str = Field(min_length=1, max_length=128)
    kind: TemplateKind
    backend: TemplateBackend
    os: TemplateOs
    compatibility_preset: bool = False
    description: str = Field(default="", max_length=2000)
    environment: BrowserEnvironmentConfig | None = None
    android: AndroidDeviceSpec | None = None

    @model_validator(mode="after")
    def _no_seed(self) -> DeviceTemplateDoc:
        if self.environment is not None and self.environment.noise_seed is not None:
            raise ValueError("a template carries no noise seed: every profile draws its own")
        return self
