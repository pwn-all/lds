"""Platform-dependent HTML, text, Wasm and ANGLE in the Linux Chromium build."""

import json
import os
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from playwright.async_api import async_playwright

from lds.runtime.browser import emulation
from lds.schemas.environment import BrowserEnvironmentConfig
from tests.integration.test_native_font_platform import LIBERATION, _liberation
from tests.integration.test_native_platform_media import MANIFEST, NATIVE_BUILD, identity
from tests.integration.test_native_shader_render import RENDERERS
from tests.integration.test_native_shader_render import identity as shader_identity
from tests.support.sfnt import renamed

FEATURES = frozenset(MANIFEST.get("features", []))
pytestmark = [
    pytest.mark.chromium,
    pytest.mark.skipif(
        not sys.platform.startswith("linux") or not {"arm_simd_nan", "linked_hlsl", "packed_targets"} <= FEATURES,
        reason="requires the Linux build with platform text and graphics",
    ),
]


class _Page(BaseHTTPRequestHandler):
    def do_GET(self):
        hints = [self.headers.get("Sec-CH-Viewport-" + name) for name in ("Width", "Height")]
        body = f"<!doctype html><body><script>window.hints={json.dumps(hints)}</script>".encode()
        host, port = self.server.server_address[:2]
        body += f"<script>window.frameOrigin='http://{host}:{port}'</script>".encode()
        if self.path == "/frame":
            body += b"""<textarea></textarea><script>
                // another process may lay the frame out before it learns its size
                (function report(){
                  const {width}=document.querySelector('textarea').getBoundingClientRect()
                  width ? parent.postMessage(width,'*') : setTimeout(report,10)
                })()
            </script>"""
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Accept-CH", "Sec-CH-Viewport-Width, Sec-CH-Viewport-Height")
        self.send_header("Critical-CH", "Sec-CH-Viewport-Width")
        self.send_header("Document-Policy", "js-profiling")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


@pytest.fixture(scope="module")
def origin():
    with ThreadingHTTPServer(("localhost", 0), _Page) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            yield f"http://localhost:{server.server_port}"
        finally:
            server.shutdown()


async def _open(pw, path, origin, platform, *, language="en-US", extra=(), font_env=None, **options):
    env = BrowserEnvironmentConfig.model_validate(
        {**identity(platform), "webgl": "swiftshader", "locale": language, "languages": [language], **options}
    )
    prefs = emulation.profile_prefs(env, "allow")
    (path / "Default").mkdir(parents=True)
    (path / "Default/Preferences").write_text(json.dumps(prefs))
    flags = emulation.chromium_flags(env, FEATURES) + emulation.platform_flags(env, MANIFEST)
    flags += emulation.swiftshader_flags(env, FEATURES)
    if libm := emulation.libm(env):
        flags.append(f"--lds-libm={libm}")
    if emulation.default_nan(env) == "arm":
        flags.append("--lds-arm-default-nan")
    flags += [f"--lds-font-platform={emulation.font_platform(env)}", "--force-device-scale-factor=1"]
    browser = await pw.chromium.launch_persistent_context(
        path,
        executable_path=str(NATIVE_BUILD),
        no_viewport=True,
        env={**os.environ, **emulation.process_env(env), **(font_env or {})},
        args=[*flags, "--site-per-process", f"--gaia-url={origin}", *extra],
    )
    page = browser.pages[0]
    await page.goto(origin)
    return browser, page


