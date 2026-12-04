#!/usr/bin/env python3
"""Writes stage_test.cc: every SkRasterPipeline stage kernel of SkRasterPipeline_opts.h (highp and lowp) whose context
this harness can build, run on pseudo-random registers and memory, hashed. The file is compiled twice: for AArch64
with the real NEON code (namespace neon) and for x86-64 with the LDS model (namespace lds_a64,
src/opts/lds_a64/SkOpts_lds_a64.h); both must print the same lines.

  gen_stage_test.py SKIA_DIR OUT.cc
"""

import re
import sys
from pathlib import Path

skia, out = Path(sys.argv[1]), Path(sys.argv[2])
text = (skia / "src/opts/SkRasterPipeline_opts.h").read_text()
lowp_at = text.index("namespace lowp {")

# context type -> C++ expression for the ctx pointer (a fresh one per call, from the buffers below)
CTX = {
    "NoCtx": "nullptr",
    "const SkRasterPipelineContexts::MemoryCtx* ctx": "&mem",
    "const SkRasterPipelineContexts::GatherCtx* ctx": "&gather",
    "const SkRasterPipelineContexts::GradientCtx* c": "&grad",
    "const SkRasterPipelineContexts::TileCtx* ctx": "&tile",
    "SkRasterPipelineContexts::DecalTileCtx* ctx": "&decal",
    "const SkRasterPipelineContexts::Conical2PtCtx* ctx": "&conical",
    "SkRasterPipelineContexts::Conical2PtCtx* c": "&conical",
    "const SkRasterPipelineContexts::UniformColorCtx* c": "&ucolor",
    "const SkRasterPipelineContexts::CoordClampCtx* ctx": "&clampc",
    "const SkRasterPipelineContexts::TablesCtx* tables": "&tables",
    "const skcms_TransferFunction* ctx": "&tf",
    "F* dst": "fbuf",
    "F* ctx": "fbuf",
    "F* rgba": "fbuf",
    "float* ptr": "fbuf",
    "const float* m": "fbuf",
    "const float* ptr": "fbuf",
    "const float* c": "fbuf",
    "const float* rgb": "fbuf",
    "const float* G": "fbuf",
    "const float* rate": "fbuf",
    "const float* ctx": "fbuf",
    "const float scales[]": "fbuf",
    "I32* ptr": "fbuf",
}
SKIP = {"stack_checkpoint", "stack_rewind", "callback", "trace_var", "trace_line", "trace_enter", "trace_exit",
        "trace_scope", "debug_x", "debug_y", "debug_r", "debug_g", "debug_b", "debug_a", "debug_r_255",
        "debug_g_255", "debug_b_255", "debug_a_255", "name"}  # control flow, tracing, debugging, macro bodies

stages = []
STAGES = r"\b(HIGHP_STAGE|HIGHP_TAIL_STAGE|LOWP_STAGE_GG|LOWP_STAGE_GP|LOWP_STAGE_PP)\(\s*(\w+)\s*,\s*([^)]*)\)"
for m in re.finditer(STAGES, text):
    kind, name, arg = m.group(1), m.group(2), " ".join(m.group(3).split())
    if text[max(0, m.start() - 8):m.start()].strip().endswith("define") or name in SKIP:
        continue
    lowp = m.start() > lowp_at
    if arg not in CTX:
        print(f"skip {'lowp' if lowp else 'highp'} {name} ({arg})", file=sys.stderr)
        continue
    stages.append((lowp, kind, name, CTX[arg]))

# stages a macro declares: blend modes (NoCtx) and SkSL's float ops on adjacent slots (F* dst)
for m in re.finditer(r"^BLEND_MODE\((\w+)\)", text, re.M):
    lowp = m.start() > lowp_at
    stages.append((lowp, "LOWP_STAGE_PP" if lowp else "HIGHP_STAGE", m.group(1), "nullptr"))
for m in re.finditer(r"\bDECLARE_(UNARY|BINARY|TERNARY)_FLOAT\((\w+)\)", text):
    if m.group(2) == "name":
        continue
    for suffix in ("_float", "_2_floats", "_3_floats", "_4_floats"):
        stages.append((False, "HIGHP_STAGE", m.group(2) + suffix, "fbuf"))

calls = []
for lowp, kind, name, ctx in stages:
    if not lowp:
        calls.append(f'  RUN_HIGHP("{name}", NS::{name}_k(Ctx{{&st}}, dx, dy, base, r, g, b, a, dr, dg, db, da), '
                     f'{ctx});')
    elif kind == "LOWP_STAGE_GG":
        calls.append(f'  RUN_LOWP_GG("{name}", NS::lowp::{name}_k(LCtx{{&st}}, dx, dy, x, y), {ctx});')
    elif kind == "LOWP_STAGE_GP":
        calls.append(f'  RUN_LOWP_GP("{name}", NS::lowp::{name}_k(LCtx{{&st}}, dx, dy, x, y, r, g, b, a), {ctx});')
    else:
        calls.append(f'  RUN_LOWP_PP("{name}", NS::lowp::{name}_k(LCtx{{&st}}, dx, dy, r, g, b, a, dr, dg, db, da), '
                     f'{ctx});')

out.write_text(
    (Path(__file__).parent / "stage_test.cc.in").read_text().replace("@CALLS@", "\n".join(calls))
)
print(f"{len(stages)} stages", file=sys.stderr)
