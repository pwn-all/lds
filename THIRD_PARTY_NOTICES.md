# Third-party notices

Local Device Studio is under the MIT License ([LICENSE](LICENSE)). This file lists what in this repository comes from
other projects and on which terms. It covers the tracked files only; it was checked by searching the tree for license headers,
copyright lines, vendored files and copied lists.

## Copied into this repository

| Where | What | Source | License |
|---|---|---|---|
| `native/chromium/patches/0010-lds-strip-tracking-params.patch`, the file it creates: `content/browser/loader/lds_strip_tracking_params_throttle.h` | The tracking-parameter list `kTrackers` (Brave's `kSimpleQueryStringTrackers`, 63 names, plus `igshid`) and the rules it follows (GET only, same-site navigations and redirects left alone) | brave-core v1.85.74, `components/query_filter/utils.cc`, Copyright (c) 2023 The Brave Authors | MPL-2.0. The created file keeps Brave's copyright line and the MPL notice, so that file is MPL-2.0. The patch's other hunks change Chromium files (below) and are not covered by it. Text: <https://mozilla.org/MPL/2.0/> |
| `frontend/src/components/icons.ts` | The path data of 49 icons (help-circle, alert-triangle, chevron-down, layout-dashboard and others), copied as data from the SVG files; `Icon.vue` renders them | Lucide, `lucide-static` 1.84.0 (<https://lucide.dev>), Copyright (c) 2026 Lucide Icons and Contributors; the icons Lucide derives from Feather: Copyright (c) 2013-present Cole Bemis | ISC (Lucide); MIT (the Feather-derived icons, among them alert-octagon, alert-triangle, check, chevron-*, download, external-link, help-circle, info, link, lock, log-out, monitor, moon, more-horizontal, plus, search, smartphone, square, trash-2, upload, x) |

## Patches against Chromium (`native/chromium/patches`)

The patches (also `native/chromium/win/patches` and `mac/patches`) change the Chromium release that
`native/chromium/VERSION` names (159.0.8154.112 on 2026-12-20). Chromium's source is not in this repository:
`native/chromium/build.sh` downloads the official tarball (`VERSION` names it and its SHA-256).

- The patch files contain context and changed lines of Chromium files. Most of them are "Copyright The Chromium
  Authors" under Chromium's BSD-3-Clause license. Blink files inherited from WebKit carry their own headers:
  BSD-2-Clause (for example `html_canvas_element.cc`, `webgl_rendering_context_base.cc`, `realtime_analyser.cc`),
  BSD-3-Clause (for example `navigator_id.cc`, `screen.cc`, `blink_initializer.cc`, `web_frame_widget_impl.cc`) or
  LGPL-2.0-or-later (checked 2026-11-29: `core/page/page.cc`, patch 0004; `core/events/keyboard_event.cc`, 0043;
  `core/layout/layout_theme.cc`, 0049; `core/layout/layout_view.cc`, `platform/fonts/font_platform_data.cc`, win and
  mac 0033; `platform/fonts/mac/font_platform_data_mac.mm`, `platform/fonts/simple_font_data.h`, mac 0033; all under
  `third_party/blink/renderer/`). A changed file stays under its own license; whoever distributes a build owes the
  source of the changes to the LGPL files (these patches).
- Files the patches create are LDS code. Those whose header reads "Copyright 2026 Local Device Studio. Use of this source
  code is governed by a BSD-style license" are under the BSD-3-Clause terms of the Chromium tree they go into (so they
  can go upstream), as are the two ANGLE files patch 0081 creates (`LoadPVRTC_unittest.cpp`, `loadimage_pvrtc.cpp`,
  ANGLE's BSD-3-Clause `LICENSE`); the others (`gpu/config/lds_webgl_caps.h`, `gpu/config/lds_webgl_identity.h`,
  `third_party/blink/renderer/core/canvas_interventions/lds_farbling.h`, `content/browser/web_contents/lds_viewport.h`
  and the rest without such a header) are under MIT. The exception is `lds_strip_tracking_params_throttle.h` (MPL-2.0,
  above).
- `backend/lds/runtime/browser/android_fonts/android-{13,14,15,16}.xml` are AOSP's
  `frameworks/base/data/fonts/fonts.xml` of the `android13-release` to `android16-release` branches
  (<https://android.googlesource.com/platform/frameworks/base>), unchanged: Copyright (C) The Android Open Source
  Project, Apache License 2.0. They name font files; LDS ships none of the fonts.
- Patch 0031 creates `third_party/skia/src/opts/lds_a64/` (LDS code under MIT; the `*_lds_a64.cpp` files compile
  Skia's own, unchanged opts headers, which stay under Skia's BSD-3-Clause license).
- Patch 0032 adds, unchanged, FreeBSD msun's `s_sin.c`, `s_cos.c`, `s_sincos.c`, `k_sin.c`, `k_cos.c`, `k_sincos.h`,
  `e_rem_pio2.c`, `k_rem_pio2.c` and `math_private.h` as Android's bionic has them (`libm/upstream-freebsd/lib/msun/src`,
  <https://android.googlesource.com/platform/bionic>) to `third_party/skia/src/opts/lds_a64/libm/`. They carry Sun
  Microsystems' notice ("Copyright (C) 1993 by Sun Microsystems, Inc. ... Permission to use, copy, modify, and
  distribute this software is freely granted, provided that this notice is preserved"), and `math_private.h`, `s_sincos.c`
  and `k_sincos.h` FreeBSD's BSD-2-Clause notices; every file keeps its header. The wrappers around them are LDS code
  under MIT.
- Patch 0034 adds `third_party/blink/renderer/platform/audio/cpu/lds_a64/`, `lds_audio_arch.h`,
  `third_party/blink/renderer/modules/webaudio/cpu/lds_a64/` and `rustfft-v6/src/lds_neon/lds_a64.rs` (LDS code under
  MIT; the `*_lds_a64.cc` files compile Blink's own, unchanged NEON sources, which stay under their BSD licenses), and
  `rustfft-v6/src/lds_lib.rs` and `src/lds_neon/*.rs` other than `lds_a64.rs`: RustFFT 6.4.1's `src/lib.rs` and
  `src/neon/` files with LF line ends and the changes their headers name, under RustFFT's MIT OR Apache-2.0 license
  (Allen Welkie, Elliott Mahler; <https://github.com/ejmahler/RustFFT>).
- Patch 0035 adds, unchanged, Arm's optimized-routines math files as Android has them
  (`external/arm-optimized-routines/math`, <https://android.googlesource.com/platform/external/arm-optimized-routines>,
  commit d7c64430) to `third_party/skia/src/opts/lds_a64/libm/aor/`: Copyright (c) Arm Limited, MIT OR Apache-2.0 WITH
  LLVM-exception (`aor/LICENSE`); and FreeBSD msun's `e_log10f.c`, `k_logf.h`, `e_hypot.c`, `e_atan2.c`, `s_atan.c` and
  `e_acosf.c` from bionic (commit 731631f3) to `libm/`, with Sun Microsystems' notice as above. The wrappers
  (`lds_*.c`, `lds_aor.h`) are LDS code under MIT.
- Patches 0056 and 0114 add CORE-MATH's `exp2f.c`, `log10f.c`, `log2f.c`, `powf.c` and `tanh.c` with its
  `LICENSE` (<https://core-math.gitlabpages.inria.fr>, Copyright (c) 2022-2026 Alexei Sibidanov, Cyprien Peignier, Paul
  Zimmermann and others; MIT) to `third_party/skia/src/opts/lds_a64/libm/core-math/`; every file keeps its header.
- `native/chromium/tests/run.sh` builds, for its checks only, Chromium's copies of libwebp and libjpeg-turbo and (with
  `AOR_MATH`) Arm's optimized-routines math (MIT OR Apache-2.0 WITH LLVM-exception) from sources outside this
  repository.
- `backend/lds/services/chrome_ranges.py` lists values read from Chromium's source (the file names are cited there);
  no Chromium code is copied.
- No built browser is in this repository. Whoever distributes one owes Chromium's notices (its own and its
  `third_party` components', as Chromium's `tools/licenses/licenses.py` collects them). `args.gn` turns on proprietary
  codecs, which may need patent licences for distribution (`native/chromium/README.md`).

## Patches against WebKitGTK (`native/webkit/patches`)

The patches (also `native/webkit/win` and `mac`) change the WebKitGTK release that `native/webkit/VERSION` names
(2.54.5 on 2026-12-20), the Linux port of WebKit, built from Debian's source package (`native/webkit/README.md`).
Neither its source nor the built library (`libwebkit2gtk-4.1`) is in this repository.

- The changed files are BSD-2-Clause (most: `NavigatorBase.cpp`, `DeprecatedGlobalSettings`, the
  `audiosession` files, the WebGL contexts, `HTMLCanvasElement.cpp`, `OffscreenCanvas.cpp`, most `webaudio` files),
  BSD-3-Clause (`AudioWorkletNode.cpp`, `AudioWorkletProcessor.*`) or LGPL-2.0/2.1-or-later (42 files on 2026-11-29,
  among them `Source/WebCore/page/Navigator.*`, `dom/Document.*`, `dom/Element.*`, `rendering/RenderTheme.cpp`,
  `style/UserAgentStyle.cpp`, the GStreamer media and WebRTC files, `JavaScriptCore/runtime/MathObject.cpp` and
  `WTF/wtf/glib/`); `dom/EventTargetFactory.in` has no header of its own. License texts:
  `Source/WebCore/LICENSE-LGPL-2`, `LICENSE-LGPL-2.1` and `LICENSE-APPLE` in WebKit's source.
- Files the patches create are LDS code. Those with a "Copyright (C) 2026 LDS contributors" header (patches 0013, 0030,
  0042, 0043) are under the BSD-2-Clause text in that header, WebKit's own terms; `AudioBusWin.cpp` of `win/patches`
  0015 under WebKit's BSD-style license (`Source/WebCore/LICENSE-APPLE`), as its header says; the others (for example
  `Source/WebCore/platform/graphics/LDSNoise.h`, patch 0006) under MIT.
- Patch 0108's `Source/WebCore/platform/audio/LDSAppleVDSP.cpp` contains cos and sin kernels and their argument
  reduction rewritten from FreeBSD msun's `k_cos.c`, `k_sin.c` and `e_rem_pio2.c`, with their constants; the file
  keeps Sun Microsystems' notice ("Copyright (C) 1993 by Sun Microsystems, Inc. ... Permission to use, copy, modify,
  and distribute this software is freely granted, provided that this notice is preserved"). The rest of the file is
  LDS code under MIT.
- `native/webkit/harfbuzz/` patches HarfBuzz (Old MIT license), `native/webkit/dawn/` and `swiftshader/` patch Dawn
  (BSD-3-Clause) and SwiftShader (Apache-2.0); the recipes download those sources.
- `native/webkit/win/ports/` are vcpkg port files: `harfbuzz`, `libpng` and `zlib` adapt microsoft/vcpkg's ports (MIT,
  Copyright (c) Microsoft Corporation), `icu` adapts WebKitForWindows/WebKitRequirements' port (MIT); the
  `icu/pkgconfig/*.pc` files are ICU's own (Unicode License V3, Copyright (C) 2016 and later Unicode, Inc. and others;
  Copyright (C) 2010-2013 IBM Corporation).