DOM = r"""async () => {
  const native = {endings:'native'}, text = 'a\rb\nc\r\nd'
  const form = new FormData()
  form.append('text',text)
  const multi = await new Response(form).text()
  const div = document.body.appendChild(document.createElement('div'))
  div.style.cssText = 'font:0.25em BlinkMacSystemFont;outline:solid -webkit-focus-ring-color'
  const style = getComputedStyle(div)
  const focus = ['light','dark'].map(s => {div.style.colorScheme=s;return style.outlineColor})
  const keys = ['metaKey','ctrlKey'].map(key =>
      new KeyboardEvent('keydown',{[key]:true}).getModifierState('Accel'))
  const contexts = ['2d','webgl','webgl2'].map(kind => document.createElement('canvas')
      .getContext(kind,{desynchronized:true}).getContextAttributes().desynchronized)
  const v = new Profiler({sampleInterval:1,maxBufferSize:10})
  const interval = v.sampleInterval
  await v.stop()
  const w = document.createElement('div')
  w.style.cssText='position:absolute;left:0;width:5000px;visibility:hidden'
  document.body.append(w)
  const shape=[1024,2048].map(n=>{
    w.innerHTML='<div style="float:left;width:'+n+'px;height:'+n+
      'px;shape-outside:linear-gradient(black,black)"></div><span>x</span>'
    return w.lastChild.getBoundingClientRect().left-w.getBoundingClientRect().left
  })
  w.remove()
  const area = document.body.appendChild(document.createElement('textarea'))
  const local = area.getBoundingClientRect().width
  area.style.overflow='hidden'
  const scrollbar=local-area.getBoundingClientRect().width
  const remote = await new Promise(resolve => {
    const frame = document.createElement('iframe')
    addEventListener('message', e=>{ if (e.source===frame.contentWindow) resolve(e.data) })
    frame.src=window.frameOrigin+'/frame'
    document.body.append(frame)
  })
  const submitted=await new Promise(resolve=>{
    const frame=document.createElement('iframe')
    frame.name='target'
    document.body.append(frame)
    const f=document.body.appendChild(document.createElement('form'))
    f.target=frame.name
    area.name='text'
    area.value=text
    f.append(area)
    frame.onload=()=>resolve(new URL(frame.contentWindow.location.href).searchParams.get('text'))
    f.submit()
  })
  return {submitted,scrollbar,blob:await new Blob([text],native).text(),file:await new File([text],'f',native).text(),
    raw:form.get('text'),multi:multi.includes('\r\na\r\nb\r\nc\r\nd\r\n'),
    keys,focus,font:style.fontFamily,size:style.fontSize,contexts,interval,shape,local,remote,
    bindings:[typeof chrome.app,typeof chrome.setSyncEncryptionKeys,typeof chrome.setClientEncryptionKeys],
    viewport:[innerWidth,innerHeight],hints:window.hints}
}"""


@pytest.mark.parametrize("platform", ["android", "macos", "windows"])
async def test_platform_controls_and_viewport(tmp_path, origin, platform):
    async with async_playwright() as pw:
        browser, page = await _open(pw, tmp_path, origin, platform, physical_memory=1024)
        try:
            await page.goto(origin + "/hints")
            d = await page.evaluate(DOM)
            mac, win, phone = platform == "macos", platform == "windows", platform == "android"
            assert d["blob"] == d["file"] == ("\r\n" if win else "\n").join("abcd")
            assert d["submitted"] == "\r\n".join("abcd")
            assert d["multi"] and d["raw"] == "a\rb\nc\r\nd"
            assert d["keys"] == [mac, not mac]
            await page.set_content("<select multiple><option selected>first</option><option>second</option></select>")
            for key in ("Meta", "Control"):
                await page.evaluate("document.querySelector('select').selectedIndex=0")
                box = await page.locator("option").nth(1).bounding_box()
                await page.keyboard.down(key)
                await page.mouse.click(box["x"] + 5, box["y"] + 5)
                await page.keyboard.up(key)
                count = await page.evaluate("document.querySelector('select').selectedOptions.length")
                assert count == (2 if (key == "Meta") == mac else 1)
            assert d["focus"] == (
                ["rgb(0, 95, 204)", "rgb(153, 200, 255)"] if mac else ["rgb(16, 16, 16)", "rgb(238, 238, 238)"]
            )
            assert d["font"] == ('"system-ui"' if mac else "BlinkMacSystemFont")
            assert d["size"] == ("9px" if mac else "6px")
            assert d["contexts"] == [True, not mac, not mac]
            assert d["interval"] == (16 if win else 10)
            assert d["shape"] == [1024, 0 if phone else 2048]
            assert d["local"] == d["remote"]
            if phone:
                assert d["scrollbar"] == 4
            assert d["bindings"] == (["undefined"] * 3 if phone else ["object", "function", "function"])
            w, h = d["viewport"]
            assert list(map(int, d["hints"])) == ([980, int(h * 980 / w + 0.5)] if phone else [w, h])
        finally:
            await browser.close()


