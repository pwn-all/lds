"""ffmpeg command lines for virtual camera sources (argv lists, no shell)."""

from __future__ import annotations

from lds.schemas.camera import CameraSettings, MediaSource

PREVIEW_FPS = 5


def input_args(src: MediaSource, s: CameraSettings) -> list[str]:
    fps = f"{s.fps:g}"
    if src.kind == "file":
        return [*(["-stream_loop", "-1"] if s.loop else []), "-re", "-i", str(src.path)]
    if src.kind == "image":
        return ["-loop", "1", "-framerate", fps, "-re", "-i", str(src.path)]
    if src.kind == "test_pattern":
        pattern = src.pattern if src.pattern in {"testsrc2", "smptehdbars", "rgbtestsrc"} else "testsrc2"
        return ["-re", "-f", "lavfi", "-i", f"{pattern}=size={s.width}x{s.height}:rate={fps}"]
    if src.kind == "synthetic":
        synth = src.pattern if src.pattern in {"mandelbrot", "life"} else "mandelbrot"
        return ["-re", "-f", "lavfi", "-i", f"{synth}=size={s.width}x{s.height}:rate={fps}"]
    if src.kind == "v4l2_device":
        return ["-f", "v4l2", "-i", str(src.device)]
    if src.kind == "rtsp":
        return [*(["-rtsp_flags", "listen"] if src.listen else ["-rtsp_transport", "tcp"]), "-i", str(src.url)]
    if src.kind == "stream":
        url = str(src.url)
        if src.listen and url.startswith("rtmp"):
            return [*stream_input_args(url), "-listen", "1", "-i", url]
        if src.listen and url.startswith("srt") and "mode=" not in url:
            url += ("&" if "?" in url else "?") + "mode=listener"
        return [*stream_input_args(url), "-i", url]
    raise ValueError(src.kind)


def stream_input_args(url: str) -> list[str]:
    """Options for a live network input; the protocol list keeps a playlist from reaching local files."""
    scheme = url.split("://", 1)[0]
    if scheme in {"http", "https"}:
        return [
            "-reconnect",
            "1",
            "-reconnect_streamed",
            "1",
            "-reconnect_delay_max",
            "5",
            "-protocol_whitelist",
            "http,https,tcp,tls,crypto",
        ]
    if scheme in {"rtmp", "rtmps"}:
        return ["-protocol_whitelist", "rtmp,rtmps,tcp,tls"]
    return ["-protocol_whitelist", f"{scheme},udp"]


def video_filter(s: CameraSettings) -> str:
    f = source_filters(s)
    f.append(frame_filter(s))
    f.append(f"fps={s.fps:g}")
    if s.brightness != 0 or s.contrast != 1:
        f.append(f"eq=brightness={s.brightness:g}:contrast={s.contrast:g}")
    if s.timestamp:
        f.append(
            r"drawtext=text='%{localtime\:%Y-%m-%d %H\\\:%M\\\:%S} %{n}':x=16:y=16:fontsize=28:"
            "fontcolor=white:box=1:boxcolor=black@0.5"
        )
    f.append("format=yuv420p")
    return ",".join(f)


def source_filters(s: CameraSettings) -> list[str]:
    """The source as the frame gets it: cropped, turned, mirrored."""
    f: list[str] = []
    if s.crop:
        f.append(f"crop={s.crop.width}:{s.crop.height}:{s.crop.x}:{s.crop.y}")
    if s.rotate == 90:
        f.append("transpose=1")
    elif s.rotate == 180:
        f.append("hflip,vflip")
    elif s.rotate == 270:
        f.append("transpose=2")
    if s.mirror:
        f.append("hflip")
    return f


def frame_filter(s: CameraSettings) -> str:
    """The source into the camera's frame (fit, zoom, pan, background): scaled, what overflows cropped, the rest
    filled. The same arithmetic as the editor's preview (frontend/src/views/cameras/framing.ts)."""
    w, h, z, px, py = s.width, s.height, f"{s.zoom:g}", f"({s.pan_x:g})", f"({s.pan_y:g})"
    if s.fit == "stretch":
        size = f"w='2*trunc({w}*{z}/2)':h='2*trunc({h}*{z}/2)'"
    else:
        k = f"{'min' if s.fit == 'contain' else 'max'}({w}/iw,{h}/ih)*{z}"
        size = f"w='2*trunc(iw*{k}/2)':h='2*trunc(ih*{k}/2)'"  # even: yuv420p
    fg = f"scale={size},crop=w='min(iw,{w})':h='min(ih,{h})':x='(iw-ow)*(1+{px})/2':y='(ih-oh)*(1+{py})/2'"
    if s.background == "black":
        return f"{fg},pad=w={w}:h={h}:x='(ow-iw)*(1+{px})/2':y='(oh-ih)*(1+{py})/2':color=black"
    return (
        f"split[lds_a][lds_b];[lds_a]scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},"
        f"boxblur=20:2[lds_bg];[lds_b]{fg}[lds_fg];[lds_bg][lds_fg]overlay=x='(W-w)*(1+{px})/2':y='(H-h)*(1+{py})/2'"
    )