- Whoever distributes a patched library must meet the LGPL (including offering the source of the changes: the patches in
  this directory) and keep the BSD notices.

## Not in this repository

Installed or supplied separately, under their own licenses:

- Python dependencies (`pyproject.toml`), npm dependencies (`frontend/package.json`) and the optional `curl_cffi`
  (extra `tls`). The built web UI (`backend/lds/web/dist`, ignored by git but packed into the wheel) bundles Vue,
  Vue Router, Pinia and Tailwind CSS's generated styles (MIT), Apache ECharts (Apache-2.0, with a `NOTICE` file) and
  ZRender (BSD-3-Clause). The minified bundle keeps only Tailwind's license comment, so a wheel with the built UI should
  carry the others' notices (`frontend/node_modules/<package>/LICENSE`, and ECharts' `NOTICE`, after `npm ci`).
- The Khronos WebGL conformance tests used by the native noise test: a separate checkout (`docs/INSTALL.md`).
- What the engine recipes download and check against pinned checksums: Chromium's release tarball or tag and its
  toolchain, Debian's `webkit2gtk` source package or WebKit's tag, HarfBuzz 15.2.0 (Old MIT), Dawn and SwiftShader
  (BSD-3-Clause, Apache-2.0), CORE-MATH (MIT), Apple's open-source ICU (`apple-oss-distributions/ICU`, Unicode License
  V3), zlib (zlib license), libpng (libpng license), zxing-cpp (Apache-2.0),
  kvazaar (BSD-3-Clause), Flite (BSD-style), the librice crates
  (MIT OR Apache-2.0), gst-plugin-rtp (MPL-2.0), VulkanMemoryAllocator (MIT) and ICU's time-zone data (Unicode License V3). Each keeps its
  licence; whoever distributes a build owes their notices.