DATES = """() => [
  ['date','2024-04-27','2024-04-26'], ['month','2024-04','2024-03'], ['week','2024-W17','2024-W16'],
  ['time','13:23','12:00'], ['time','13:23:45','12:00'],
  ['datetime-local','2024-04-27T13:23','2024-04-27T12:00'],
  ['datetime-local','2024-04-27T13:23:45','2024-04-27T12:00']
].map(([type,min,value])=>{
  const el=document.body.appendChild(document.createElement('input'))
  Object.assign(el,{type,min,value})
  return el.validationMessage
})"""


def _control_text(node):
    if node["nodeType"] == 3:
        yield node["nodeValue"]
    for child in node.get("children", []) + node.get("shadowRoots", []):
        yield from _control_text(child)


@pytest.mark.parametrize("platform", ["android", "macos", "windows"])
@pytest.mark.parametrize("language", ["en-US", "ru"])
async def test_form_patterns(tmp_path, origin, platform, language):
    async with async_playwright() as pw:
        browser, page = await _open(pw, tmp_path, origin, platform, language=language)
        try:
            if language == "ru":
                assert (
                    await page.evaluate("""() => {
                  const el=document.body.appendChild(document.createElement('span'))
                  el.style.fontSize='0.25em'
                  return getComputedStyle(el).fontSize
                }""")
                    == "6px"
                )
            date, month, week, *times = await page.evaluate(DATES)
            en = language == "en-US"
            day = "04/27/2024" if en else "27.04.2024"
            assert day in date and "2024" in month and "17" in week and "2024" in week
            if en:
                assert "April 2024" in month
            else:  # macOS keeps the locale's own small letter, the others show the name standing alone
                assert ("апрель 2024" if platform == "macos" else "Апрель 2024") in month
                assert ("г." in month) == (platform != "windows")  # Windows' own pattern ends with the year
            suffix = ("\u202fPM" if platform == "android" else " PM") if en else ""
            prefix = day + (" " if platform == "windows" else ", ")
            for i, message in enumerate(times):
                time = ("1:23" if en else "13:23") + (":45" if i % 2 else "") + suffix
                assert (prefix if i >= 2 else "") + time in message
            # Read the actual editor fields, including separator text in the UA shadow tree.
            await page.evaluate("document.querySelectorAll('input').forEach(e=>{e.step='1';e.value=e.min})")
            session = await browser.new_cdp_session(page)
            tree = await session.send("DOM.getDocument", {"depth": -1, "pierce": True, "includeWhitespace": "all"})
            # The editor draws the pattern's ordinary spaces as margins; the narrow no-break space stays text.
            fields = "".join(_control_text(tree["root"])).replace(" ", "")
            want = prefix + ("01" if en else "13") + ":23:45" + suffix
            assert fields.endswith(want.replace(" ", ""))
        finally:
            await browser.close()


# Generate a module per instruction so tiering cannot fold the inputs or
# canonicalize a result at the JS boundary. Return the lane as an integer.
SIMD = """() => [32,64].map(bits=>{
  const wide = bits===64, f=wide?124:125, i=wide?126:127
  const ops = [[-1],[Infinity,-Infinity],[Infinity,Infinity],[0,Infinity],[0,0],
               [0,Infinity,1],[0,Infinity,1],[NaN,1],[NaN,1],[NaN,1],[NaN,1]]
  return ops.map((args,index)=>{
    const opcode=index<5 ? (wide?0xef:0xe3)+index :
      index<7 ? (wide?0x107:0x105)+index-5 :
      index<9 ? (wide?0xf4:0xe8)+index-7 : (wide?0x10f:0x10d)+index-9
    const body=[0,...args.flatMap((_,k)=>[32,k,253,wide?20:19]),
                253,(opcode&127)|128,opcode>>7,253,wide?29:27,0,11]
    const bytes=[0,97,115,109,1,0,0,0,1,8,1,96,3,f,f,f,1,i,3,2,1,0,7,5,1,1,102,0,0,
                 10,body.length+2,1,body.length,...body]
    const fn=new WebAssembly.Instance(new WebAssembly.Module(new Uint8Array(bytes))).exports.f
    const run=()=>BigInt.asUintN(bits,BigInt(fn(...args))).toString(16)
    const cold=run()
    for(let k=0;k<50000;++k) fn(k,k+1,k)
    return [cold,run()]
  })
})"""

