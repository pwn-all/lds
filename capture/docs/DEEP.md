# Hardware and system detail

What a page can *measure*, beyond what it can ask. Collector 1.19.0 reads these observations once per capture, after the
three runs, one at a time (`src/core/collect/deep/`; the "Hardware detail" option). With `--autosave` the runs are saved
before this part begins, and the complete capture is saved again after it. The observations join the first run's
snapshot, under names of their own: no earlier observation changes its shape or meaning.

- **stable**: the same device, system and browser release give the same value. The probe reads it twice in a row and the
  observation's note says whether both readings agree.
- **varies**: a measurement. Every sample is kept, not a median, because the shape of the distribution is the signal.
- No probe asks for a new permission, except the list of screens in a desktop Chromium. Nothing leaves the page except to
  its own server. No address, device id, key press, image or sound is kept.

## Processor

| Observation | What is recorded | What it tells | |
|---|---|---|---|
| `cpu.instruction_set` | Relaxed SIMD results at edge inputs, the default NaN's bits (WebAssembly, in a worker with a CSP of its own) | ARM or x86, fused multiply-add: the real processor under any user agent, emulators and translation layers included | stable |
| `cpu.core_times` | Times of equal blocks of work: one worker, `hardwareConcurrency` workers, and twice as many (at least 12) | Fast and slow cores, the real number of cores where the browser states 4 or 8, a virtual machine's share | varies |
| `cpu.memory_curve` | Nanoseconds per dependent load over 4 KiB to 64 MiB, and per page count | Cache sizes and memory latency (the processor family), 4 or 16 KiB pages | varies |
| `cpu.instruction_costs` | Nanoseconds per add, multiply, divide, square root, subnormal, branch miss | Processor family: the ratios do not depend on the clock rate | varies |
| `cpu.crypto_rates` | MB/s of AES-GCM, SHA-1, SHA-256, SHA-512 | The processor's cryptography instructions | varies |
| `cpu.timers` | Clock steps, every `setTimeout` delay for 11 values, message latency | The engine's clamps, the system's timer tick, load | varies |
| `cpu.math_bits` | The low 32 bits of 22 `Math` functions at 64 inputs | Engine release; the system's C library in Safari | stable |
| `cpu.math_dense` | The low two bits of the same functions at 8192 inputs | The formula of the maths library behind them | stable |
| `cpu.css_math` | `exp`, `log`, `pow`, `hypot`, `sin`, `cos`, `tan` through CSS `calc()`, in units of the last bit | The system's C library in Chromium and Safari | stable |
| `cpu.engine_limits` | Longest string, buffer and WebAssembly memory limits, recursion depth on the page and in a worker | 32 or 64 bit build, the thread's stack | varies |
| `cpu.wasm_features` | Which of 16 WebAssembly proposals validate, names on `WebAssembly` | Engine release | stable |

## Graphics

| Observation | What is recorded | What it tells | |
|---|---|---|---|
| `gpu.float_bits` | WebGL2: exact bits of 18 functions at 64 inputs (highp, mediump) and 40 special cases | GPU vendor, generation and shader compiler; a software renderer | stable |
| `gpu.fixed_function` | WebGL2: the weights between two texels and between two mip levels, the level of a turned, stretched or sheared footprint, `generateMipmap()` of three images, 2048 blends of three kinds, where a value rounds up to the next of 256, where the samples of a pixel lie, a value carried across a triangle, the samples an opacity turns on, the pixels of a line, the sRGB tables | The GPU's fixed hardware (its vendor and family), which no shader and no setting of a browser changes | stable |
| `gpu.compute_bits` | WebGPU compute: exact bits of 32 expressions the language leaves to the GPU | The same, without the WebGL layer | stable |
| `gpu.raster_order` | WebGPU: the order in which fragments and workgroups run, subgroup size (three passes) | Tile size, tiled or immediate rendering, execution width | varies |
| `gpu.extra_parameters` | Buffer alignment, sample counts, channel bits, read formats, compressed and renderable formats | Driver and graphics API | stable |
| `gpu.shader_text` | The translated shader's whole text | Shader backend, its release and driver workarounds | stable |
| `display.frame_pacing` | 90 frame times and callback delays; `hz` from the whole span, dropped frames counted | The true refresh rate on a clock of whole milliseconds (a median gives 58.8 Hz for 60), frame jitter | varies |

