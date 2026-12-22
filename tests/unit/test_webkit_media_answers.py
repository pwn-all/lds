"""The capture's media type answers on WebKit (collector 1.13.0's capabilities.media_type_answers) give 0033's lists and
0104's MediaSource list, and the WebKit plan has the row; a Mac's MediaSource containers need 0106."""

from lds.devicelab import engines
from lds.devicelab.resolve import HostInfo, resolve
from lds.devicelab.schemas import DeviceSnapshotDoc, ExpectedRow, LabProfileCreate
from lds.runtime import webkit
from lds.services.consistency import PATCHED
from tests.unit.test_devicelab_engines import iphone_doc, safari_doc, with_values

M, P = "maybe", "probably"


def ans(play: str = "", mse: bool = False, rec: bool = False) -> dict:
    return {"audioSupport": play, "videoSupport": play, "mediaSourceSupport": mse, "mediaRecorderSupport": rec}


# An iPhone 17e (Safari and Chrome on iOS 27.2.1 answer alike; no MediaSource): a part of the capture's list
IPHONE = {"audio/aacp": ans(M), "audio/ogg": ans(M), 'audio/ogg; codecs="vorbis"': ans(P),
          'audio/ogg; codecs="opus"': ans(P), 'audio/wav; codecs="1"': ans(P), "audio/3gpp": ans(M),
          "audio/basic": ans(M), "video/x-msvideo": ans(M), "video/mpeg": ans(M), "audio/opus": ans(),
          'video/mp4; codecs="hvc1"': ans(P), 'video/mp4; codecs="hev1"': ans(), "video/mp2t": ans(),
          'video/mp4; codecs="av01.0.05M.08"': ans(P, rec=True), 'video/mp4; codecs="avc1.42E01E"': ans(P, rec=True),
          "video/mp4": ans(M, rec=True)}  # fmt: skip
# ... and a Mac's Safari 27.2: MediaSource answers of its own (AVFoundation's parser)
MAC = {**IPHONE, 'video/mp4; codecs="hev1"': ans(mse=True), "audio/ogg": ans(M, mse=True), "audio/flac": ans(M),
       "video/quicktime": ans(M, mse=True), "video/mp4": ans(M, mse=True, rec=True), "video/mp2t": ans(M, mse=True),
       'video/mp4; codecs="avc1.42E01E"': ans(P, mse=True, rec=True)}  # fmt: skip
HASH = {"hash": "d06b206fc0a25006", "kept": sorted(t for t, a in IPHONE.items() if any(a.values()))}


def test_an_iphones_media_type_answers_give_its_media_lists():
    """The 13 types an iPhone plays that LDS answered "" for are listed, hev1 (Safari plays HEVC as hvc1 only) is not,
    and its recorder records AV1, not HEVC; a capture without media type answers keeps the earlier lists."""
    listed = set(engines.media_types({}, {}, "ios", IPHONE).split())
    assert {"audio/aacp", "audio/ogg:vorbis", "audio/ogg:opus", "audio/wav:1", "audio/3gpp", "audio/basic",
            "video/x-msvideo", "video/mpeg", "video/mp4:hvc1"} <= listed  # audio/ogg alone: a container listed
    assert "video/mp4:hev1" not in listed and not {t for t in listed if t.startswith(("video/mp2t", "audio/opus"))}
    hvc1 = {'video/mp4; codecs="hvc1.1.6.L93.B0"': True}
    assert "video/mp4:hev1" in engines.media_types(hvc1, {}, "ios").split()  # no media type answers: as before
    assert "video/mp4:hev1" not in engines.media_types(hvc1, {}, "ios", IPHONE).split()
    recorded = engines.recorder_types(IPHONE).split()
    assert "video/mp4:av01" in recorded and "video/mp4:avc1" in recorded and not any("hvc1" in t for t in recorded)
    assert engines.recorder_types({}) == engines.SAFARI_RECORDER
    assert engines.media_source_types({}, {}, IPHONE) is None  # an iPhone has no MediaSource: 0033's list stays