POW = """async () => {
  function power(x,y){return [Math.pow(x,y),x**y]}
  const run=()=>[...power(2.013655986825527,1.7),...power(1.0003393814996242,1001)]
  const cold=run()
  for(let k=0;k<50000;++k) power(1+k/50000,1.7)
  const worker = new Worker(URL.createObjectURL(new Blob([
    power.toString()+';postMessage(('+run.toString()+')())'
  ],{type:'text/javascript'})))
  const result=await new Promise(resolve=>worker.onmessage=e=>resolve(e.data))
  worker.terminate()
  return [cold,run(),[Math.pow(2.013655986825527,1.7),2.013655986825527**1.7,
      Math.pow(1.0003393814996242,1001),1.0003393814996242**1001],result]
}"""

DEPTH = "()=>{function f(n){try{return f(n+1)}catch{return n}}return f(0)}"


@pytest.mark.parametrize("platform", ["android", "macos", "windows"])
async def test_numeric_results_and_stack(tmp_path, origin, platform):
    async with async_playwright() as pw:
        browser, page = await _open(pw, tmp_path / "default", origin, platform)
        try:
            session = await browser.new_cdp_session(page)
            args = (await session.send("Browser.getBrowserCommandLine"))["arguments"]
            js = " ".join(a for a in args if a.startswith("--js-flags="))
            assert ("--stack-size=952" in js) == (platform == "android")
            assert ("--wasm-stack-switching-stack-size=952" in js) == (platform == "android")
            # Tier transitions can change the frame size even during one recursion.
            assert 8000 < await page.evaluate(DEPTH) < 22000
            single, double = await page.evaluate(SIMD)
            arm = platform != "windows"
            # x64 max canonicalizes to positive, min to negative. Its
            # relaxed instructions take the second input (1.0) for NaN.
            for results, positive, negative, one in (
                (single, "7fc00000", "ffc00000", "3f800000"),
                (double, "7ff8000000000000", "fff8000000000000", "3ff0000000000000"),
            ):
                expected = [positive] * 11 if arm else [negative] * 8 + [positive, one, one]
                assert results == [[bits, bits] for bits in expected]
            cold, hot, folded, worker = await page.evaluate(POW)
            assert cold == hot == folded == worker
            assert cold[::2] == cold[1::2]
            if platform == "macos":
                assert cold[::2] == [3.2868128181431335, 1.4044745494410058]
        finally:
            await browser.close()


