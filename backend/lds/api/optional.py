"""Routers of subsystems that may be absent on a platform (they answer 503 when unavailable)."""

from __future__ import annotations

from fastapi import APIRouter


def routers() -> list[APIRouter]:
    from lds.api import cameras, data, devicelab, devicelab_sessions, devices, media

    return [cameras.router, devices.router, data.router, media.router, devicelab.router, devicelab_sessions.router]