- Hyphenation dictionaries in the installed engines. WebKitGTK's `share/hyphen` has 18 of Debian's `hyphen-*` packages
  (LibreOffice's dictionaries, converted to UTF-8 and merged for libhyphen; each language has its own terms, named in its
  package's `copyright` file: LGPL, GPL, MPL or LPPL) and the Finnish, Ukrainian and Greek patterns of tex-hyphen
  (<https://github.com/hyphenation/tex-hyphen>: free to distribute, MIT, MIT). Chromium's
  `hyphen-data` has the files of its own `third_party/hyphenation-patterns` with their `LICENSE`, in `mac/` Debian's
  `hyphen-{ca,cs,es,hr,pl,sk}` and the Finnish patterns, in `android/` AOSP's Polish patterns (MIT, `hyph-pl.lic.txt`),
  each as its source and as the `.hyb` file AOSP's `mk_hyb_file.py` (Apache-2.0) makes of it. Both directories carry the
  packages' `copyright` files and the licence texts they name.
- Libraries of the host that WebKitGTK loads at run time, where they are installed, for the image formats of Apple's devices:
  libheif with its libde265 plugin (LGPL-3.0-or-later) and libtiff (libtiff license).
- Fonts (the font library holds files the user uploads), GeoIP databases (`.mmdb`), tracker block lists, Android SDK
  and system images: chosen and installed by the user. The repository contains no font files.

## Data derived from other sources

Lists and tables LDS ships as data, with the scripts in `scripts/` that write them: names, numbers and settings, no code
and no files of the sources.

| Data | What | Source and terms |
|---|---|---|
| `backend/lds/services/country_languages.json` | each region's likely language | CLDR 48's likely subtags through ICU 78 (Unicode License V3, Copyright (C) 2016 and later Unicode, Inc. and others) |
| `backend/lds/services/chrome_locale_fallback.json` | locale fallback and default languages per UI locale | Chromium's vendored ICU4X locale fallback data (CLDR, Unicode License V3) and Chromium's locale strings and settings (BSD-3-Clause) |
| `backend/lds/runtime/browser/android_fonts/names.json`, `backend/lds/devicelab/open_fonts.json` | font names and download pins of Android's open fonts | AOSP (Apache-2.0); the fonts themselves are downloaded by `lds fonts fetch` under their own licences (OFL, Apache-2.0) |
| `backend/lds/runtime/browser/voice_classes.json`, `backend/lds/devicelab/safari_voices.json` | speech voice names per OS and language | Microsoft's published list of Windows voices, Google's and Apple's voice names as the browsers list them |
| `backend/lds/services/apple_device_names.json`, `backend/lds/runtime/browser/coretext_names.json` | the names iOS and macOS give cameras, microphones and speakers, and the names of macOS's fonts | short names as the systems show them to pages (applelocalization.com's index of the systems' string tables; the fonts' own names); Apple's trademarks |
| `backend/lds/runtime/browser/keyboard_layouts.json` | the characters of each keyboard layout's keys | Windows' layouts and libxkbcommon's xkeyboard-config (MIT) |

Test data recorded by LDS, not taken from other projects: `tests/fixtures/tls/safari270_*.hex` (a ClientHello and an
HTTP/2 preface sent by curl_cffi's `safari270` target on loopback) and `tests/fixtures/devicelab/*.json` (handwritten
values, a synthetic set and short captures of LDS Chromium and of a Chromium browser on Android).