# Every operand is an integer the module reinterprets, so a NaN keeps its bits on the way in and out.
WASM_NAN = """() => {
  const NAN = {32: [0xffc00000n, 0xffc12345n, 0x7fc12345n], 64: [0xfff8000000000000n, 0xfff8000012345678n, 0x7ff8000012345678n]}
  const ONE = {32: 0x3f800000n, 64: 0x3ff0000000000000n}
  const INF = {32: 0x7f800000n, 64: 0x7ff0000000000000n}, MINUS = {32: 0x80000000n, 64: 0x8000000000000000n}
  const leb = (n) => n < 128 ? [n] : [n & 127 | 128, n >> 7]
  const module = (wide, vector, op, two) => {
    const int = wide ? 126 : 127
    const load = (k) => [32, k, ...(vector ? [253, wide ? 18 : 17] : [wide ? 191 : 190])]
    const body = [0, ...load(0), ...(two ? load(1) : []), ...(vector ? [253, ...leb((wide ? 239 : 227) + op), 253, wide ? 29 : 27, 0]
      : [(wide ? 159 : 145) + op, wide ? 189 : 188]), 11]
    const args = two ? [int, int] : [int]
    const type = [1, 96, args.length, ...args, 1, int]
    const bytes = [0,97,115,109,1,0,0,0, 1,type.length,...type, 3,2,1,0, 7,5,1,1,102,0,0, 10,body.length+2,1,body.length,...body]
    return new WebAssembly.Instance(new WebAssembly.Module(new Uint8Array(bytes))).exports.f
  }
  const out = {}
  for (const wide of [false, true]) for (const vector of [false, true])
    ['sqrt', 'add', 'sub', 'mul', 'div', 'min', 'max'].forEach((name, op) => {
      const bits = wide ? 64 : 32, f = module(wide, vector, op, op > 0)
      const arg = (v) => wide ? v : Number(v)
      const run = (...a) => BigInt.asUintN(bits, BigInt(f(...a.map(arg)))).toString(16)
      const made = {sqrt: [MINUS[bits] | ONE[bits]], add: [INF[bits], INF[bits] | MINUS[bits]], sub: [INF[bits], INF[bits]], mul: [0n, INF[bits]], div: [0n, 0n]}[name]
      const all = () => ({
        made: made ? run(...made) : null,
        kept: NAN[bits].flatMap((n) => op ? [run(n, ONE[bits]), run(ONE[bits], n)] : [run(n)]),
      })
      const cold = all()
      for (let k = 0; k < 50000; ++k) f(arg(BigInt(k)), arg(BigInt(k + 1)))
      out[[name, bits, vector ? 'vector' : 'scalar'].join(' ')] = [cold, all()]
    })
  return out
}"""


@pytest.mark.parametrize("platform", ["android", "macos", "windows"])
async def test_wasm_nan_bits(tmp_path, origin, platform):
    """A NaN an instruction makes has the processor's default bits; one that comes in as an operand keeps its own."""
    default = (
        {32: "7fc00000", 64: "7ff8000000000000"} if platform != "windows" else {32: "ffc00000", 64: "fff8000000000000"}
    )
    operands = {
        32: ["ffc00000", "ffc12345", "7fc12345"],
        64: ["fff8000000000000", "fff8000012345678", "7ff8000012345678"],
    }
    async with async_playwright() as pw:
        browser, page = await _open(pw, tmp_path / "default", origin, platform)
        try:
            for name, (cold, hot) in (await page.evaluate(WASM_NAN)).items():
                op, bits, _ = name.split()
                assert cold == hot, name
                if cold["made"] is not None:
                    assert cold["made"] == default[int(bits)], name
                # the x86-64 minimum and maximum make a new NaN instead
                if platform != "windows" or op not in ("min", "max"):
                    kept = [n for n in operands[int(bits)] for _ in range(1 if op == "sqrt" else 2)]
                    assert cold["kept"] == kept, name
        finally:
            await browser.close()