def test_a_macs_mediasource_has_its_own_list_and_the_gstreamer_ports_say_what_they_cannot_parse():
    """0104's LDS_MEDIA_SOURCE_TYPES for a Mac's MediaSource (hev1 yes, audio/flac no); the containers only WebKit 0106
    demuxes in MediaSource (Ogg, QuickTime, MPEG-TS) make the row UNSUPPORTED on a library without it, one no
    GStreamer MediaSource takes on any; on Cocoa without mac 0040 (no list of its own for MediaSource) a type the
    device's MediaSource takes and its canPlayType does not."""
    sourced = set((engines.media_source_types({}, {'audio/mp4; codecs="mp4a.40.2"': True}, MAC) or "").split())
    assert {"video/mp4:hev1", "video/mp4:avc1", "video/quicktime", "audio/mp4:mp4a.40"} <= sourced
    assert not any(t.startswith("audio/flac") for t in sourced)
    both = frozenset({"media_types", "media_source_types"})
    gap = engines.media_type_gaps(MAC, both, "linux")
    assert gap.startswith("needs WebKit patch 0106") and "hev1" not in gap
    assert "audio/ogg" in gap and "video/quicktime" in gap and "video/mp2t" in gap
    assert engines.media_type_gaps(MAC, both | {"media_source_containers"}, "linux") == ""
    mkv = {**MAC, "video/x-matroska": ans(mse=True)}  # a container no GStreamer MediaSource demuxes, 0106 or not
    assert "video/x-matroska" in engines.media_type_gaps(mkv, both | {"media_source_containers"}, "linux")
    assert "media_source_containers" in webkit.MANIFEST_FEATURES
    cocoa = engines.media_type_gaps(MAC, frozenset({"media_types"}), "darwin")  # before mac 0040: no MSE list
    assert 'codecs="hev1"' in cocoa and "mac 0040" in cocoa and "audio/ogg" not in cocoa
    assert engines.media_type_gaps(MAC, both, "darwin") == ""  # mac 0040: LDS_MEDIA_SOURCE_TYPES on Cocoa
    assert engines.media_type_gaps(IPHONE, frozenset(), "darwin") == ""
    assert engines.media_type_gaps(IPHONE, both, "linux") == ""
    assert "0104 (audio/aacp)" in engines.media_type_gaps(IPHONE, frozenset({"media_types"}), "linux")
    assert webkit.device_env({"media_source_types": "video/mp4:hev1"})["LDS_MEDIA_SOURCE_TYPES"] == "video/mp4:hev1"
    assert webkit.FEATURE_MARKERS["media_source_types"] == ("LDS_MEDIA_SOURCE_TYPES",)


def test_the_webkit_plan_has_the_media_types_row_judged_from_the_sessions_capture():
    """The Chromium route had capabilities.media_type_answers, the WebKit one none, so its MISMATCH 0 missed the capture's
    media types: now a row, PATCHED with 0033 and 0104, UNSUPPORTED on a library without 0104, judged from the session's
    capture page (APPLIED with the device's hash, MISMATCH with another)."""
    doc = with_values(iphone_doc(), **{"capabilities.media_type_answers": {**HASH, "answers": IPHONE}})
    build = {"id": "b", "version": "157.0.8103.78", "major": 157, "features": []}
    rows = {}
    for feats in (frozenset({"media_types", "media_source_types"}), frozenset({"media_types"})):
        wk = resolve(LabProfileCreate(name="p", source_snapshot_id="s1"), {"s1": doc},
                     HostInfo("linux", build, True, {"Arial"}, webkit=True, webkit_features=feats))  # fmt: skip
        rows[feats] = next(r for r in wk.rows if r.parameter == "capabilities.media_type_answers")
    applied, older = rows.values()
    assert (applied.plan, applied.mechanism, applied.requested) == ("APPLY", PATCHED, HASH)
    assert (older.plan, older.mechanism) == ("UNSUPPORTED", "UNSUPPORTED") and "0104" in (older.reason or "")
    device = engines.webkit_device({"s1": doc})
    assert "audio/aacp" in device["media_types"].split() and "video/mp4:av01" in device["media_encode_types"]
    assert engines.CAPTURED_ROWS["capabilities.media_type_answers"] == "media_types"
    row = ExpectedRow(**applied.model_dump(exclude={"plan"}), plan="APPLY")
    feats = frozenset({"media_types", "media_source_types"})
    seen = with_values(safari_doc(), **{"capabilities.media_type_answers": {**HASH, "answers": IPHONE}})
    assert engines._captured_row(row, seen, feats).result == "APPLIED"
    other = with_values(safari_doc(), **{"capabilities.media_type_answers": {**HASH, "hash": "403bac61f3a3faa9"}})
    assert engines._captured_row(row, other, feats).result == "MISMATCH"
    assert isinstance(seen, DeviceSnapshotDoc)
