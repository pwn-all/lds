"""Build the LDS probe APK (tests/fixtures/android/probe) with the SDK build-tools and a JDK: no Gradle, no network."""

from __future__ import annotations

import shutil
import subprocess
import zipfile
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "fixtures" / "android" / "probe"
PACKAGE = "net.lds.probe"


def build_probe_apk(sdk_root: Path, out: Path) -> Path | None:
    """Return the signed APK, or None when build-tools, a platform android.jar, javac or keytool are missing."""
    tools = sorted((sdk_root / "build-tools").glob("*/aapt2"))
    jars = sorted((sdk_root / "platforms").glob("*/android.jar"))
    javac, keytool = shutil.which("javac"), shutil.which("keytool")
    if not (tools and jars and javac and keytool):
        return None
    bt, jar = tools[-1].parent, str(jars[-1])
    work = out / "probe-build"
    shutil.rmtree(work, ignore_errors=True)
    (work / "classes").mkdir(parents=True)

    def run(*argv: str) -> None:
        subprocess.run(argv, check=True, capture_output=True, timeout=300)

    run(javac, "--release", "11", "-cp", jar, "-d", str(work / "classes"), *map(str, SRC.rglob("*.java")))
    run(str(bt / "d8"), "--lib", jar, "--min-api", "26", "--output", str(work),
        *map(str, (work / "classes").rglob("*.class")))
    run(str(bt / "aapt2"), "link", "-o", str(work / "unsigned.apk"), "--manifest", str(SRC / "AndroidManifest.xml"),
        "-I", jar, "--min-sdk-version", "26", "--target-sdk-version", "34")
    with zipfile.ZipFile(work / "unsigned.apk", "a") as z:
        z.write(work / "classes.dex", "classes.dex")
    run(str(bt / "zipalign"), "-f", "-p", "4", str(work / "unsigned.apk"), str(work / "aligned.apk"))
    run(keytool, "-genkeypair", "-keystore", str(work / "probe.jks"), "-storepass", "lds-probe", "-keypass",
        "lds-probe", "-alias", "probe", "-keyalg", "RSA", "-keysize", "2048", "-validity", "3650", "-dname", "CN=LDS probe")
    apk = out / "lds-probe.apk"
    run(str(bt / "apksigner"), "sign", "--ks", str(work / "probe.jks"), "--ks-pass", "pass:lds-probe",
        "--out", str(apk), str(work / "aligned.apk"))
    return apk
