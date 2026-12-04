"""Proof on the real engine of Safari's voices and WebAuthn on WebKitGTK (native/webkit 0041, 0042): the
device's speechSynthesis voices, spoken silently at a speaking pace, and Safari's PublicKeyCredential answers with
create() and get() rejected as when the person cancels Safari's sheet. Each parameter goes through webkit.run as the
Device Lab passes it (`device` from engines.webkit_device).

Each test skips until the LDS WebKitGTK prefix's library has the patch (FEATURE_MARKERS)."""

import pytest

from lds.devicelab import engines
from lds.runtime import webkit
from tests.integration.test_webkit_safari_apis import needs, page, url  # noqa: F401 (url: the page fixture)
from tests.unit.test_devicelab_engines import SAMANTHA, docs_of, safari_doc, with_values

needs_webkit = pytest.mark.usefixtures("webkit_engine")  # the LDS prefix, else fail (stock) or skip (none)
GRANDMA = {"name": "Grandma (English (US))", "lang": "en-US", "local": True, "default": False,
           "uri": "com.apple.eloquence.en-US.Grandma"}  # fmt: skip
CAPS = {"conditionalCreate": True, "conditionalGet": True, "hybridTransport": True,
        "passkeyPlatformAuthenticator": True, "relatedOrigins": True, "userVerifyingPlatformAuthenticator": True}  # fmt: skip
DEVICE = engines.webkit_device(docs_of(with_values(safari_doc(), **{
    "capabilities.speech_voices": [SAMANTHA, GRANDMA],
    "capabilities.webauthn": {"uvpaa": True, "conditional": True, "capabilities": CAPS},
})))  # fmt: skip
TEXT = "The quick brown fox jumps over the lazy dog"  # 43 characters: about 3 s at rate 1

VOICES = """const list = speechSynthesis.getVoices().map((v) => ({name: v.name, lang: v.lang, local: v.localService,
    default: v.default, uri: v.voiceURI === v.name ? null : v.voiceURI}));
  const u = new SpeechSynthesisUtterance(__TEXT__); u.rate = 2;
  const t0 = performance.now(), events = [];
  const done = new Promise((ok) => {
    u.onstart = () => events.push(['start', 0]);
    u.onboundary = (e) => events.push([e.name, e.charIndex, e.charLength]);
    u.onend = () => { events.push(['end', Math.round(performance.now() - t0)]); ok(); };
    u.onerror = (e) => { events.push(['error', e.error]); ok(); };
  });
  speechSynthesis.speak(u);
  await Promise.race([done, new Promise((ok) => setTimeout(ok, 10000))]);
  return JSON.stringify({list, events});"""

WEBAUTHN = """const P = window.PublicKeyCredential, out = {};
  out.type = typeof P; out.credentials = typeof navigator.credentials;
  if (P) {
    out.parent = Object.getPrototypeOf(P) === window.Credential;
    out.proto = Object.getOwnPropertyNames(P.prototype).sort();
    out.statics = Object.getOwnPropertyNames(P).filter((k) => typeof P[k] === 'function').sort();
    out.string = String(P.prototype);
    out.uvpaa = await P.isUserVerifyingPlatformAuthenticatorAvailable();
    out.conditional = await P.isConditionalMediationAvailable();
    out.capabilities = await P.getClientCapabilities();
    const fail = async (p) => { try { await p; return 'resolved'; } catch (e) { return e.name + ': ' + e.message; } };
    const challenge = new Uint8Array(32);
    out.create = await fail(navigator.credentials.create({publicKey: {challenge, rp: {name: 'lds'},
      user: {id: new Uint8Array(8), name: 'u', displayName: 'u'}, pubKeyCredParams: [{type: 'public-key', alg: -7}]}}));
    out.get = await fail(navigator.credentials.get({publicKey: {challenge}}));
    const abort = new AbortController(), waiting = fail(navigator.credentials.get({mediation: 'conditional',
      publicKey: {challenge}, signal: abort.signal}));
    out.pending = await Promise.race([waiting, new Promise((ok) => setTimeout(() => ok('pending'), 500))]);
    abort.abort(); out.aborted = await waiting;
  }
  return JSON.stringify(out);"""