GRAPHICS = """() => {
  const g=document.createElement('canvas').getContext('webgl2')
  const dbg=g.getExtension('WEBGL_debug_shaders')
  const program=g.createProgram()
  const shaders=['attribute vec4 pos; void main(){gl_Position=pos;}',
    'precision mediump float;void main(){gl_FragColor=vec4(0.5);}'].map((source,k)=>{
    const s=g.createShader(k?g.FRAGMENT_SHADER:g.VERTEX_SHADER)
    g.shaderSource(s,source);g.compileShader(s);g.attachShader(program,s)
    return s
  })
  const marker='// COMPILER INPUT HLSL BEGIN'
  const initial=shaders.map(s=>dbg.getTranslatedShaderSource(s).includes(marker))
  g.linkProgram(program)
  const linked=shaders.map((s,i)=>{
    const code=dbg.getTranslatedShaderSource(s).split(marker)[1]
    return !!code && code.includes(i?'PS_OUTPUT':'VS_OUTPUT') && !code.includes('@@')
  })
  if(!g.getProgramParameter(program,g.LINK_STATUS)) throw Error(g.getProgramInfoLog(program))
  g.disable(g.DITHER)
  const storage=[[g.RGB565,g.RGB,g.UNSIGNED_SHORT_5_6_5],
                 [g.RGBA4,g.RGBA,g.UNSIGNED_SHORT_4_4_4_4],
                 [g.RGB5_A1,g.RGBA,g.UNSIGNED_SHORT_5_5_5_1]].map(([format,layout,type])=>{
    g.bindFramebuffer(g.FRAMEBUFFER,g.createFramebuffer())
    const t=g.createTexture()
    g.bindTexture(g.TEXTURE_2D,t)
    g.texImage2D(g.TEXTURE_2D,0,format,1,1,0,layout,type,new Uint16Array([0xffff]))
    g.framebufferTexture2D(g.FRAMEBUFFER,g.COLOR_ATTACHMENT0,g.TEXTURE_2D,t,0)
    if(g.checkFramebufferStatus(g.FRAMEBUFFER)!==g.FRAMEBUFFER_COMPLETE) throw Error('attachment')
    g.clearColor(0.5,0,0,1);g.clear(g.COLOR_BUFFER_BIT)
    const px=new Uint8Array(4)
    g.readPixels(0,0,1,1,g.RGBA,g.UNSIGNED_BYTE,px)
    if(g.getError()||px[3]!==255) throw Error('readback')
    const rb=g.createRenderbuffer()
    g.bindRenderbuffer(g.RENDERBUFFER,rb)
    g.renderbufferStorage(g.RENDERBUFFER,format,1,1)
    const read=()=>[g.getParameter(g.RED_BITS),g.getParameter(g.IMPLEMENTATION_COLOR_READ_FORMAT),
                    g.getParameter(g.IMPLEMENTATION_COLOR_READ_TYPE)]
    const texture=read()
    g.framebufferRenderbuffer(g.FRAMEBUFFER,g.COLOR_ATTACHMENT0,g.RENDERBUFFER,rb)
    if(g.checkFramebufferStatus(g.FRAMEBUFFER)!==g.FRAMEBUFFER_COMPLETE) throw Error('renderbuffer')
    if(read().join()!==texture.join()) throw Error('storage mismatch')
    return [...texture,px[0]]
  })
  return {storage,initial,linked}
}"""


@pytest.mark.parametrize(
    ("platform", "output", "fallbacks"),
    [
        ("android", "essl:arm", [False] * 3),
        ("macos", "msl:apple", [False] * 3),
        ("macos", "msl:intel", [True] * 3),
        ("windows", "hlsl:nvidia", [False, True, False]),
    ],
)
async def test_color_storage_and_shader_link(tmp_path, origin, platform, output, fallbacks):
    renderer = RENDERERS.get(output, "ANGLE (Intel Inc., ANGLE Metal Renderer: Intel)")
    packed = dict(zip(("RGB565", "RGBA4", "RGB5_A1"), fallbacks, strict=True)) if platform == "windows" else {}
    async with async_playwright() as pw:
        browser, page = await _open(
            pw,
            tmp_path,
            origin,
            platform,
            extra=[shader_identity(renderer), f"--lds-angle-shader-output={output}"],
            webgl_identity={"mode": "device", "unmasked_renderer": renderer},
            webgl_render={"packed_rgba8": packed},
        )
        try:
            result = await page.evaluate(GRAPHICS)
            assert result["initial"] == [False, False]
            assert result["linked"] == [platform == "windows"] * 2
            for (bits, layout, read, red), width, kind, wide in zip(
                result["storage"], [5, 4, 5], [33635, 32819, 32820], fallbacks, strict=True
            ):
                assert bits == width
                assert layout == (6407 if kind == 33635 and not wide else 6408)
                assert read == (5121 if wide else kind)
                assert red == (128 if wide else 136 if width == 4 else 132)
        finally:
            await browser.close()