## Text, controls and images

| Observation | What is recorded | What it tells | |
|---|---|---|---|
| `render.text_pixels` | PNG of text in four families and two sizes, on a transparent and an opaque canvas | Text rasteriser, gamma, hinting, subpixel order | stable |
| `render.canvas_pixels` | PNG of 20 kinds of drawing (curves, strokes, gradients, blending, scaled images, text) on an ordinary canvas and on one that is read often, and of the two drawings whose hashes `render.canvas_geometry` and `render.canvas_text` are | The GPU's rasteriser against the processor's: the same picture twice means a browser without a GPU | stable |
| `render.native_controls` | PNG of 20 form controls | The system's theme, its release and accent colour | stable |
| `render.image_decoders` | Which of 15 image types load, decode or are listed; the pixels of one JPEG | The system's image library | stable |
| `render.encoded_images` | A fixed tile as JPEG, WebP and AVIF at four qualities, whole files | The image encoders and their settings | stable |
| `render.color_conversion` | 64 colours converted between sRGB and Display P3 | The colour management library | stable |
| `render.path_geometry` | Lengths, points and boxes of 8 curves and 4 shapes | The graphics library's geometry | stable |
| `fonts.metrics` | Text boxes per family, 13 sizes, 9 weights and 43 scripts | The font file's release, a substitute under a known name | stable |
| `fonts.languages` | Ink boxes of the same characters in the six generic families under 8 languages; Apple's text roles | The fonts the system picks per language, its text size | stable |
| `fonts.hyphenation` | Where `hyphens: auto` breaks a word in 30 languages, in lines of 7 characters (`breaks`) and over lines of 3 to 16 (`points`) | The system's or the browser's dictionaries | stable |

## Audio and video

| Observation | What is recorded | What it tells | |
|---|---|---|---|
| `audio.buffers` | Buffer frames for 7 latency hints and 7 sample rates, rate limits, audio clock against the page clock | The system's audio path | varies |
| `audio.render_samples` | Samples of a compressor, filter, shaper and resampler, and of a decoded WAV | Signal processing code path; how far two devices are, not only that they differ | stable |
| `audio.wave_tables` | An oscillator's tables of 4096 samples for a sawtooth, a noise and single partials, and an analyser's spectrum | The Fourier transform of the engine or the system, to the last bit | stable |
| `audio.decoded_files` | A short sweep as MP3, AAC, ALAC, FLAC, Vorbis, Opus and µ-law through `decodeAudioData()`, at its own and another rate, and a WAV up and down: length, channels, samples | The system's decoders and its sample rate converter | stable |
| `capabilities.video_encoder` | 12 fixed frames per codec, hardware and software: configuration, sizes, first bytes, time, decoded format | The hardware encoder, or that there is none | varies |
| `capabilities.audio_encoder` | A fixed sound per codec: support, configuration, sizes, bytes | The system's AAC encoder | varies |
| `capabilities.media_grid` | Decoding and encoding answers for 13 codecs at 8 sizes and rates (`not_reached`: codecs a slow device had no time for; `!`: not asked, for want of time or because this question or one like it ended the page, see `ended_page`) | GPU or SoC generation | stable |
| `capabilities.eme_policy` | Key systems by robustness and codec, HDCP versions (not on Android, where it can ask) | Hardware content protection, the display link | stable |
| `capabilities.rtc_codecs` | Encoder and decoder names of a loopback call (only when the camera was allowed) | The codec component's own name | varies |

## Browser and system

