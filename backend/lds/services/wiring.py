"""Attach optional subsystems and register job handlers."""

from __future__ import annotations

import sys
from functools import partial
from typing import Any


async def attach_optional_subsystems(c: Any) -> None:
    from lds.diagnostics.service import DiagnosticsManager
    from lds.services.bulk import bulk_handler
    from lds.services.cookies import CookieManager
    from lds.services.packages import PackageManager
    from lds.services.snapshots import SnapshotManager

    c.extras["diagnostics"] = DiagnosticsManager(c)
    c.extras["snapshots"] = SnapshotManager(c)
    c.extras["packages"] = PackageManager(c)
    c.extras["cookies"] = CookieManager(c)
    from lds.services.runtime_imports import RuntimeImporter

    c.extras["runtime_imports"] = RuntimeImporter(c)
    c.jobs.register("profiles.bulk", partial(bulk_handler, c))
    from lds.media.cameras.manager import CameraVirtualizationManager

    helper = None
    if sys.platform.startswith("linux"):
        from lds.platform.linux.helper_client import HelperClient
        from lds.platform.linux.isolation import NetnsIsolation

        helper = HelperClient(c.settings.helper_socket)
        iso = NetnsIsolation(helper, c.networks)
        c.extras["isolation"] = iso
        c.browsers.isolation = iso
    from lds.runtime.android.manager import AndroidRuntimeManager

    c.extras["android"] = AndroidRuntimeManager(c)
    cams = CameraVirtualizationManager(c, helper)
    c.extras["cameras"] = cams
    from lds.media.library import MediaLibrary

    c.extras["media"] = MediaLibrary(c.settings.data_dir)
    c.browsers.camera_flags = cams
    from lds.devicelab import DeviceLab

    lab = DeviceLab(c)
    c.extras["device_lab"] = lab
    c.browsers.font_library = lab.fonts
    c.jobs.register("device_lab.session", lab.sessions.run_job)
    c.jobs.register("device_lab.calibrate", lab.sessions.calibrate_job)
    from lds.devicelab import open_fonts

    c.jobs.register("device_lab.open_fonts", partial(open_fonts.run_job, lab))
    from lds.devicelab import fonts as lab_fonts

    c.jobs.register("device_lab.system_fonts", partial(lab_fonts.run_system_job, lab))
    c.jobs.register("device_lab.import_fonts", partial(lab_fonts.run_import_job, lab))
