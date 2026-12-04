"""WASM steps of flows (project Q1 default): a WASI preview 1 command from the module library, run by wasmtime
(the optional extra `wasm`) in a worker thread with nothing but stdin and stdout.

stdin: one JSON object {input, vars, page: {url, title, text}}; stdout: one JSON object {vars?, steps?, result?,
error?} (lds.schemas.automation.WasmOutput). No preopened directory, no environment, no arguments, no network
(WASI preview 1 has no sockets to open), no access to the page: a module only proposes steps, which the flow checks
and runs like its own. poll_oneoff answers ENOTSUP, so no host call can sleep past the epoch deadline. LIMITS is the
one place of the sandbox's limits.

The library: <data>/automation/modules/<name>.wasm with <name>.json {name, sha256, size, uploaded_at, uploaded_by};
at upload only wasi_snapshot_preview1 imports and a _start export pass.
"""

from __future__ import annotations

import errno
import functools
import hashlib
import json
import math
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from lds.core.errors import LdsError, NotFound
from lds.core.paths import ensure_private_dir

if TYPE_CHECKING:
    from lds.core.container import Container


@dataclass(frozen=True)
class Limits:
    fuel: int = 2_000_000_000  # wasmtime fuel (about one unit per instruction): a few seconds of work here
    memory_bytes: int = 64 << 20  # one linear memory (Store.set_limits)
    table_elements: int = 65_536
    timeout_s: float = 10.0  # wall clock, by epoch interruption
    stdout_bytes: int = 1 << 20
    module_bytes: int = 16 << 20  # an upload
    steps: int = 100  # steps one call may propose
    nesting: int = 8  # a proposed wasm step's own steps, and so on


LIMITS = Limits()
WASI = "wasi_snapshot_preview1"
EXTRA = "install the extra: pip install 'local-device-studio[wasm]' (wasmtime, pinned in pyproject.toml)"
TICK_S = 0.05  # the epoch ticker's period: the deadline is LIMITS.timeout_s in ticks
NOT_SUPPORTED = 58  # WASI errno ENOTSUP


def unavailable() -> str:
    """Why WASM steps cannot run here, or ""."""
    try:
        import wasmtime  # noqa: F401
    except ImportError:
        return f"wasmtime is not installed: {EXTRA}"
    return ""


_lock = threading.Lock()
_engines: list[Any] = []


def engine() -> Any:
    """One engine for every run, with fuel and epoch interruption, and a daemon thread ticking its epoch."""
    with _lock:
        if not _engines:
            if why := unavailable():
                raise LdsError("wasm_unavailable", why, status=503, hint=EXTRA)
            import wasmtime

            cfg = wasmtime.Config()
            cfg.consume_fuel = True
            cfg.epoch_interruption = True
            eng = wasmtime.Engine(cfg)
            threading.Thread(target=_tick, args=(eng,), name="lds-wasm-epoch", daemon=True).start()
            _engines.append(eng)
        return _engines[0]


def _tick(eng: Any) -> None:
    while True:
        time.sleep(TICK_S)
        eng.increment_epoch()


def compile_module(data: bytes) -> Any:
    """The compiled module, or 422: not WebAssembly, an import outside WASI preview 1, or no _start (not a command)."""
    import wasmtime

    try:
        module = wasmtime.Module(engine(), data)
    except wasmtime.WasmtimeError as e:
        raise LdsError("bad_module", f"not a WebAssembly module: {_last_line(e)}", status=422) from e
    foreign = sorted({f"{i.module}.{i.name}" for i in module.imports if i.module != WASI})
    if foreign:
        raise LdsError(
            "wasm_imports",
            f"the module imports {', '.join(foreign[:5])}: only {WASI} (WASI preview 1) is allowed",
            status=422,
            hint="build for wasm32-wasip1 without custom host functions",
        )
    start = next((export.type for export in module.exports if export.name == "_start"), None)
    if not isinstance(start, wasmtime.FuncType) or start.params or start.results:
        raise LdsError("bad_module", "the WASI command needs a _start function with type () -> ()", status=422)
    return module