TEXT = """() => {
  const ctx=document.createElement('canvas').getContext('2d')
  const measure=(name, text='mmmllij')=>{
    ctx.font='48px "' + name + '", "Liberation Mono"'
    return ctx.measureText(text).width
  }
  const a=document.body.appendChild(document.createElement('span'))
  a.lang='ja';a.style='font:24px monospace'
  const width=s=>{a.textContent=s;return a.getBoundingClientRect().width}
  return {sans:measure('MS Sans Serif')===measure('Microsoft Sans Serif'),
    serif:measure('MS Serif')===measure('Times New Roman'),
    hyphens:['‐','‑','-'].map(t=>measure('Times',t)),
    fixed:[width('iiii'),width('WWWW')],mono:measure('Osaka-Mono','iiii')/2}
}"""


def _families(path):
    fonts = _liberation(path)
    for name, kind in [
        ("Microsoft Sans Serif", "Sans"),
        ("Times New Roman", "Serif"),
        ("Osaka", "Sans"),
        ("Osaka-Mono", "Mono"),
    ]:
        data = (LIBERATION / f"Liberation{kind}-Regular.ttf").read_bytes()
        (path / "fonts" / f"{name}.ttf").write_bytes(renamed(data, name))
    return fonts


@pytest.mark.parametrize("platform", ["android", "macos", "windows"])
async def test_family_names_and_spacing(tmp_path, origin, platform):
    async with async_playwright() as pw:
        browser, page = await _open(
            pw,
            tmp_path / "profile",
            origin,
            platform,
            language="ja",
            font_env=_families(tmp_path),
            fonts={"families": ["Times", "Osaka", "Osaka-Mono", "Microsoft Sans Serif", "Times New Roman"]},
        )
        try:
            result = await page.evaluate(TEXT)
            assert result["sans"] == result["serif"] == (platform == "windows")
            if platform == "macos":
                assert result["fixed"] == pytest.approx([result["mono"]] * 2, abs=0.02)
                assert len(set(result["hyphens"])) == 1
        finally:
            await browser.close()


async def test_windows_yu_gothic_spacing(tmp_path, origin):
    """Use an installed face with the actual OpenType alternate spacing feature."""
    async with async_playwright() as pw:
        browser, page = await _open(pw, tmp_path, origin, "windows", language="ja")
        try:
            widths = await page.evaluate("""async () => {
              const face=new FontFace('sample','local("Yu Gothic UI")')
              try {await face.load()} catch {return null}
              document.fonts.add(face)
              const el=document.body.appendChild(document.createElement('span'))
              el.style='font:48px sample';el.lang='ja'; el.textContent='（「あ」）。'
              return ['normal','space-all'].map(s=>{
                el.style.textSpacingTrim=s
                return el.getBoundingClientRect().width
              })
            }""")
            if widths is None:
                pytest.skip("requires Yu Gothic UI")
            assert widths[0] == widths[1]
        finally:
            await browser.close()


SVG = """async () => {
  const c=document.createElement('canvas')
  c.width=c.height=128
  const g=c.getContext('2d',{willReadFrequently:true})
  g.fillStyle='white';g.fillRect(0,0,128,128)
  g.fillStyle='black';g.fillRect(3,3,2,2)
  const svg='<svg xmlns="http://www.w3.org/2000/svg" width="16" height="16"><image href="'+
     c.toDataURL()+'" width="16" height="16"/></svg>'
  const img=new Image()
  img.src='data:image/svg+xml,'+encodeURIComponent(svg)
  await img.decode()
  g.drawImage(img,0,0)
  return g.getImageData(0,0,1,1).data[0]
}"""


@pytest.mark.parametrize("platform", ["android", "macos", "windows"])
async def test_svg_resampling(tmp_path, origin, platform):
    async with async_playwright() as pw:
        browser, page = await _open(pw, tmp_path, origin, platform)
        try:
            session = await browser.new_cdp_session(page)
            args = (await session.send("Browser.getBrowserCommandLine"))["arguments"]
            low = any("UseLowQualityInterpolation" in a for a in args if a.startswith("--enable-blink-features="))
            assert low == (platform == "android")
            # Software image decoding can perform the same prefilter for both quality levels.
            assert await page.evaluate(SVG) in ({0, 239} if low else {239})
        finally:
            await browser.close()