@needs_webkit
def test_the_device_voices_are_listed_and_spoken_silently_at_a_speaking_pace(url):  # noqa: F811
    """0041: getVoices() is the device's list in its order (Samantha the default, Grandma's own voiceURI), never
    Flite's; speak() gives start, a word boundary at each word's first character and end after about the text's
    length at 14 characters a second, scaled by the rate (2: about 1.5 s for 43 characters)."""
    needs("speech_voices", "0041")
    got = page(url, VOICES.replace("__TEXT__", repr(TEXT)), device={**DEVICE, "speech_synthesis": True})
    assert got["list"] == [SAMANTHA, GRANDMA]
    words = [i for i, c in enumerate(TEXT) if c != " " and (i == 0 or TEXT[i - 1] == " ")]
    events = got["events"]
    assert events[0] == ["start", 0], events
    assert [e[1] for e in events[1:-1]] == words and all(e[0] == "word" for e in events[1:-1]), events
    assert [e[2] for e in events[1:-1]] == [len(w) for w in TEXT.split()], events
    assert events[-1][0] == "end" and 1200 <= events[-1][1] <= 2500, events  # len(TEXT) / 28 s, timer slack


def on_a_domain(page_url: str) -> str:
    """The Cocoa port's WebAuthn makes WebKit's own checks first, as Safari: an IP address is no valid domain
    (SecurityError), so its page is the same server by the name localhost (a secure context too)."""
    return page_url.replace("127.0.0.1", "localhost") if webkit.MAC else page_url


@needs_webkit
def test_safaris_webauthn_answers_and_a_cancelled_sheet(url):  # noqa: F811
    """0042: PublicKeyCredential (a Credential) with Safari 27's members answers the device's UVPAA, conditional
    mediation and client capabilities; create() and get() reject as when the person cancels Safari's sheet, a
    conditional get() waits until its signal aborts."""
    needs("webauthn", "0042")
    got = page(on_a_domain(url), WEBAUTHN, device=DEVICE)
    assert (got["type"], got["credentials"], got["parent"]) == ("function", "object", True), got
    assert got["proto"] == ["authenticatorAttachment", "constructor", "getClientExtensionResults", "rawId", "response",
                            "toJSON"], got  # fmt: skip
    assert got["statics"] == ["getClientCapabilities", "isUserVerifyingPlatformAuthenticatorAvailable",
                              "parseCreationOptionsFromJSON", "parseRequestOptionsFromJSON",
                              "signalAllAcceptedCredentials", "signalCurrentUserDetails",
                              "signalUnknownCredential"], got  # fmt: skip
    assert got["string"] == "[object PublicKeyCredential]"
    assert (got["uvpaa"], got["conditional"], got["capabilities"]) == (True, True, CAPS), got
    cancelled = "NotAllowedError: This request has been cancelled by the user."
    assert (got["create"], got["get"]) == (cancelled, cancelled), got
    assert got["pending"] == "pending" and got["aborted"].startswith("AbortError"), got


@needs_webkit
def test_without_the_parameter_webauthn_stays_the_stock_surface(url):  # noqa: F811
    """Unset LDS_WEBAUTHN: no PublicKeyCredential and no navigator.credentials, as the Ubuntu package."""
    needs("webauthn", "0042")
    got = page(on_a_domain(url), WEBAUTHN, device={k: v for k, v in DEVICE.items() if k != "webauthn"})
    assert (got["type"], got["credentials"]) == ("undefined", "undefined"), got
    assert "LDS_WEBAUTHN" in webkit.FEATURE_MARKERS["webauthn"]