def run_module(module: Any, stdin: bytes) -> bytes:
    """Runs a compiled module to its end within LIMITS (blocking: call it in a worker thread); its stdout."""
    import wasmtime

    store = wasmtime.Store(engine())
    store.set_limits(memory_size=LIMITS.memory_bytes, table_elements=LIMITS.table_elements, memories=1, tables=1)
    store.set_fuel(LIMITS.fuel)
    store.set_epoch_deadline(max(1, math.ceil(LIMITS.timeout_s / TICK_S)))
    out = bytearray()
    over = False

    def write(chunk: bytes) -> int | None:
        nonlocal over
        if len(out) + len(chunk) > LIMITS.stdout_bytes:
            over = True
            return -errno.EFBIG
        out.extend(chunk)
        return None

    with tempfile.NamedTemporaryFile(prefix="lds-wasm-") as f:  # the host reads it; the module has no file system
        f.write(stdin)
        f.flush()
        wasi = wasmtime.WasiConfig()
        wasi.stdin_file = f.name
        wasi.stdout_custom = write
        store.set_wasi(wasi)  # stderr, argv and env stay empty; no preopen_dir
        linker = wasmtime.Linker(engine())
        linker.define_wasi()
        linker.allow_shadowing = True
        i32 = wasmtime.ValType.i32()
        poll = wasmtime.FuncType([i32, i32, i32, i32], [i32])
        linker.define_func(WASI, "poll_oneoff", poll, lambda *_a: NOT_SUPPORTED)
        instance = None
        try:
            instance = linker.instantiate(store, module)
            start = instance.exports(store)["_start"]
            assert isinstance(start, wasmtime.Func)
            start(store)
        except wasmtime.ExitTrap as e:
            if e.code != 0:
                raise LdsError("wasm_exit", f"the module exited with status {e.code}", status=422) from e
        except wasmtime.Trap as e:
            raise _trap(e, store, instance) from e
        except wasmtime.WasmtimeError as e:  # instantiation: a memory larger than the limit, among others
            if "memory" in str(e) and "limit" in str(e):
                raise _memory() from e
            raise LdsError("wasm_error", f"the module did not run: {_last_line(e)}", status=422) from e
    if over:
        raise LdsError("wasm_output", f"the module wrote more than {LIMITS.stdout_bytes} bytes to stdout", status=422)
    return bytes(out)


def _memory() -> LdsError:
    return LdsError("wasm_memory", f"the module needs more than {LIMITS.memory_bytes >> 20} MiB of memory", status=422)


def _trap(e: Any, store: Any, instance: Any) -> LdsError:
    import wasmtime

    code = e.trap_code
    if code == wasmtime.TrapCode.OUT_OF_FUEL:
        return LdsError("wasm_fuel", f"the module used up its fuel ({LIMITS.fuel})", status=422)
    if code == wasmtime.TrapCode.INTERRUPT:
        return LdsError("wasm_timeout", f"the module ran longer than {LIMITS.timeout_s:g} s", status=422)
    # memory.grow over the limit gives -1 and the module traps on it (Rust's allocator aborts): the C API has no
    # trap_on_grow_failure. shortcut: a trap with a memory within 1 MiB of the limit counts as wasm_memory; one large
    # failed allocation from a small memory stays wasm_trap until wasmtime-py exposes the limiter's grow failure.
    exports = instance.exports(store) if instance is not None else {}
    memories = [m for name in exports if isinstance(m := exports[name], wasmtime.Memory)]
    if any(m.data_len(store) + (1 << 20) > LIMITS.memory_bytes for m in memories):
        return _memory()
    return LdsError("wasm_trap", f"the module trapped: {_last_line(e.message)}", status=422)


def _last_line(text: object) -> str:
    """wasmtime's message is a backtrace with the cause last."""
    lines = [s.strip() for s in str(text).splitlines() if s.strip()]
    return (lines[-1] if lines else "unknown")[:300]


# ---- the library ----------------------------------------------------------------------------------------------------
def modules_dir(c: Container) -> Path:
    return ensure_private_dir(c.settings.data_dir / "automation" / "modules")


def _files(c: Container, name: str) -> tuple[Path, Path]:
    import re

    from lds.schemas.automation import MODULE_NAME

    if not re.fullmatch(MODULE_NAME, name):
        raise NotFound("module", name)
    d = modules_dir(c)
    return d / f"{name}.wasm", d / f"{name}.json"


def list_modules(c: Container) -> list[dict[str, Any]]:
    out = []
    for meta in sorted(modules_dir(c).glob("*.json")):
        try:
            out.append(json.loads(meta.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            continue  # a half-written upload: its .wasm comes first, its .json last
    return out


def save_module(c: Container, name: str, data: bytes, actor: str) -> dict[str, Any]:
    """Install a module already validated by compile_module."""
    if len(data) > LIMITS.module_bytes:
        raise LdsError("too_large", f"a module is at most {LIMITS.module_bytes >> 20} MiB", status=413)
    wasm, meta = _files(c, name)
    doc = {
        "name": name,
        "sha256": hashlib.sha256(data).hexdigest(),
        "size": len(data),
        "uploaded_at": time.time(),
        "uploaded_by": actor,
    }
    for path, content in ((wasm, data), (meta, json.dumps(doc).encode())):
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_bytes(content)
        tmp.replace(path)
    return doc


def delete_module(c: Container, name: str) -> None:
    wasm, meta = _files(c, name)
    if not meta.exists():
        raise NotFound("module", name)
    meta.unlink()
    wasm.unlink(missing_ok=True)


def load(c: Container, name: str) -> Any:
    """The compiled module of the library, checked against its stored sha256."""
    wasm, meta = _files(c, name)
    try:
        doc = json.loads(meta.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise LdsError("not_found", f"module {name} not found", status=404, hint="upload it on Automation") from e
    return _compiled(str(wasm), doc["sha256"])


@functools.lru_cache(maxsize=16)
def _compiled(path: str, sha256: str) -> Any:
    try:
        data = Path(path).read_bytes()
    except FileNotFoundError as e:
        raise NotFound("module file", Path(path).name) from e
    if hashlib.sha256(data).hexdigest() != sha256:
        raise LdsError("module_changed", f"{path} does not match its sha256: upload the module again", status=409)
    return compile_module(data)