def v4l2_command(ffmpeg: str, src: MediaSource, s: CameraSettings, device: str) -> list[str]:
    """Write the processed stream to a v4l2loopback device and a low-rate MJPEG preview to stdout."""
    graph = f"[0:v]{video_filter(s)},split=2[cam][p];[p]fps={PREVIEW_FPS},scale=320:-2[prev]"
    return [
        ffmpeg,
        "-hide_banner",
        "-loglevel",
        "warning",
        "-nostdin",
        *input_args(src, s),
        "-filter_complex",
        graph,
        "-map",
        "[cam]",
        "-f",
        "v4l2",
        device,
        "-map",
        "[prev]",
        "-f",
        "image2pipe",
        "-c:v",
        "mjpeg",
        "-q:v",
        "8",
        "pipe:1",
    ]


# 4:2:0, as a camera's frames: Cocoa WebKit's decoder takes no other (native/webkit/mac 0031). JPEG's full range is
# named here and in the filter: ffmpeg before 7 does not settle it itself and refuses to encode.
JPEG_420 = ("-pix_fmt", "yuv420p", "-color_range", "pc")


def mjpeg_file_command(ffmpeg: str, src: MediaSource, s: CameraSettings, out: str, seconds: int = 20) -> list[str]:
    """Render a clip for the engine's file camera (it loops the file itself); a still photo is one frame, which
    the engine repeats at its rate."""
    still = src.kind == "image" and not s.timestamp
    return [
        ffmpeg,
        "-hide_banner",
        "-loglevel",
        "error",
        "-nostdin",
        "-y",
        *(a for a in input_args(src, s) if a != "-re"),
        *(["-frames:v", "1"] if still else ["-t", str(seconds)]),
        "-vf",
        f"{video_filter(s)},scale=out_range=full",
        "-c:v",
        "mjpeg",
        *JPEG_420,
        "-q:v",
        "5",
        "-f",
        "mjpeg",
        out,
    ]


def live_command(ffmpeg: str, src: MediaSource, s: CameraSettings) -> list[str]:
    """The camera's frames as they come (a stream pulled or received), JPEGs at its size and rate to stdout, for the
    engine's ring (VideoRing) and the preview; 4:2:0, as mjpeg_file_command's."""
    return [
        ffmpeg, "-hide_banner", "-loglevel", "warning", "-nostdin", *input_args(src, s),
        "-vf", f"{video_filter(s)},scale=out_range=full", "-c:v", "mjpeg", *JPEG_420, "-q:v", "5",
        "-f", "image2pipe", "pipe:1",
    ]  # fmt: skip


def frame_command(ffmpeg: str, src: MediaSource, s: CameraSettings, stage: str) -> list[str]:
    """One JPEG for the camera editor: the source as the frame gets it ("source", at most 960 px, for the editor to
    place) or the camera's frame itself ("camera"). A video gives a typical frame of its first second, not its
    first (often black) one."""
    f = ["thumbnail=30"] if src.kind == "file" else []
    if stage == "source":
        f += [*source_filters(s), "scale=w='min(960,iw)':h='min(960,ih)':force_original_aspect_ratio=decrease"]
    else:
        f.append(video_filter(s))
    return [
        ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", *(a for a in input_args(src, s) if a != "-re"),
        "-vf", ",".join(f) or "null", "-frames:v", "1", "-c:v", "mjpeg", "-q:v", "4", "-f", "image2pipe", "pipe:1",
    ]  # fmt: skip


def black_frame_command(ffmpeg: str, s: CameraSettings) -> list[str]:
    """One black JPEG of the camera's size: a ring's first picture, as a camera's before it sees anything."""
    return [
        ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-f", "lavfi",
        "-i", f"color=black:size={s.width}x{s.height}", "-frames:v", "1", "-c:v", "mjpeg", "-f", "image2pipe", "pipe:1",
    ]  # fmt: skip


def split_jpegs(buf: bytearray) -> list[bytes]:
    """Pop complete JPEG frames (SOI..EOI) from an ffmpeg image2pipe buffer."""
    frames: list[bytes] = []
    while True:
        start = buf.find(b"\xff\xd8")
        if start < 0:
            buf.clear()
            return frames
        end = buf.find(b"\xff\xd9", start + 2)
        if end < 0:
            del buf[:start]
            return frames
        frames.append(bytes(buf[start : end + 2]))
        del buf[: end + 2]
