"""AndroidRuntimeManager: AVD lifecycle through the Android SDK, emulator console and adb."""

from __future__ import annotations

import asyncio
import builtins
import contextlib
import os
import shutil
import signal
import sys
import tempfile
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import psutil
from sqlalchemy import select, update

from lds.core.errors import Conflict, LdsError, NotFound
from lds.core.logging import get_logger
from lds.core.paths import ensure_private_dir
from lds.models.orm import AndroidInstance, Profile
from lds.platform.process import still_running
from lds.runtime.android import console as con
from lds.runtime.android.adb import Adb
from lds.runtime.android.sdk import Sdk, emulator_info, find_sdk, run_tool
from lds.schemas.template import AndroidDeviceSpec
from lds.services.capabilities import cap

log = get_logger(__name__)
FIRST_PORT, LAST_PORT = 5554, 5682  # emulator console ports are even; adb uses port + 1
BOOT_TIMEOUT = 600.0  # s, from the emulator's start to Android booted and user 0 unlocked
SOFTWARE_BOOT_TIMEOUT = 2400.0


class AndroidRuntimeManager:
    def __init__(self, c: Any) -> None:
        self.c = c
        self.home = ensure_private_dir(c.settings.data_dir / "android")
        self.avd_home = ensure_private_dir(self.home / "avd")
        self.sdk: Sdk | None = find_sdk(c.settings.android_sdk_root)
        self._procs: dict[str, asyncio.subprocess.Process] = {}
        self._watchers: dict[str, asyncio.Task[None]] = {}
        self._boots: dict[str, asyncio.Task[LdsError | None]] = {}
        self._start_lock = asyncio.Lock()
        self._recording: set[str] = set()

    # ---- environment ----------------------------------------------------------------------
    def env(self) -> dict[str, str]:
        env = {
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "HOME": str(self.home),
            "ANDROID_AVD_HOME": str(self.avd_home),
            "ANDROID_EMULATOR_HOME": str(self.home),
            "ANDROID_USER_HOME": str(self.home),
        }
        if self.sdk:
            env["ANDROID_SDK_ROOT"] = env["ANDROID_HOME"] = str(self.sdk.root)
        for k in ("JAVA_HOME", "DISPLAY", "XAUTHORITY", "XDG_RUNTIME_DIR"):
            if k in os.environ:
                env[k] = os.environ[k]
        return env

    def require_sdk(self, *tools: str) -> Sdk:
        if self.sdk is None:
            raise LdsError(
                "android_sdk_missing",
                "Android SDK not found",
                status=503,
                hint="install the Android SDK (platform-tools, emulator, cmdline-tools) and set "
                "android_sdk_root / ANDROID_SDK_ROOT",
            )
        for t in tools:
            path = getattr(self.sdk, t)
            if path.is_file() and not os.access(path, os.X_OK):
                raise LdsError(
                    "android_tool_not_executable",
                    f"{path} is not executable by this user",
                    status=503,
                    hint=f"chmod -R a+rX {self.sdk.root} and make its executables a+x",
                )
            if not self.sdk.has(t):
                raise LdsError(
                    "android_tool_missing",
                    f"{t} is not installed in {self.sdk.root}",
                    status=503,
                    hint=f"sdkmanager --install {'emulator' if t == 'emulator' else 'cmdline-tools;latest'}",
                )
        return self.sdk

    @staticmethod
    def accel_problem(image_abi: str) -> str | None:
        """Return the reason hardware acceleration is unavailable for a Linux x86 image."""
        if sys.platform.startswith("linux") and image_abi.startswith("x86"):
            if not Path("/dev/kvm").exists():
                return "/dev/kvm is missing"
            if not os.access("/dev/kvm", os.R_OK | os.W_OK):
                return "no access to /dev/kvm (add the user to the kvm group)"
        return None

    def acceleration(self) -> tuple[str, str | None]:
        problem = self.accel_problem("x86_64")
        if problem is None:
            return "hardware", None
        return ("software" if self.c.settings.android_software_fallback else "unavailable"), problem

    # ---- CRUD -----------------------------------------------------------------------------
    async def create(
        self,
        name: str,
        spec: AndroidDeviceSpec,
        actor: str,
        *,
        camera_id: str | None = None,
        network_id: str | None = None,
    ) -> AndroidInstance:
        sdk = self.require_sdk("avdmanager")
        images = {i["package"] for i in sdk.system_images()}
        if spec.system_image not in images:
            raise LdsError(
                "system_image_missing",
                f"{spec.system_image} is not installed",
                status=422,
                hint=f'sdkmanager --install "{spec.system_image}" or import an image (POST /devices/images)',
            )
        inst = AndroidInstance(
            name=name,
            avd_name="",
            system_image=spec.system_image,
            config=spec.model_dump(mode="json"),
            camera_id=camera_id,
            network_id=network_id,
        )
        async with self.c.db.session() as s:
            s.add(inst)
            await s.flush()
            inst.avd_name = f"lds-{inst.id[:8]}"
            await s.commit()
        try:
            await self._avdmanager_create(sdk, inst, spec)
        except LdsError:
            async with self.c.db.session() as s:
                row = await s.get(AndroidInstance, inst.id)
                if row is not None:
                    await s.delete(row)
                    await s.commit()
            raise
        await self.c.audit.record(
            "device.create",
            actor=actor,
            target_type="device",
            target_id=inst.id,
            details={"name": name, "image": spec.system_image},
        )
        self.c.bus.publish("device.created", id=inst.id)
        return await self.get(inst.id)

    async def _avdmanager_create(self, sdk: Sdk, inst: AndroidInstance, spec: AndroidDeviceSpec) -> None:
        path = self.avd_home / f"{inst.avd_name}.avd"
        code, out, err = await run_tool(
            sdk.avdmanager,
            "create",
            "avd",
            "-n",
            inst.avd_name,
            "-k",
            spec.system_image,
            "-d",
            spec.device,
            "-p",
            str(path),
            "--force",
            timeout=180,
            env=self.env(),
            input_=b"no\n",
        )
        if code != 0:
            raise LdsError("avd_create_failed", (err or out).decode(errors="replace").strip()[-500:])
        self.write_config(path / "config.ini", spec, inst.camera_id is not None)

    @staticmethod
    def write_config(path: Path, spec: AndroidDeviceSpec, webcam: bool) -> None:
        cfg: dict[str, str] = {}
        if path.exists():
            for line in path.read_text(encoding="utf-8").splitlines():
                k, sep, v = line.partition("=")
                if sep:
                    cfg[k.strip()] = v.strip()
        cfg.update(
            {
                "hw.ramSize": str(spec.ram_mb),
                "hw.cpu.ncore": str(spec.cores),
                "hw.keyboard": "yes",
                "hw.gpu.enabled": "yes",
                "hw.gpu.mode": "swiftshader_indirect",
                "showDeviceFrame": "no",
                "hw.camera.front": "emulated",
                "hw.camera.back": "webcam0" if webcam else "emulated",
                "hw.sensors.orientation": "yes",
                "hw.accelerometer": "yes",
                "hw.gyroscope": "yes",
                "hw.gps": "yes",
                "hw.battery": "yes",
            }
        )
        if spec.screen:
            cfg.update(
                {
                    "hw.lcd.width": str(spec.screen.width),
                    "hw.lcd.height": str(spec.screen.height),
                    "hw.lcd.density": str(spec.screen.density),
                }
            )
        if spec.sdcard_mb:
            cfg["sdcard.size"] = f"{spec.sdcard_mb}M"
        path.write_text("".join(f"{k}={v}\n" for k, v in sorted(cfg.items())), encoding="utf-8")

    async def get(self, device_id: str) -> AndroidInstance:
        async with self.c.db.session() as s:
            inst: AndroidInstance | None = await s.get(AndroidInstance, device_id)
        if inst is None:
            raise NotFound("device", device_id)
        return inst

    async def list(self) -> builtins.list[AndroidInstance]:
        async with self.c.db.session() as s:
            return list((await s.scalars(select(AndroidInstance).order_by(AndroidInstance.name))).all())

    async def delete(self, device_id: str, actor: str) -> None:
        async with self._start_lock:  # a start must not spawn the emulator on an AVD that is being removed
            inst = await self.get(device_id)
            if inst.status in {"starting", "running", "stopping"}:
                raise Conflict("stop the device before deleting it")
            async with self.c.db.session() as s:
                users = (await s.scalars(select(Profile.name).where(Profile.android_instance_id == device_id))).all()
            if users:
                raise Conflict(f"device is used by profiles: {', '.join(users[:5])}")
            if self.sdk and self.sdk.has("avdmanager"):
                await run_tool(self.sdk.avdmanager, "delete", "avd", "-n", inst.avd_name, timeout=60, env=self.env())
            shutil.rmtree(self.avd_home / f"{inst.avd_name}.avd", ignore_errors=True)
            (self.avd_home / f"{inst.avd_name}.ini").unlink(missing_ok=True)
            async with self.c.db.session() as s:
                row = await s.get(AndroidInstance, device_id)
                if row is not None:
                    await s.delete(row)
                    await s.commit()
        await self.c.audit.record("device.delete", actor=actor, target_type="device", target_id=device_id)
        self.c.bus.publish("device.deleted", id=device_id)

    async def _set(self, device_id: str, **fields: Any) -> None:
        async with self.c.db.session() as s:
            row = await s.get(AndroidInstance, device_id)
            if row is not None:
                for k, v in fields.items():
                    setattr(row, k, v)
                await s.commit()
        if "status" in fields:
            self.c.bus.publish(
                "device.status", id=device_id, status=fields["status"], reason=fields.get("status_reason")
            )

    async def _set_if(self, device_id: str, expected: str, **fields: Any) -> bool:
        """Compare-and-set in one UPDATE, so a concurrent stop is never overwritten."""
        async with self.c.db.session() as s:
            res = await s.execute(
                update(AndroidInstance)
                .where(AndroidInstance.id == device_id, AndroidInstance.status == expected)
                .values(**fields)
            )
            await s.commit()
        changed = bool(res.rowcount)  # type: ignore[attr-defined]
        if changed and "status" in fields:
            self.c.bus.publish(
                "device.status", id=device_id, status=fields["status"], reason=fields.get("status_reason")
            )
        return changed

    # ---- lifecycle --------------------------------------------------------------------------
    async def _free_port(self) -> int:
        used = {i.console_port for i in await self.list() if i.status in {"starting", "running"}}
        for port in range(FIRST_PORT, LAST_PORT + 1, 2):
            if port in used:
                continue
            busy = False
            for p in (port, port + 1):
                with contextlib.suppress(OSError):
                    _r, w = await asyncio.wait_for(asyncio.open_connection("127.0.0.1", p), 0.3)
                    w.close()
                    busy = True
            if not busy:
                return port
        raise LdsError("no_port", "no free emulator port in 5554-5682")

    async def emulator_argv(self, inst: AndroidInstance, port: int) -> builtins.list[str]:
        sdk = self.require_sdk("emulator")
        argv = [
            str(sdk.emulator),
            "-avd",
            inst.avd_name,
            "-port",
            str(port),
            "-no-window",
            "-no-boot-anim",
            "-gpu",
            "swiftshader_indirect",
            # no usage metrics or crash reports to Google; the metrics warning is to become a blocking prompt
            "-no-metrics",
            "-crash-report-mode",
            "disabled",
        ]
        argv += ["-allow-host-audio"] if (inst.config or {}).get("audio") else ["-no-audio"]
        if inst.camera_id:
            argv += ["-camera-back", await self.webcam_for(inst.camera_id)]
        if inst.network_id:
            net = await self.c.networks.get(inst.network_id)
            if net.kind not in {"http", "direct"}:
                raise LdsError(
                    "android_network_unsupported",
                    f"Android devices support direct and HTTP proxy networks; {net.kind} is not "
                    "implemented for the emulator",
                    status=422,
                )
            if net.kind == "http":
                # shortcut: a proxy password is visible in /proc/<pid>/cmdline to local users. The emulator ignores
                # http_proxy in its environment for guest traffic (checked with emulator 37.2.13: the guest went
                # direct), so the fix is a local credential-free gateway in front of the proxy
                spec = await self.c.networks.resolved_spec(inst.network_id)
                auth = f"{spec['username']}:{spec['password']}@" if spec.get("username") else ""
                argv += ["-http-proxy", f"http://{auth}{spec['host']}:{spec['port']}"]
        cfg = inst.config or {}
        if cfg.get("net_speed"):
            argv += ["-netspeed", str(cfg["net_speed"])]
        if cfg.get("net_delay"):
            argv += ["-netdelay", str(cfg["net_delay"])]
        return argv

    async def webcam_for(self, camera_id: str) -> str:
        """Android Camera Bridge: map a running v4l2loopback camera to the emulator's webcamN name."""
        cams = self.c.extras.get("cameras")
        cam = await cams.get(camera_id) if cams else None
        if cam is None or cam.backend not in {"v4l2loopback", "host_device"}:
            raise LdsError(
                "camera_bridge_unsupported",
                "the emulator can use V4L2 cameras only (v4l2loopback or a "
                "host camera); file-backed Chromium fake cameras cannot be bridged",
                status=422,
                hint="bind a v4l2loopback camera, or use the emulator's 'emulated'/'virtualscene' camera",
            )
        if cam.backend == "v4l2loopback" and cam.status not in {"running", "paused"}:
            cam = await cams.start(camera_id)  # type: ignore[union-attr]
        from lds.runtime.android.sdk import webcam_list

        for w in await webcam_list(self.require_sdk("emulator"), self.env()):
            if w["device"] == cam.device_path:
                return str(w["name"])
        raise LdsError(
            "camera_bridge_unavailable",
            f"the emulator does not list {cam.device_path} as a webcam",
            hint="check `emulator -webcam-list`; the device must deliver frames before the emulator starts",
        )

    async def start(self, device_id: str, actor: str = "system", *, wait: bool = True) -> AndroidInstance:
        async with self._start_lock:  # check-then-set: two starts must not spawn two emulators or share a port
            inst = await self.get(device_id)
            if inst.status == "stopping":
                raise Conflict("the device is stopping", hint="start it again once it has stopped")
            if inst.status in {"starting", "running"}:
                boot = self._boots.get(device_id)  # wait=True on a booting device waits for that boot
            else:
                boot = await self._spawn(inst, actor)
        if wait and boot and (err := await asyncio.shield(boot)):  # a caller that goes away must not cancel the boot
            raise err
        return await self.get(device_id)

    async def _spawn(self, inst: AndroidInstance, actor: str) -> asyncio.Task[LdsError | None]:
        device_id = inst.id
        busy = [i for i in await self.list() if i.status in {"starting", "running", "stopping"}]
        if len(busy) >= self.c.settings.max_parallel_android:
            raise Conflict(
                f"{len(busy)} Android device(s) already running, the limit is {self.c.settings.max_parallel_android}",
                hint="stop a device or raise max_parallel_android (config.toml or LDS_MAX_PARALLEL_ANDROID)",
            )
        problem = self.accel_problem(inst.system_image.rsplit(";", 1)[-1])
        software_cpu = bool(problem and self.c.settings.android_software_fallback)
        if problem and not software_cpu:
            await self._set(device_id, status="error", status_reason=problem)
            raise LdsError(
                "android_accel_unavailable",
                problem,
                status=503,
                hint="enable KVM or set LDS_ANDROID_SOFTWARE_FALLBACK=1 for slow software emulation",
            )
        port = await self._free_port()
        argv = await self.emulator_argv(inst, port)
        env = self.env()
        if software_cpu:
            argv += ["-accel", "off", "-no-snapshot"]
            env["ANDROID_I_WANT_MY_TCG"] = "yes"
        log_path = ensure_private_dir(self.home / "logs") / f"{inst.avd_name}.log"
        offset = log_path.stat().st_size if log_path.exists() else 0  # the crash reason must be from this run
        with log_path.open("ab") as logf:
            proc = await asyncio.create_subprocess_exec(
                *argv,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=logf,
                stderr=logf,
                env=env,
                start_new_session=True,
            )
        self._procs[device_id] = proc
        await self._set(
            device_id,
            status="starting",
            status_reason=None,
            console_port=port,
            pid=proc.pid,
            pid_create_time=psutil.Process(proc.pid).create_time(),
            last_started_at=datetime.now(UTC),
            config={**(inst.config or {}), "software_cpu": software_cpu},
        )
        self._watchers[device_id] = asyncio.create_task(self._watch(device_id, proc, log_path, offset))
        await self.c.audit.record("device.start", actor=actor, target_type="device", target_id=device_id)
        boot = self._boots[device_id] = asyncio.create_task(
            self._boot(
                device_id,
                port,
                lambda: proc.returncode is None,
                SOFTWARE_BOOT_TIMEOUT if software_cpu else BOOT_TIMEOUT,
            )
        )
        return boot

    async def profile_action(self, p: Profile, action: str, actor: str, *, wait: bool = False) -> None:
        """Start or stop an android_avd profile: its VM is the Android device bound to it."""
        if action == "stop":
            if p.android_instance_id:
                await self.stop(p.android_instance_id, actor)
            return
        if not p.android_instance_id:
            raise LdsError("no_device", "bind an Android device to this profile first", status=422)
        await self.start(p.android_instance_id, actor, wait=wait)

    @staticmethod
    def _pid_alive(pid: int | None, create_time: float | None) -> Callable[[], bool]:
        def alive() -> bool:
            with contextlib.suppress(psutil.Error):
                return bool(pid and create_time and abs(psutil.Process(pid).create_time() - create_time) < 1)
            return False

        return alive

    async def _boot(self, device_id: str, port: int, alive: Callable[[], bool], timeout: float) -> LdsError | None:
        """Mark the device running once Android has booted; stop it and record the error if it never does."""
        try:
            await self.wait_booted(device_id, port, alive, timeout)
            return None
        except LdsError as e:
            if alive() and (await self.get(device_id)).status == "starting":  # boot timeout
                await self.stop(device_id)
                # only this run's "stopped": a start in between must not be marked failed
                await self._set_if(device_id, "stopped", status="error", status_reason=e.message)
            return e
        finally:
            if self._boots.get(device_id) is asyncio.current_task():
                del self._boots[device_id]

    async def wait_booted(self, device_id: str, port: int, alive: Callable[[], bool], timeout: float = 600) -> None:
        adb = Adb(self.require_sdk().adb, f"emulator-{port}", self.env())
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if not alive():
                if watcher := self._watchers.get(device_id):
                    await asyncio.wait([watcher], timeout=10)  # _watch records the reason from the emulator log
                inst = await self.get(device_id)
                if inst.status in {"stopping", "stopped"}:
                    raise LdsError("boot_cancelled", "the device was stopped while it was booting", status=409)
                raise LdsError("emulator_exited", inst.status_reason or "emulator exited")
            if await adb.boot_completed():
                if not await self._set_if(device_id, "starting", status="running"):  # stopped while booting
                    raise LdsError("boot_cancelled", "the device was stopped while it was booting", status=409)
                return
            await asyncio.sleep(2)
        raise LdsError("boot_timeout", f"Android did not finish booting within {timeout:g}s")

    async def _watch(self, device_id: str, proc: asyncio.subprocess.Process, log_path: Path, offset: int) -> None:
        code = await proc.wait()
        if self._procs.get(device_id) is proc:
            del self._procs[device_id]
        inst = await self.get(device_id)
        if inst.pid != proc.pid:  # a newer run owns the row
            return
        if inst.status == "stopping":
            await self._set(device_id, status="stopped", pid=None, console_port=None)
        else:
            with log_path.open("rb") as f:
                f.seek(max(offset, log_path.stat().st_size - 4096))
                lines = f.read().decode(errors="replace").splitlines()
            reason = next((ln for ln in reversed(lines) if "FATAL" in ln), None) or next(
                (ln for ln in reversed(lines) if "ERROR" in ln), f"exit code {code}"
            )
            await self._set(device_id, status="error", status_reason=reason, pid=None, console_port=None)

    async def _watch_pid(self, device_id: str, pid: int, alive: Callable[[], bool]) -> None:
        """Exit watcher for an emulator that an earlier server process started."""
        while alive():
            await asyncio.sleep(5)
        inst = await self.get(device_id)
        if inst.pid != pid:  # stopped, and maybe started again since
            return
        if inst.status == "stopping":
            await self._set(device_id, status="stopped", pid=None, console_port=None)
        elif inst.status in {"starting", "running"}:
            await self._set(device_id, status="error", status_reason="the emulator exited", pid=None, console_port=None)

    async def stop(self, device_id: str, actor: str = "system") -> AndroidInstance:
        inst = await self.get(device_id)
        if inst.status not in {"starting", "running"}:
            return inst
        await self._set(device_id, status="stopping")
        asked = False  # the console "kill" asks the emulator to shut down cleanly
        if inst.console_port:
            with contextlib.suppress(LdsError):
                await self.console(inst).command("kill")
                asked = True
        proc = self._procs.get(device_id)
        if proc is not None:
            if not asked:
                with contextlib.suppress(ProcessLookupError):
                    proc.terminate()
            try:
                await asyncio.wait_for(proc.wait(), 30)
            except TimeoutError:
                proc.kill()
            if watcher := self._watchers.get(device_id):
                await asyncio.wait([watcher], timeout=10)  # return the "stopped" that _watch records
        else:  # started by an earlier server process
            if self._pid_alive(inst.pid, inst.pid_create_time)():
                with contextlib.suppress(psutil.Error):
                    p = psutil.Process(inst.pid)
                    if not asked:
                        p.send_signal(signal.SIGTERM)
                    for q in await asyncio.to_thread(still_running, [p], 30):
                        q.kill()
            await self._set(device_id, status="stopped", pid=None, console_port=None)
        await self.c.audit.record("device.stop", actor=actor, target_type="device", target_id=device_id)
        return await self.get(device_id)

    # ---- device access ------------------------------------------------------------------------
    def console(self, inst: AndroidInstance) -> con.EmulatorConsole:
        if not inst.console_port:
            raise Conflict("device is not running")
        return con.EmulatorConsole(inst.console_port, self.home / ".emulator_console_auth_token")

    async def adb(self, device_id: str) -> Adb:
        inst = await self.get(device_id)
        if inst.status != "running" or not inst.console_port:
            raise Conflict(f"device is {inst.status}")
        return Adb(self.require_sdk().adb, f"emulator-{inst.console_port}", self.env())

    async def console_commands(self, device_id: str, cmds: builtins.list[str]) -> builtins.list[str]:
        inst = await self.get(device_id)
        if inst.status != "running":
            raise Conflict(f"device is {inst.status}")
        c = self.console(inst)
        return [await c.command(cmd) for cmd in cmds]

    async def rotate(self, device_id: str, quarter_turns: int) -> None:
        """Turn the virtual device clockwise by quarter_turns from where it is, and let Android follow its sensor.
        Rotating only the guest (user_rotation) left the emulator's own display, which screenshots, recordings and
        the panel's tap coordinates use, in portrait while Android drew landscape."""
        adb = await self.adb(device_id)
        await adb.shell("settings put system accelerometer_rotation 1")
        c = self.console(await self.get(device_id))
        for _ in range(int(quarter_turns) % 4):
            await c.command("rotate")

    def _scratch(self) -> Path:
        """A private directory for files the emulator writes (console arguments are split on whitespace)."""
        d = ensure_private_dir(self.home / "tmp")
        if any(ch.isspace() for ch in str(d)):
            raise LdsError("bad_data_dir", f"{d} contains whitespace, which the emulator console cannot take")
        return d

    async def screenshot(self, device_id: str) -> bytes:
        """PNG of the emulator's own display through the console: about 0.1 s and no guest CPU. adb screencap,
        which encodes the PNG in the guest and takes seconds, is only the fallback."""
        inst = await self.get(device_id)
        if inst.status != "running":
            raise Conflict(f"device is {inst.status}")
        with contextlib.suppress(LdsError), tempfile.TemporaryDirectory(dir=self._scratch()) as d:
            await self.console(inst).command(f"screenrecord screenshot {d}", timeout=10)
            if shot := next(Path(d).glob("*.png"), None):
                return shot.read_bytes()
        return await (await self.adb(device_id)).screencap()

    async def record(self, device_id: str, seconds: int) -> Path:
        """WebM (VP9) of the emulator display through the console, recorded on the host: no guest CPU and no
        dependence on the guest's video encoder. The caller deletes the file's directory."""
        seconds = max(1, min(int(seconds), 180))
        inst = await self.get(device_id)
        if inst.status != "running":
            raise Conflict(f"device is {inst.status}")
        if device_id in self._recording:
            raise Conflict("a recording of this device is already running")
        c = self.console(inst)
        dest = Path(tempfile.mkdtemp(prefix="rec-", dir=self._scratch())) / "screen.webm"
        self._recording.add(device_id)
        try:
            # stop explicitly: when the time limit ends it, the file is still being written as `stop` returns
            await c.command(f"screenrecord start --time-limit {seconds + 60} {dest}")
            try:
                await asyncio.sleep(seconds)
            finally:
                with contextlib.suppress(LdsError):
                    await c.command("screenrecord stop", timeout=30)  # the file is complete once this returns
            if not dest.exists() or dest.stat().st_size == 0:
                raise LdsError("record_failed", "the emulator wrote no video", hint="see the emulator log")
        except BaseException:
            shutil.rmtree(dest.parent, ignore_errors=True)
            raise
        finally:
            self._recording.discard(device_id)
        return dest

    async def snapshot(self, device_id: str, action: str, name: str | None = None) -> dict[str, Any]:
        if action in {"save", "load"} and (await self.get(device_id)).config.get("software_cpu"):
            raise LdsError(
                "snapshot_unavailable",
                "Saving and loading snapshots requires hardware acceleration.",
                status=409,
            )
        out = await self.console_commands(device_id, [con.snapshot(action, name)])
        result: dict[str, Any] = {"action": action, "name": name, "output": out[0]}
        if action == "list":
            result["snapshots"] = con.snapshot_names(out[0])
        return result

    # ---- reports ----------------------------------------------------------------------------
    async def status_report(self) -> dict[str, Any]:
        sdk = self.sdk
        mode, problem = self.acceleration()
        report: dict[str, Any] = {
            "sdk": str(sdk.root) if sdk else None,
            "kvm": Path("/dev/kvm").exists(),
            "accel_mode": mode,
            "accel_reason": problem,
        }
        if sdk:
            report["tools"] = {t: sdk.has(t) for t in ("adb", "emulator", "avdmanager")}
            report["system_images"] = sdk.system_images()
            report["emulator"] = await emulator_info(sdk, self.env())
        return report

    async def capabilities(self) -> builtins.list[dict[str, Any]]:
        sdk = self.sdk
        if sdk is None:
            return [cap("android.avd", "UNAVAILABLE", "Android SDK", "Android SDK not found")]
        mode, problem = self.acceleration()
        emu = sdk.has("emulator")
        status = "AVAILABLE" if emu and mode != "unavailable" and sdk.system_images() else "UNAVAILABLE"
        reason = (
            (problem if mode == "unavailable" else None)
            or ("" if emu else "emulator package missing")
            or ("" if sdk.system_images() else "no system image installed")
        )
        if status == "AVAILABLE" and mode == "software":
            reason = f"software CPU emulation ({problem}); slow boot, no snapshot save or load"
        return [
            cap("android.avd", status, "Android Emulator + AVD", reason),
            cap("android.avd_management", "AVAILABLE" if sdk.has("avdmanager") else "UNAVAILABLE", "avdmanager"),
            cap("android.console", status, "emulator console (sensors, GPS, battery, SMS/calls, snapshots)", reason),
            cap("android.camera_bridge", status, "-camera-back webcamN from a v4l2loopback camera", reason),
            cap(
                "android.network",
                "PARTIAL",
                "direct or HTTP proxy (-http-proxy)",
                "SOCKS, SSH and VPN networks are not wired to the emulator",
            ),
            cap("android.play_integrity", "UNSUPPORTED", "-", "hardware attestation cannot be reproduced"),
        ]

    async def doctor(self) -> builtins.list[dict[str, Any]]:
        if self.sdk is None:
            return [{"name": "android_sdk", "status": "missing", "message": "Android SDK not found", "hint": None}]
        mode, problem = self.acceleration()
        return [
            {"name": "android_sdk", "status": "ok", "message": str(self.sdk.root), "hint": None},
            {
                "name": "android_emulator",
                "status": "ok" if self.sdk.has("emulator") else "missing",
                "message": "installed" if self.sdk.has("emulator") else "not installed",
                "hint": None,
            },
            {
                "name": "android_accel",
                "status": "missing" if mode == "unavailable" else "ok",
                "message": f"software CPU emulation ({problem})" if mode == "software" else problem or "KVM ok",
                "hint": "enable KVM / nested virtualization for normal speed" if problem else None,
            },
        ]

    async def summary(self) -> dict[str, Any]:
        devs = await self.list()
        return {"total": len(devs), "running": sum(1 for d in devs if d.status == "running")}

    async def start_service(self) -> None:
        """Re-attach or settle devices after a server restart (emulators run in their own session)."""
        for inst in await self.list():
            if inst.status not in {"starting", "running", "stopping"}:
                continue
            alive = self._pid_alive(inst.pid, inst.pid_create_time)
            if not alive():
                await self._set(inst.id, status="stopped", pid=None, console_port=None)
                continue
            self._watchers[inst.id] = asyncio.create_task(self._watch_pid(inst.id, inst.pid or 0, alive))
            if inst.status == "stopping":  # the server went down mid-stop: finish it (rare; up to 30 s at startup)
                await self._set(inst.id, status="running")  # stop() only acts on starting/running
                await self.stop(inst.id)
            elif inst.status == "starting" and inst.console_port:  # LDS restarted while Android was booting
                timeout = SOFTWARE_BOOT_TIMEOUT if inst.config.get("software_cpu") else BOOT_TIMEOUT
                self._boots[inst.id] = asyncio.create_task(self._boot(inst.id, inst.console_port, alive, timeout))