| Observation | What is recorded | What it tells | |
|---|---|---|---|
| `browser.interfaces` | Every global interface with its members | Exact build, channel and system; a patched or rebranded build | stable |
| `browser.scope_interfaces` | The global names of a dedicated worker, a shared worker and an audio worklet, with the members of each interface | Exact build and system: a feature switched on for the page only, or for the page and not for its workers | stable |
| `browser.engine_surface` | Members of 48 built-ins, 10 RegExp and 58 CSS tests, entry types, policy features, media constraints | Engine release, whatever the user agent says | stable |
| `browser.option_members` | Which members of its options an engine reads, in order: some 130 calls, every event, audio node and `Intl` constructor | Engine release and build flags where no interface shows them | stable |
| `browser.icu` | Time zone rules, Unicode tables, language data, segmentation | In Safari the iOS or macOS release; elsewhere the browser's | stable |
| `browser.behaviour` | 52 one-line answers that an engine picks by the system it was built for: the native line ending, the Accel key, date texts, focus ring colour, smallest font, switch and list box sizes, encoder limits, the parts of a decoded GIF, refusals of single calls | The operating system, whatever the user agent and the interfaces say | stable |
| `browser.error_messages` | The names and texts of 42 failures: requests, media, images, fonts, keys, storage, WebRTC, shaders, WebGPU calls | The libraries under the engine (network, media, GPU), whose sentences differ by system | stable |
| `browser.ui_strings` | Validation messages, XML error texts, widths of localised controls | The interface language and vendor | stable |
| `browser.request_headers` | The headers of 13 kinds of request and of the navigation, in order (own server only); 8 of the kinds again with a Referer, with a cookie and with both (`image-both`): in some browsers the order of all names follows. Behind a proxy (`proxied`) without the proxy's own and without the protocol, which ended there | Engine release, Client Hints on the wire against JavaScript | stable |
| `browser.worker_client_hints` | Every high-entropy Client Hint in the page, a frame, a worker and a shared worker | An emulation that covers the page only | stable |
| `browser.load_timing` | Navigation timing | A proxy or tunnel between the browser and the server | varies |
| `browser.input_events` | Every pointer, touch and wheel sample since the page opened (at most 400 of each; a pen's id only as 1, 2, …) | Digitiser rate, contact size and pressure steps, mouse polling rate, an emulated touch | varies |
| `capabilities.motion_samples` | Every motion and orientation sample of 1.5 s | The sensor's step, noise and rate; an emulator's constants | varies |
| `capabilities.media_devices_before` | Kinds of media devices before the camera is asked for; whether labels and ids are empty | What an ordinary page sees | stable |
| `capabilities.web_crypto` | 60 algorithms and key sizes with the text of each refusal | The cryptography library | stable |
| `capabilities.rtc_ports` | Local ports, priorities and network cost of WebRTC candidates (no addresses) | The system's port range: 32768 to 60999 on Linux and Android by default, 49152 to 65535 elsewhere | varies |
| `capabilities.rtc_offer` | The WebRTC offer in the browser's own order, without ids and addresses | Engine release, codecs in order of preference | stable |
| `capabilities.rtc_sent` | The `msid`, `ssrc` and `ssrc-group` lines of an offer and an answer that send tracks, ids replaced by names in order of appearance | Engine release: which lines it still writes, whether a second offer draws new numbers | stable |
| `capabilities.rtc_stats` | The entries and members of `getStats()` before and in a loopback call, in the browser's order; numbers only as int or float, ids by their first letters, no addresses. In `numbers` what the engine settles by itself: quantizer, bytes and time per frame, target rate, delays of the jitter buffer in ms, requests for a key frame | Engine and release: a statistic it has, or lacks, that its name says otherwise; the encoder and the jitter buffer behind the call | varies |
| `capabilities.quirks` | Media volume, input types, orientation lock, share and clipboard types, Apple Pay's version | Small behaviours that follow the platform | stable |
| `capabilities.ai_availability` | `availability()` of the built-in models (downloads nothing) | System, GPU memory and disk space class | stable |

## What was left out

- GPU timing of identical units and filling GPU memory: seconds of full load, and a phone's tab can be killed.
- Scans of ports or the local network, extensions, installed applications: they look at the person's surroundings.
- The on-screen keyboard's height: focusing a field moves the page while it is measured.
- A frame with an isolated 5 µs clock: Chromium only, and the timings above do not need it.
- Compass heading and location: where the person is, not what the device is.
